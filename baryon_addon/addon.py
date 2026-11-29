from __future__ import annotations

import contextlib
import io
import os
import re
import subprocess
import tempfile
from pathlib import Path

ADDON_VERSION = "1.2.0"
EXTENSION_KEYS = {"file": {"format"}}                       # extra keys allowed on standard sections
OUTPUT_KEYS = {"name", "directory", "path", "pattern", "regex", "multiple", "optional", "format", "description"}
BOOL = {"true", "false", "yes", "no"}
PLACEHOLDER = re.compile(r"(?<!\?P)<(?:(\w+)\()?(\w+)\)?>")
FUNCS = {"basename", "stem", "ext"}
NAME = re.compile(r"^[A-Za-z0-9_]+$")


def _sections(text: str) -> list[tuple[str, int, dict]]:
    out, cur = [], None
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^\[(\w+)\]$", line)
        if m:
            cur = (m.group(1).lower(), n, {})
            out.append(cur)
        elif cur and "=" in line:
            k, v = line.split("=", 1)
            cur[2][k.strip().lower()] = v.strip()
    return out


def has_extension(text: str) -> bool:
    return any(kind == "output" or (kind in EXTENSION_KEYS and set(c) & EXTENSION_KEYS[kind])
               for kind, _, c in _sections(text))


def strip_extensions(text: str) -> str:
    """The standard (Baryon 1.1) part of a .bala: [output] sections and extension keys removed."""
    out, kind = [], None
    for line in text.splitlines():
        m = re.match(r"^\s*\[(\w+)\]\s*$", line)
        if m:
            kind = m.group(1).lower()
        if kind == "output":
            continue
        if "=" in line and kind in EXTENSION_KEYS and line.split("=", 1)[0].strip().lower() in EXTENSION_KEYS[kind]:
            continue
        out.append(line)
    return "\n".join(out) + "\n"


def _baryon_core(text: str) -> tuple[list[str], list[str]]:
    """Errors and warnings of Baryon's own validator on the standard part."""
    try:
        from baryonlang.functions.parse_and_validate import parse_and_validate
    except ImportError:
        return [], ["Baryon is not installed: only the extension was validated"]
    with tempfile.NamedTemporaryFile("w", suffix=".bala", delete=False) as fh:
        fh.write(strip_extensions(text))
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            result = parse_and_validate(fh.name)
    except Exception as exc:  # noqa: BLE001 - a crash of the validator is reported as an error
        return [f"Baryon validator failed: {exc}"], []
    finally:
        os.unlink(fh.name)
    lines = [re.sub(r"\x1b\[[0-9;]*m", "", l).strip() for l in buf.getvalue().splitlines()]
    errors = [l[7:] for l in lines if l.startswith("Error: ")]
    if result is None and not errors:
        errors = ["rejected by Baryon"]
    return errors, [l[9:] for l in lines if l.startswith("Warning: ")]


def _validate_extension(text: str) -> list[str]:
    errors = []
    secs = _sections(text)
    names = {c.get("name", "").lower() for k, _, c in secs if k != "output"}
    dirs = {c.get("name", "").lower(): c.get("flag", "").lower() for k, _, c in secs if k == "directory"}
    seen = set()
    for kind, line, c in secs:
        if kind in EXTENSION_KEYS:
            fmt = c.get("format")
            if fmt is not None and not NAME.match(fmt):
                errors.append(f"Line {line}: format= must be a single word (letters, digits, _)")
        if kind != "output":
            continue
        where = f"Line {line} [output]"
        name = c.get("name", "")
        if not name:
            errors.append(f"{where}: missing name=")
            continue
        if not NAME.match(name):
            errors.append(f"{where}: name '{name}' may contain only letters, digits and _")
        if name.lower() in names or name.lower() in seen:
            errors.append(f"{where}: name '{name}' is already used by another section")
        seen.add(name.lower())
        unknown = set(c) - OUTPUT_KEYS
        if unknown:
            errors.append(f"{where} '{name}': unknown keyword(s) {', '.join(sorted(unknown))}")
        how = [k for k in ("path", "pattern", "regex") if c.get(k)]
        if len(how) != 1:
            errors.append(f"{where} '{name}': exactly one of path=, pattern=, regex= is required")
        d = c.get("directory", "outdir").lower()
        if d not in dirs:
            errors.append(f"{where} '{name}': directory '{d}' is not a declared [directory]")
        elif dirs[d] not in ("out", "io") and d != "outdir":
            errors.append(f"{where} '{name}': directory '{d}' must have flag=out or flag=io")
        for k in ("multiple", "optional"):
            if k in c and c[k].lower() not in BOOL:
                errors.append(f"{where} '{name}': {k}= must be true/false/yes/no")
        for k in how:
            for func, ph in PLACEHOLDER.findall(c[k]):
                if func and func not in FUNCS:
                    errors.append(f"{where} '{name}': unknown function {func}() (use {', '.join(sorted(FUNCS))})")
                if ph.lower() not in names:
                    errors.append(f"{where} '{name}': placeholder <{ph}> has no matching section")
        if c.get("path"):
            p = PLACEHOLDER.sub("x", c["path"])
            if p.startswith("/") or ".." in Path(p).parts:
                errors.append(f"{where} '{name}': path= must stay inside its directory")
        if c.get("regex"):
            try:
                re.compile(PLACEHOLDER.sub("x", c["regex"]))
            except re.error as e:
                errors.append(f"{where} '{name}': invalid regex ({e})")
    return errors


def validate(text: str) -> tuple[bool, list[str], list[str]]:
    """(valid, errors, warnings) of a .bala, standard part by Baryon and extension by this addon."""
    errors, warnings = _baryon_core(text)
    errors += _validate_extension(text)
    return not errors, errors, warnings


def generate(bala: str | Path, lang: str, out_dir: str | Path, function: bool = False) -> subprocess.CompletedProcess:
    """Baryon front ends for a .bala (extensions removed, so the result equals Baryon's)."""
    bala, out_dir = Path(bala), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / bala.name).write_text(strip_extensions(bala.read_text()))
    cmd = ["baryon", bala.name, "-l", lang, "-w"] + (["-f"] if function else [])
    return subprocess.run(cmd, cwd=out_dir, capture_output=True, text=True, stdin=subprocess.DEVNULL)
