#!/usr/bin/env python3
"""
Normal-cell reference for the CNA module from an existing per-cell annotation.

Annotation format (CSV or TSV, optionally .gz, one row per cell, header required):
  barcode   required   cell barcode as in the 10x output, e.g. AAACAGCCAAGTTATC-1
  sample    optional   sample name; required when the file holds more than one sample
  normal    optional   TRUE/FALSE (also yes/no, 1/0); without it every listed cell is normal
  other columns are ignored

Usage: normal_from_annotation.py <annotation> <out_dir> <sample|all>
Writes: normal_barcodes.txt, normal_summary.tsv
"""
import re
import sys
from pathlib import Path

import pandas as pd

TRUE, FALSE = {"true", "yes", "1", "t", "y"}, {"false", "no", "0", "f", "n"}
MIN_NORMAL = 30          # AtaCNV needs at least this many reference cells


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(2)


ann, out, sample = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
out.mkdir(parents=True, exist_ok=True)

try:
    with open(ann, "rb") as fh:
        head = fh.read(2)
    opener = "gzip" if head == b"\x1f\x8b" else None
    first = pd.read_csv(ann, sep="\x01", header=None, nrows=1, dtype=str, compression=opener).iat[0, 0]
    sep = "\t" if "\t" in first else ";" if ";" in first and "," not in first else ","
    df = pd.read_csv(ann, sep=sep, dtype=str, compression=opener)
except Exception as e:  # noqa: BLE001 - report any parsing problem in plain words
    fail(f"cannot read the annotation file as CSV/TSV ({e})")

df.columns = [c.strip().lower() for c in df.columns]
if "barcode" not in df:
    fail("the annotation needs a 'barcode' column. Columns found: " + ", ".join(df.columns[:15]))
df["barcode"] = df["barcode"].str.strip()
bad = ~df["barcode"].fillna("").str.match(r"^[ACGTN]+-\d+$")
if bad.all():
    fail(f"no value of 'barcode' looks like a 10x barcode (e.g. AAACAGCCAAGTTATC-1); first values: "
         + ", ".join(df["barcode"].head(3).astype(str)))
if bad.any():
    print(f"WARNING: {int(bad.sum())} rows with a barcode not in 10x format are ignored")
    df = df[~bad]

if sample not in ("all", "", "dummy"):
    if "sample" not in df:
        fail(f"sample '{sample}' requested but the file has no 'sample' column: add it, "
             "or give a file with the cells of this sample only and set sample=all")
    available = sorted(df["sample"].dropna().unique())
    df = df[df["sample"] == sample]
    if df.empty:
        fail(f"no cells of sample '{sample}' in the annotation. Samples found ({len(available)}): "
             + ", ".join(available[:20]) + (" ..." if len(available) > 20 else ""))
elif "sample" in df and df["sample"].nunique() > 1:
    fail(f"the file holds {df['sample'].nunique()} samples: choose one with the 'sample' parameter")

if "normal" in df:
    v = df["normal"].fillna("").str.strip().str.lower()
    unknown = sorted(set(v) - TRUE - FALSE)
    if unknown:
        fail("column 'normal' must be TRUE/FALSE (or yes/no, 1/0); found: " + ", ".join(unknown[:10]))
    normal = df[v.isin(TRUE)]
else:
    normal = df

barcodes = sorted(set(normal["barcode"]))
if not barcodes:
    fail("no normal cells in the annotation for this sample")
if len(barcodes) < MIN_NORMAL:
    print(f"WARNING: only {len(barcodes)} normal cells (< {MIN_NORMAL}): AtaCNV will choose its reference automatically")

(out / "normal_barcodes.txt").write_text("\n".join(barcodes) + "\n")
pd.DataFrame({"sample": [sample], "annotated_cells": [len(df)], "normal_cells": [len(barcodes)]}).to_csv(
    out / "normal_summary.tsv", sep="\t", index=False)
print(f"[normal_from_annotation] sample {sample}: {len(barcodes)} normal cells of {len(df)} annotated")
