"""
.bala parser and docker command builder.

Follows the Baryon semantics (github.com/Fairflow-BioinformaticsFramework/baryonlang):
names lowercased, workdir mandatory (a numbered scratch dir is created inside it),
[file] copied into the scratch dir unless flag=ro / copy=false, optional items take "dummy".
Unknown keywords are kept but ignored.

Extension (onair-flow): [output] sections declare the files a module produces, so that workflows can
connect a specific file instead of a whole folder. The name can be
  path=      a template resolved before the run: constants, <param> values, the basename of a
             <file>/<directory> input, and the functions basename(), stem(), ext(),
             e.g. path=<stem(matrix_path)>_DE.txt
  pattern=   a glob evaluated on the produced files, e.g. pattern=*.genes.results
  regex=     a regular expression on the paths relative to the output directory
with multiple=true for a collection (otherwise exactly one file must match). Baryon ignores
unknown sections, so these .bala files still work with the standard generators. Parsing is lenient (warnings instead of errors) so that
.bala files written for older Baryon versions still load.
"""
from __future__ import annotations

import glob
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
    kind: str                     # file | directory | parameter | output
    name: str
    description: str = ""
    flag: str = ""
    mount: str = ""
    copy: bool | None = None
    optional: bool = False
    quote: bool = False
    default: str = ""
    values: list[str] = field(default_factory=list)
    # [output] only
    directory: str = ""
    path: str = ""
    pattern: str = ""
    regex: str = ""
    multiple: bool = False
    format: str = ""              # also allowed on [file]: expected file type, used to check connections

    @property
    def is_input(self) -> bool:
        if self.kind == "output":
            return False
        if self.kind == "file":
            return True
        return self.kind == "directory" and self.name != "workdir" and self.flag in ("in", "ro", "io", "")

    @property
    def is_output(self) -> bool:
        if self.kind == "output":
            return True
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
    restricted: bool = False      # uploaded by a non-admin user: only a safe 'docker run' (see check_restricted)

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
        if kind not in ("file", "directory", "parameter", "output"):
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
            directory=s.get("directory", "outdir").strip().lower(),
            path=s.get("path", "").strip(), pattern=s.get("pattern", "").strip(), regex=s.get("regex", "").strip(),
            multiple=s.get("multiple", "").strip().lower() in TRUE,
            format=s.get("format", "").strip().lower(),
        )
        if kind == "output" and sum(bool(x) for x in (it.path, it.pattern, it.regex)) != 1:
            warnings.append(f"[output] '{name}' needs exactly one of path=, pattern=, regex= (ignored)")
            continue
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

    for it in items:
        if it.kind == "output":
            d = next((i for i in items if i.name == it.directory and i.kind == "directory"), None)
            if d is None:
                warnings.append(f"[output] '{it.name}': directory '{it.directory}' is not declared")
            for ph in re.findall(r"(?<!\?P)<(?:\w+\()?(\w+)\)?>", it.path + it.pattern + it.regex):
                if not any(i.name == ph.lower() and i.kind != "output" for i in items):
                    warnings.append(f"[output] '{it.name}': placeholder <{ph}> has no matching section")
            if it.regex:
                try:
                    re.compile(it.regex)
                except re.error as e:
                    warnings.append(f"[output] '{it.name}': invalid regex ({e})")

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


# A .bala uploaded by a non-admin user may not choose docker options: anything beyond these could reach the host
# (volumes, --privileged, capabilities, devices, host network/pid) or lift the resource caps (--memory, --cpus).
RESTRICTED_FLAGS = {"--rm", "--init", "-i", "-t", "-it"}
RESTRICTED_WITH_VALUE = {"-e", "--env", "-w", "--workdir"}
IMAGE_RE = re.compile(r"^(docker://)?[a-z0-9][a-z0-9._/-]*(:[\w.-]+)?(@sha256:[0-9a-f]{64})?$")


def check_restricted(cmd: list[str], image: str):
    """Raise BalaError unless cmd is 'docker run' with only harmless options and image is a plain image name."""
    if cmd[:2] != ["docker", "run"]:
        raise BalaError("uploaded modules must use 'docker run' (or 'singularity exec' without binds)")
    i = 2
    while i < len(cmd):
        a = cmd[i]
        if a in RESTRICTED_FLAGS:
            i += 1
        elif a in RESTRICTED_WITH_VALUE and i + 1 < len(cmd):
            i += 2
        elif any(a.startswith(f + "=") for f in ("--env", "--workdir")):
            i += 1
        else:
            raise BalaError(f"docker option '{a}' is not allowed in an uploaded module "
                            f"(allowed: {', '.join(sorted(RESTRICTED_FLAGS | RESTRICTED_WITH_VALUE))}); "
                            "folders are mounted from the [directory]/[file] sections")
    if not IMAGE_RE.match(image):
        raise BalaError(f"invalid image name: {image}")


def check_restricted_bala(b: "Bala"):
    """Upload-time check of a non-admin .bala (the same check runs again before every job)."""
    if re.search(r"<[^>]+>", b.command):
        raise BalaError("uploaded modules cannot use placeholders in the [run] command")
    cmd, image = split_args(b.command), b.image
    if cmd and cmd[0] in ("singularity", "apptainer"):
        if any(a in ("-B", "--bind", "--mount") or a.startswith(("--bind=", "-B=")) for a in cmd):
            raise BalaError("uploaded modules cannot bind host folders: use [directory]/[file] sections")
        cmd, image = singularity_to_docker(cmd, image)
    check_restricted(cmd, image)


def split_args(template: str) -> list[str]:
    """Split on whitespace; "..." or '...' keeps spaces in one argument. Backslashes stay as written
    (no shell parsing), so values like \\t reach the script unchanged."""
    out = []
    for m in re.finditer(r'(?:"[^"]*"|\'[^\']*\'|[^\s"\']+)+', template):
        out.append(re.sub(r'"([^"]*)"|\'([^\']*)\'', lambda q: q.group(1) if q.group(1) is not None else q.group(2), m.group(0)))
    return out


SINGULARITY_IGNORED = {"--writable-tmpfs", "--writable", "--cleanenv", "-e", "--containall", "-c",
                       "--contain", "--no-home", "--nv", "--compat", "--no-mount", "--fakeroot"}


def singularity_to_docker(cmd: list[str], image: str) -> tuple[list[str], str]:
    """Run a Singularity/Apptainer .bala with Docker: docker:// images, binds and env are kept,
    Singularity-only options are dropped (the GUI runs every job with Docker)."""
    if image.startswith("docker://"):
        image = image[len("docker://"):]
    elif image.startswith(("library://", "shub://", "oras://")) or image.endswith(".sif"):
        raise BalaError(f"Singularity image {image} cannot run with Docker: use a docker:// image")
    out = ["docker", "run", "--rm"]
    args = cmd[2:] if len(cmd) > 1 and cmd[1] in ("exec", "run") else cmd[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-B", "--bind", "--mount") and i + 1 < len(args):
            for bind in args[i + 1].split(","):
                parts = bind.split(":")
                out += ["-v", ":".join(parts[:2] if len(parts) > 1 else [parts[0], parts[0]])
                        + (":ro" if len(parts) > 2 and parts[2] == "ro" else "")]
            i += 2
        elif a.startswith(("--bind=", "-B=")):
            args[i:i + 1] = ["-B", a.split("=", 1)[1]]
        elif a in ("--env", "--pwd") and i + 1 < len(args):
            out += ["-e" if a == "--env" else "-w", args[i + 1]]
            i += 2
        elif a in SINGULARITY_IGNORED or a.startswith("--"):
            i += 1
        else:
            i += 1
    return out, image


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
        if it.kind == "output":
            continue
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
        return [re.sub(r"<([^>]+)>", lambda m: token.get(m.group(1).lower(), m.group(0)), t) for t in split_args(template)]

    cmd = sub(b.command)
    image = b.image
    if cmd and cmd[0] in ("singularity", "apptainer"):
        cmd, image = singularity_to_docker(cmd, image)
    if cmd[:2] != ["docker", "run"]:
        raise BalaError("the command must be 'docker run ...' or 'singularity exec ...'")
    if b.restricted:
        check_restricted(cmd, image)
    argv = cmd[:2] + ["--name", container_name] + cmd[2:] + mounts + [image] \
        + split_args(b.script) + sub(b.usage)
    return argv, {"scratch": str(scratch)}


# ── [output] resolution ──────────────────────────────────────────────────────
ARCHIVE_EXT = (".gz", ".bz2", ".xz", ".zst", ".zip")


def _stem(name: str) -> str:
    """counts.txt -> counts, reads_R1.fastq.gz -> reads_R1"""
    name = Path(name).name
    for e in ARCHIVE_EXT:
        if name.endswith(e):
            name = name[: -len(e)]
            break
    return name.rsplit(".", 1)[0] if "." in name.lstrip(".") else name


def _ext(name: str) -> str:
    name = Path(name).name
    return name[len(_stem(name)):]


FUNCS = {"basename": lambda v: Path(v).name, "stem": _stem, "ext": _ext}


def render_path(b: Bala, template: str, values: dict[str, str], escape=None) -> str:
    """Resolve <param>, <input> (basename) and <func(name)> in an output path template.
    escape: applied to substituted values (re.escape for regex=, glob.escape for pattern=)."""
    def value(name: str) -> str:
        it = b.item(name.lower())
        if it is None:
            raise BalaError(f"unknown placeholder <{name}>")
        v = values.get(it.name) or it.default
        if not v or v == "dummy":
            raise BalaError(f"<{name}> has no value")
        return Path(v).name if it.kind in ("file", "directory") else v

    def sub(m):
        func, name = m.group(1), m.group(2)
        if func and func not in FUNCS:
            raise BalaError(f"unknown function {func}() (use {', '.join(FUNCS)})")
        v = value(name)
        v = FUNCS[func](v) if func else v
        return escape(v) if escape else v

    out = re.sub(r"(?<!\?P)<(?:(\w+)\()?(\w+)\)?>", sub, template)
    if escape is None and (".." in Path(out).parts or out.startswith("/")):
        raise BalaError(f"output path must stay inside its directory: {out}")
    return out


def planned_outputs(b: Bala, values: dict[str, str]) -> dict[str, str]:
    """Outputs known before the run (path= templates); collections and patterns are resolved later."""
    out = {}
    for it in b.items:
        if it.kind == "output" and it.path and values.get(it.directory):
            try:
                out[it.name] = str(Path(values[it.directory]) / render_path(b, it.path, values))
            except BalaError:
                pass
    return out


def collect_outputs(b: Bala, values: dict[str, str]) -> dict[str, str | list[str]]:
    """After a successful run: locate every declared output, failing if one is missing or ambiguous."""
    out: dict[str, str | list[str]] = {}
    for it in b.items:
        if it.kind != "output":
            continue
        base = Path(values.get(it.directory, ""))
        if it.path:
            found = [base / render_path(b, it.path, values)]
            found = [p for p in found if p.exists()]
        elif it.pattern:
            pat = render_path(b, it.pattern, values, escape=glob.escape)
            if ".." in Path(pat).parts or pat.startswith("/"):
                raise BalaError(f"output '{it.name}': pattern must stay inside its directory")
            found = sorted(p for p in base.glob(pat) if p.exists())
        else:
            rx = re.compile(render_path(b, it.regex, values, escape=re.escape))
            found = sorted(p for p in base.rglob("*") if rx.search(str(p.relative_to(base))))
        if it.multiple:
            if not found and not it.optional:
                raise BalaError(f"output '{it.name}': nothing matches in {base}")
            out[it.name] = [str(p) for p in found]
        else:
            if len(found) != 1 and not (it.optional and not found):
                what = it.path or it.pattern or it.regex
                raise BalaError(f"output '{it.name}': expected one file for '{what}' in {base}, found {len(found)}")
            if found:
                out[it.name] = str(found[0])
    return out
