#!/usr/bin/env python3
"""
Build the cells x 1Mb-bins count matrix from a 10x fragment file.
Each unique fragment counts once (column 5 = PCR duplicates is ignored).

Usage: build_matrix.py <fragments.tsv.gz> <barcodes.tsv[.gz]> <bins.csv> <out.rds>
"""
import gzip
import sys

import numpy as np
import pandas as pd
import pyreadr

FRAG, BARCODES, BINS, OUT = sys.argv[1:5]
K = 1_000_000
CHUNK = 10_000_000


def read_lines(path):
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt") as fh:
        return [l.strip().split("\t")[0] for l in fh if l.strip()]


bins = pd.read_csv(BINS)
bins.columns = [c.lower() for c in bins.columns]
bins["start"] = bins["start"].astype(np.int64)
bins["end"] = bins["end"].astype(np.int64)
chroms = list(dict.fromkeys(bins["chr"]))
# dense lookup: (chrom index, Mb index) -> column
max_mb = int(bins["start"].max() // K) + 1
lut = np.full((len(chroms), max_mb + 1), -1, dtype=np.int32)
chr_idx = {c: i for i, c in enumerate(chroms)}
for col, (c, s) in enumerate(zip(bins["chr"], bins["start"])):
    lut[chr_idx[c], s // K] = col

barcodes = read_lines(BARCODES)
bc_idx = {b: i for i, b in enumerate(barcodes)}
counts = np.zeros((len(barcodes), len(bins)), dtype=np.int32)
print(f"[build_matrix] {len(barcodes)} cells x {len(bins)} bins", flush=True)

n_read = n_used = 0
reader = pd.read_csv(FRAG, sep="\t", header=None, comment="#", usecols=[0, 1, 3],
                     names=["chr", "start", "bc"], dtype={"chr": str, "start": np.int64, "bc": str},
                     chunksize=CHUNK, engine="c")
for ch in reader:
    n_read += len(ch)
    ci = ch["chr"].map(chr_idx)
    ri = ch["bc"].map(bc_idx)
    ok = ci.notna().values & ri.notna().values
    if not ok.any():
        continue
    ci = ci.values[ok].astype(np.int64)
    ri = ri.values[ok].astype(np.int64)
    mb = np.minimum(ch["start"].values[ok] // K, max_mb)
    col = lut[ci, mb]
    good = col >= 0
    np.add.at(counts, (ri[good], col[good]), 1)
    n_used += int(good.sum())
    print(f"[build_matrix] {n_read:,} fragments read, {n_used:,} in cells/bins", flush=True)

names = [f"{c}_{s}_{e}" for c, s, e in zip(bins["chr"], bins["start"], bins["end"])]
df = pd.DataFrame(counts, index=barcodes, columns=names)
pyreadr.write_rds(OUT, df)
print(f"[build_matrix] saved {OUT}: {n_used:,} fragments, "
      f"{int((counts.sum(1) > 0).sum())} non-empty cells", flush=True)
