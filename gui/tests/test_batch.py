"""Tests of the batch helpers (sample sheets, folder detection, placeholder filling)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from batch import fill, parse_sheet, placeholders, scan_folder  # noqa: E402

WF = {"name": "multiome", "nodes": [
    {"id": "n1", "module": "onair_multiome/decrypt", "values": {"files": "*{sample}*"}},
    {"id": "n2", "module": "onair_multiome/arc_count",
     "values": {"sample_id": "{sample}", "atac_prefix": "LBCL_scAtlas_{sample}_snATAC", "threads": "16"}}],
    "edges": [{"from": "n1", "from_port": "outdir", "to": "n2", "to_port": "fastqdir", "subpath": ""}]}


def test_parse_sheet_csv_and_tsv():
    assert parse_sheet("sample,patient\nA,1\nB,2\n") == [{"sample": "A", "patient": "1"}, {"sample": "B", "patient": "2"}]
    assert parse_sheet("sample\tx\nA\t1\n") == [{"sample": "A", "x": "1"}]
    for bad in ("", "name\nA", "sample\nA\nA", "sample,x\n,1"):
        with pytest.raises(ValueError):
            parse_sheet(bad)


def test_scan_folder(tmp_path):
    for s in ("1015-02_1_1", "1034-01_1_1"):
        for r in ("R1", "R2", "R3"):
            (tmp_path / f"LBCL_scAtlas_{s}_snATAC_S1_L001_{r}_001.fastq.gz.c4gh").write_text("x")
    (tmp_path / "notes.txt").write_text("x")
    rows = scan_folder(tmp_path, r"^LBCL_scAtlas_(?P<sample>.+)_snATAC_S1_L001_(?P<read>R\d)_001")
    assert [r["sample"] for r in rows] == ["1015-02_1_1", "1034-01_1_1"]
    assert rows[0]["n_files"] == 3 and rows[0]["read"] == "R1"
    with pytest.raises(ValueError):
        scan_folder(tmp_path, r"(?P<id>.+)")                  # no sample group


def test_fill_and_placeholders():
    assert placeholders(WF) == {"sample"}
    wf = fill(WF, {"sample": "1015-02_1_1"})
    assert wf["nodes"][0]["values"]["files"] == "*1015-02_1_1*"
    assert wf["nodes"][1]["values"]["atac_prefix"] == "LBCL_scAtlas_1015-02_1_1_snATAC"
    assert wf["nodes"][1]["values"]["threads"] == "16"
    assert WF["nodes"][1]["values"]["sample_id"] == "{sample}"   # original untouched
    with pytest.raises(ValueError):
        fill({"nodes": [{"values": {"x": "{missing}"}}]}, {"sample": "A"})
