"""
.bala parser and docker command builder.

Follows the Baryon semantics (github.com/Fairflow-BioinformaticsFramework/baryonlang):
names lowercased, workdir mandatory (a numbered scratch dir is created inside it),
[file] copied into the scratch dir unless flag=ro / copy=false, optional items take "dummy".
Unknown keywords are kept but ignored. Parsing is lenient (warnings instead of errors) so that
.bala files written for older Baryon versions still load.
"""
from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

SECTION_ALIASES = {"directoy": "directory", "dir": "directory", "param": "parameter", "files": "file"}
TRUE = {"true", "yes", "1"}


class BalaError(Exception):
    pass


@dataclass
class Item:
    kind: str                     # file | directory | parameter
    name: str
    description: str = ""
    flag: str = ""
    mount: str = ""
    copy: bool | None = None
    optional: bool = False
    quote: bool = False
    default: str = ""
    values: list[str] = field(default_factory=list)

    @property
    def is_input(self) -> bool:
        if self.kind == "file":
            return True
        return self.kind == "directory" and self.name != "workdir" and self.flag in ("in", "ro", "io", "")

    @property
    def is_output(self) -> bool:
        return self.kind == "directory" and self.name != "workdir" and (self.flag in ("out", "io") or self.name == "outdir")


@dataclass
class Bala:
    name: str
    description: str
    command: str
    script: str
    image: str
    usage: str
    items: list[Item]
    warnings: list[str]
    source: str = ""

    def item(self, name: str) -> Item | None:
        return next((i for i in self.items if i.name == name), None)

    def to_json(self) -> dict:
        return {
            "name": self.name, "description": self.description, "image": self.image,
            "script": self.script, "usage": self.usage, "command": self.command,
            "warnings": self.warnings,
            "items": [vars(i) | {"is_input": i.is_input, "is_output": i.is_output} for i in self.items],
        }


def _split_values(raw: str) -> list[str]:
    out = []
    for tok in re.findall(r'"[^"]*"|\'[^\']*\'|[^,]+', raw):
        tok = tok.strip()
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "\"'":
            tok = tok[1:-1]
        if tok:
            out.append(tok)
    return out


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def parse(text: str, source: str = "") -> Bala:
    sections: list[tuple[str, dict]] = []
    cur = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^\[(\w+)\]$", line)
        if m:
            kind = m.group(1).lower()
            kind = SECTION_ALIASES.get(kind, kind)
            cur = {}
            sections.append((kind, cur))
            continue
        if cur is None or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cur[k.strip().lower()] = v.strip()

    warnings: list[str] = []
    research = next((s for k, s in sections if k == "research"), {})
    run = next((s for k, s in sections if k == "run"), None)
    if run is None:
        raise BalaError("missing [run] section")
    for key in ("command", "script", "image"):
        if not run.get(key):
            raise BalaError(f"[run] needs '{key}'")

    items: list[Item] = []
    for kind, s in sections:
        if kind not in ("file", "directory", "parameter"):
            continue
        name = s.get("name", "").strip().lower()
        if not name:
            warnings.append(f"[{kind}] without name ignored")
            continue
        flag = s.get("flag", "").strip().lower()
        copy = s.get("copy")
        if flag in ("cp", "nc"):                     # deprecated aliases
            copy, flag = ("yes" if flag == "cp" else "no"), ""
        it = Item(
            kind=kind, name=name, description=s.get("description", ""), flag=flag,
            mount=s.get("mount", "").strip(),
            copy=None if copy is None else copy.strip().lower() in TRUE,
            optional=s.get("optional", "").strip().lower() in TRUE,
            quote=s.get("quote", "").strip().lower() in TRUE,
            default=_unquote(s.get("default", s.get("value", ""))),
            values=_split_values(s.get("values", "")),
        )
        if kind == "directory" and not it.mount:
            it.mount = f"/{name}"
            warnings.append(f"directory '{name}' has no mount, using {it.mount}")
        if kind == "file" and it.copy is None:
            it.copy = flag != "ro"
        if any(i.name == name for i in items):
            warnings.append(f"duplicate name '{name}' ignored")
            continue
        items.append(it)

    if not any(i.name == "workdir" for i in items):
        items.insert(0, Item(kind="directory", name="workdir", flag="io", mount="/workDir",
                             description="working directory (added automatically)"))
        warnings.append("no workdir declared, one is added at /workDir")

    usage = run.get("usage", "")
    for ph in re.findall(r"<([^>]+)>", usage + " " + run["command"]):
        if not any(i.name == ph.lower() for i in items):
            warnings.append(f"placeholder <{ph}> has no matching section")

    return Bala(
        name=re.sub(r"\W", "_", research.get("name", "") or Path(source).stem or "module"),
        description=research.get("description", ""),
        command=run["command"].strip(), script=run["script"].strip(), image=run["image"].strip(),
        usage=usage, items=items, warnings=warnings, source=source,
    )


def build_command(b: Bala, values: dict[str, str], container_name: str) -> tuple[list[str], dict]:
    """
    values: item name -> host path (file/directory) or parameter value.
    Returns (argv, info). Creates the scratch dir inside workdir and copies files when required.
    """
    vals = {k.lower(): ("" if v is None else str(v)) for k, v in values.items()}
    workdir = vals.get("workdir")
    if not workdir:
        raise BalaError("workdir is required")
    wd = Path(workdir)
    wd.mkdir(parents=True, exist_ok=True)
    n = 1
    while (wd / f"scratch{n}").exists():
        n += 1
    scratch = wd / f"scratch{n}"
    scratch.mkdir()

    mounts: list[str] = []
    token: dict[str, str] = {}
    ro_idx = 0
    mounted_ro: dict[str, str] = {}
    wd_mount = b.item("workdir").mount

    for it in b.items:
        v = vals.get(it.name, "")
        if it.kind == "parameter":
            if v in ("", "default"):
                v = it.default
            if v == "" and not it.optional:
                raise BalaError(f"parameter '{it.name}' has no value")
            if v == "" and it.optional:
                v = "dummy"
            if it.values and v != "dummy" and v not in it.values:
                raise BalaError(f"parameter '{it.name}': '{v}' not in {it.values}")
            token[it.name] = v
            continue

        if it.optional and v in ("", "dummy"):
            token[it.name] = "dummy"
            continue
        if not v:
            raise BalaError(f"{it.kind} '{it.name}' has no path")
        p = Path(v)

        if it.kind == "directory":
            if it.name == "workdir":
                mounts += ["-v", f"{scratch}:{it.mount}"]
                token[it.name] = it.mount
                continue
            if it.is_output:
                p.mkdir(parents=True, exist_ok=True)
            elif not p.is_dir():
                raise BalaError(f"directory '{it.name}' not found: {p}")
            src = p
            if it.copy:
                src = scratch / p.name
                shutil.copytree(p, src)
            mounts += ["-v", f"{src}:{it.mount}" + (":ro" if it.flag == "ro" and not it.copy else "")]
            token[it.name] = it.mount
        else:  # file
            if not p.is_file():
                raise BalaError(f"file '{it.name}' not found: {p}")
            if it.copy:
                shutil.copy(p, scratch / p.name)
                inside = f"{wd_mount}/{p.name}"
            else:
                parent = str(p.parent)
                if parent not in mounted_ro:
                    ro_idx += 1
                    mounted_ro[parent] = f"/baryon_in{ro_idx}"
                    mounts += ["-v", f"{parent}:{mounted_ro[parent]}" + (":ro" if it.flag == "ro" else "")]
                inside = f"{mounted_ro[parent]}/{p.name}"
            token[it.name] = inside

    # Substitute token by token (no shell parsing: values like '\t' or ';' reach the script verbatim)
    def sub(template: str) -> list[str]:
        return [re.sub(r"<([^>]+)>", lambda m: token.get(m.group(1).lower(), m.group(0)), t).strip('"')
                for t in template.split()]

    cmd = sub(b.command)
    if cmd[:2] != ["docker", "run"]:
        raise BalaError("only 'docker run ...' commands are supported by the runner")
    argv = cmd[:2] + ["--name", container_name] + cmd[2:] + mounts + [b.image] \
        + b.script.split() + sub(b.usage)
    return argv, {"scratch": str(scratch)}
