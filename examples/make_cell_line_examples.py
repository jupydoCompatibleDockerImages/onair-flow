#!/usr/bin/env python3
"""
Builds the anonymised processed examples (ATAC fragments + RNA matrix) from two cancer cell lines:
a fixed random subset of cells per line, cell barcodes replaced by new random barcodes (the same in ATAC and RNA),
sample names replaced by sample_A / sample_B, RNA matrix reduced to the Gene Expression features.

Fragments are downsampled to about <frags_per_cell> per cell (each fragment kept with the same probability), so the
example is small enough to live in the repository.

Usage: make_cell_line_examples.py <out_dir> <n_cells> <frags_per_cell> NAME:FRAGMENTS:QC_BARCODES:RNA_DIR [...]
  RNA_DIR holds barcodes.tsv, features.tsv (with gene coordinates) and matrix.mtx (cellranger-arc, uncompressed)
"""
import gzip
import sys
from pathlib import Path

import numpy as np
import pysam
import scipy.io
import scipy.sparse as sp

out, n_cells, per_cell = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
rng = np.random.default_rng(20261208)
used = set()


def new_barcode():
    while True:
        b = "".join(rng.choice(list("ACGT"), 16)) + "-1"
        if b not in used:
            used.add(b)
            return b


for spec in sys.argv[4:]:
    name, frag, qc, rna = spec.split(":")
    d = out / name
    (d / "filtered_feature_bc_matrix").mkdir(parents=True, exist_ok=True)
    rna_bc = [l.strip() for l in open(f"{rna}/barcodes.tsv")]
    pool = sorted(set(l.strip() for l in open(qc)) & set(rna_bc))
    cells = sorted(rng.choice(pool, n_cells, replace=False))
    remap = {c: new_barcode() for c in cells}

    # ATAC fragments of the selected cells, barcode column replaced, bgzipped + tabix
    tmp = d / "atac_fragments.tsv"
    lines = []
    with gzip.open(frag, "rt") as fi:
        for line in fi:
            if line.startswith("#"):
                continue                      # header lines carry run metadata: dropped
            f = line.split("\t")
            if f[3] in remap:
                f[3] = remap[f[3]]
                lines.append("\t".join(f))
    keep = min(1.0, per_cell * n_cells / max(1, len(lines)))
    sel = rng.random(len(lines)) < keep
    n = int(sel.sum())
    with open(tmp, "w") as fo:
        fo.writelines(l for l, k in zip(lines, sel) if k)
    pysam.tabix_index(str(tmp), preset="bed", force=True)
    with open(d / "barcodes.tsv", "w") as fo:
        fo.write("\n".join(sorted(remap.values())) + "\n")

    # RNA: selected cells, Gene Expression features only
    feats = [l.rstrip("\n").split("\t") for l in open(f"{rna}/features.tsv")]
    gex = np.array([f[2] == "Gene Expression" for f in feats])
    m = sp.csc_matrix(scipy.io.mmread(f"{rna}/matrix.mtx"))
    col = {b: i for i, b in enumerate(rna_bc)}
    order = sorted(cells, key=lambda c: remap[c])
    sub = m[:, [col[c] for c in order]].tocsr()[gex]
    with gzip.open(d / "filtered_feature_bc_matrix" / "matrix.mtx.gz", "wb") as fo:
        scipy.io.mmwrite(fo, sp.coo_matrix(sub).astype(np.int32), field="integer")
    with gzip.open(d / "filtered_feature_bc_matrix" / "features.tsv.gz", "wt") as fo:
        fo.write("".join("\t".join(f) + "\n" for f, g in zip(feats, gex) if g))
    with gzip.open(d / "filtered_feature_bc_matrix" / "barcodes.tsv.gz", "wt") as fo:
        fo.write("".join(remap[c] + "\n" for c in order))
    print(f"{name}: {n_cells} cells, {n:,} fragments, {int(gex.sum())} genes")
