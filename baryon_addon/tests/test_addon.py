"""Tests of the Baryon 1.2 addon (backward compatibility and [output] validation)."""
import glob
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from baryon_addon import has_extension, strip_extensions, validate  # noqa: E402

baryon = pytest.importorskip("baryonlang")

STANDARD = """[research]
name=demo
[run]
command=docker run --rm
script=bash /run.sh
image=demo:1
usage=<outdir> <matrix_path> <sample>
[directory]
name=workDir
flag=io
mount=/workDir
[directory]
name=outDir
flag=out
mount=/out
[file]
name=matrix_path
[parameter]
name=sample
default=S1
"""

OUTPUT = """[output]
name=de
path=<stem(matrix_path)>_DE.txt
"""


def test_standard_bala_is_unchanged_and_valid():
    assert not has_extension(STANDARD)
    assert strip_extensions(STANDARD).strip() == STANDARD.strip()
    ok, errors, _ = validate(STANDARD)
    assert ok, errors


def test_standard_errors_come_from_baryon():
    ok, errors, _ = validate(STANDARD.replace("[run]\n", ""))
    assert not ok and any("[run]" in e for e in errors)


def test_extension_is_valid_and_stripped_for_baryon():
    text = STANDARD + OUTPUT
    assert has_extension(text)
    assert "[output]" not in strip_extensions(text)
    ok, errors, _ = validate(text)
    assert ok, errors


@pytest.mark.parametrize("section,message", [
    ("[output]\npath=x.txt\n", "missing name"),
    ("[output]\nname=a\npath=x\npattern=*.y\n", "exactly one of"),
    ("[output]\nname=a\n", "exactly one of"),
    ("[output]\nname=a\npath=x\ncolour=red\n", "unknown keyword"),
    ("[output]\nname=a\ndirectory=nope\npath=x\n", "not a declared"),
    ("[output]\nname=a\npath=<missing>.txt\n", "no matching section"),
    ("[output]\nname=a\npath=<upper(sample)>.txt\n", "unknown function"),
    ("[output]\nname=a\npath=../etc/passwd\n", "inside its directory"),
    ("[output]\nname=a\nregex=([\n", "invalid regex"),
    ("[output]\nname=sample\npath=x\n", "already used"),
    ("[output]\nname=a\npath=x\nmultiple=maybe\n", "multiple="),
])
def test_extension_errors(section, message):
    ok, errors, _ = validate(STANDARD + section)
    assert not ok and any(message in e for e in errors), errors


def test_named_groups_in_regex_are_not_placeholders():
    ok, errors, _ = validate(STANDARD + "[output]\nname=a\nregex=^(?P<id><sample>)\\.bam$\n")
    assert ok, errors


@pytest.mark.parametrize("path", sorted(glob.glob(str(REPO / "catalog" / "*" / "*.bala"))))
def test_catalog_is_valid(path):
    ok, errors, _ = validate(Path(path).read_text())
    assert ok, errors
