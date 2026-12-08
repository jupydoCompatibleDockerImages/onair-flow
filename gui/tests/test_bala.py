"""Tests of the .bala parser, the docker command builder and the [output] extension."""
import glob
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from bala import BalaError, singularity_to_docker, split_args, _ext, _stem, build_command, collect_outputs, parse, planned_outputs, render_path  # noqa: E402

REPO = Path(__file__).resolve().parents[2]

BALA = """
[research]
name=demo
[run]
command=docker run --rm
script=bash /run.sh
image=demo:1
usage=<inputdir> <outdir> <matrix_path> <sep> <sample>
[directory]
name=workDir
flag=io
mount=/workDir
[directory]
name=inputDir
flag=ro
mount=/in
[directory]
name=outDir
flag=out
mount=/out
[file]
name=matrix_path
format=tsv
[parameter]
name=sep
values=',',';','\\t','tab'
default=tab
[parameter]
name=sample
default=S1
[output]
name=de
path=<stem(matrix_path)>_DE.txt
format=tsv
[output]
name=per_sample
pattern=*.genes.results
multiple=true
[output]
name=bam
regex=^<sample>
"""


@pytest.mark.parametrize("path", sorted(glob.glob(str(REPO / "catalog" / "*" / "*.bala"))))
def test_catalog_parses_without_warnings(path):
    b = parse(Path(path).read_text(), path)
    assert b.warnings == [], b.warnings
    assert any(i.name == "workdir" for i in b.items)


def test_names_lowercased_and_ports():
    b = parse(BALA)
    names = {i.name: i for i in b.items}
    assert {"workdir", "inputdir", "outdir", "matrix_path", "sep", "sample", "de", "per_sample"} <= set(names)
    assert names["inputdir"].is_input and not names["inputdir"].is_output
    assert names["outdir"].is_output and names["de"].is_output and not names["de"].is_input
    assert names["sep"].values == [",", ";", "\\t", "tab"]
    assert names["matrix_path"].format == "tsv"


@pytest.mark.parametrize("name,stem,ext", [
    ("experiment_counts.txt", "experiment_counts", ".txt"),
    ("reads_R1.fastq.gz", "reads_R1", ".fastq.gz"),
    ("noext", "noext", ""),
    ("/a/b/x.tar.gz", "x", ".tar.gz"),
])
def test_stem_ext(name, stem, ext):
    assert _stem(name) == stem and _ext(name) == ext


def test_render_path():
    b = parse(BALA)
    vals = {"matrix_path": "/data/experiment_counts.txt", "sample": "S7", "outdir": "/r"}
    assert render_path(b, "<stem(matrix_path)>_DE.txt", vals) == "experiment_counts_DE.txt"
    assert render_path(b, "<sample>/outs/<basename(matrix_path)>", vals) == "S7/outs/experiment_counts.txt"
    assert render_path(b, "<sample>.bam", {"outdir": "/r"}) == "S1.bam"          # parameter default
    for bad in ("../x", "/etc/passwd"):
        with pytest.raises(BalaError):
            render_path(b, bad, vals)
    with pytest.raises(BalaError):
        render_path(b, "<nope(matrix_path)>", vals)
    assert planned_outputs(b, vals) == {"de": "/r/experiment_counts_DE.txt"}


def test_build_command(tmp_path):
    b = parse(BALA)
    (tmp_path / "in").mkdir()
    m = tmp_path / "counts.txt"
    m.write_text("x")
    vals = {"workdir": str(tmp_path / "wd"), "inputdir": str(tmp_path / "in"), "outdir": str(tmp_path / "out"),
            "matrix_path": str(m), "sep": "\\t"}
    argv, info = build_command(b, vals, "c1")
    assert argv[:4] == ["docker", "run", "--name", "c1"]
    assert f"{tmp_path / 'in'}:/in:ro" in argv                         # flag=ro
    assert argv[-5:] == ["/in", "/out", "/workDir/counts.txt", "\\t", "S1"]   # verbatim values, file copied
    assert (Path(info["scratch"]) / "counts.txt").exists()
    with pytest.raises(BalaError):
        build_command(b, {**vals, "sep": "|"}, "c2")                    # not in values=


def test_collect_outputs(tmp_path):
    b = parse(BALA)
    out = tmp_path / "out"
    out.mkdir()
    vals = {"outdir": str(out), "matrix_path": "/d/experiment_counts.txt", "sample": "S1"}
    (out / "experiment_counts_DE.txt").write_text("x")
    (out / "a.genes.results").write_text("x")
    (out / "b.genes.results").write_text("x")
    (out / "S1.bam").write_text("x")
    got = collect_outputs(b, vals)
    assert got["de"].endswith("experiment_counts_DE.txt")
    assert [Path(p).name for p in got["per_sample"]] == ["a.genes.results", "b.genes.results"]
    (out / "S1_other.bam").write_text("x")                              # regex now ambiguous
    with pytest.raises(BalaError, match="expected one file"):
        collect_outputs(b, vals)


def test_regex_named_groups_are_not_placeholders(tmp_path):
    b = parse(BALA.replace("regex=^<sample>", "regex=^(?P<id><sample>)\\.bam$"))
    assert b.warnings == []
    out = tmp_path / "out"
    out.mkdir()
    for n in ("S1.bam", "S1x.bam", "experiment_counts_DE.txt", "a.genes.results"):
        (out / n).write_text("x")
    got = collect_outputs(b, {"outdir": str(out), "matrix_path": "/d/experiment_counts.txt"})
    assert got["bam"].endswith("/S1.bam")


def test_split_args_keeps_quotes_and_backslashes():
    assert split_args('a "b c" \\t x\'y z\'') == ["a", "b c", "\\t", "xy z"]
    assert split_args('sh -c "cat /in/*<s>* | wc -l > /out/<s>.txt"') == ["sh", "-c", "cat /in/*<s>* | wc -l > /out/<s>.txt"]
    assert split_args("<inputdir> <outdir>") == ["<inputdir>", "<outdir>"]


def test_singularity_translation():
    cmd, img = singularity_to_docker(["singularity", "exec", "--writable-tmpfs", "-B", "/a:/b,/c:/d:ro", "--env", "X=1"],
                                     "docker://quay.io/biocontainers/seqkit:2.8.1--h9ee0642_0")
    assert img == "quay.io/biocontainers/seqkit:2.8.1--h9ee0642_0"
    assert cmd == ["docker", "run", "--rm", "-v", "/a:/b", "-v", "/c:/d:ro", "-e", "X=1"]
    with pytest.raises(BalaError):
        singularity_to_docker(["singularity", "exec"], "/images/tool.sif")




def test_value_names_are_case_insensitive(tmp_path):
    """Values given as 'projectDir' must reach the item 'projectdir' (and its path check)."""
    import engine as eng
    src = tmp_path / "in"; src.mkdir()
    b = parse("[run]\ncommand=docker run\nimage=x\nscript=s\n[directory]\nname=workDir\nflag=io\nmount=/w\n"
              "[directory]\nname=projectDir\nflag=io\nmount=/data\n", "t.bala")
    e = eng.Engine.__new__(eng.Engine)
    job = {"run_dir": str(tmp_path / "run"), "edges": []}
    vals = e._resolve(job, {"id": "n1", "values": {"projectDir": str(src)}}, b, {})
    assert vals["projectdir"] == str(src)


# ── modules uploaded by non-admin users: only a safe docker command ──
from bala import check_restricted, check_restricted_bala  # noqa: E402


def _user_bala(command, image="demo:1"):
    return parse(BALA.replace("command=docker run --rm", f"command={command}").replace("image=demo:1", f"image={image}"))


@pytest.mark.parametrize("command", ["docker run --rm", "docker run --rm --init -e LANG=C -w /data",
                                     "singularity exec --cleanenv"])
def test_restricted_accepts_plain_commands(command):
    check_restricted_bala(_user_bala(command))


@pytest.mark.parametrize("command", ["docker run --rm --privileged", "docker run --rm -v /:/host",
                                     "docker run --rm --volume=/etc:/etc", "docker run --rm --network host",
                                     "docker run --rm --memory 500g", "docker run --rm --cap-add SYS_ADMIN",
                                     "docker run --rm --pid=host", "docker run --rm --device /dev/sda",
                                     "singularity exec -B /etc:/etc", "docker exec", "docker run --rm <sep>"])
def test_restricted_rejects_host_access(command):
    with pytest.raises(BalaError):
        check_restricted_bala(_user_bala(command))


@pytest.mark.parametrize("image", ["--privileged", "ubuntu -v /:/h", "UPPER/case"])
def test_restricted_rejects_odd_images(image):
    with pytest.raises(BalaError):
        check_restricted(["docker", "run", "--rm"], image)


def test_restricted_is_checked_again_when_the_job_runs(tmp_path):
    b = _user_bala("docker run --rm --privileged")
    b.restricted = True
    with pytest.raises(BalaError):
        build_command(b, {"inputdir": str(tmp_path), "outdir": str(tmp_path / "o"), "matrix_path": str(tmp_path / "m.tsv"),
                          "sample": "s"}, "c1")
