#!/usr/bin/env python3
"""
Shrinks the mini FASTQ example (make_fastq_mini.py) so that it fits in the repository: a fixed random subset of
cells per sample and a fraction of their gene expression reads (ATAC reads are all kept: they are few).

Usage: shrink_fastq.py <in_batch_dir> <atac_whitelist.txt.gz> <gex_whitelist.txt.gz> <out_dir> <n_cells> <gex_fraction>
Output: out_dir/batch/ (all samples) and out_dir/single/ (sample_1, hard links)
"""
import gzip
import os
import sys
from collections import Counter
from pathlib import Path

import numpy as np

IN, WL_ATAC, WL_GEX, OUT, N_CELLS, GEX_FRAC = sys.argv[1:7]
IN, OUT, N_CELLS, GEX_FRAC = Path(IN), Path(OUT), int(N_CELLS), float(GEX_FRAC)
atac2gex = dict(zip((l.strip() for l in gzip.open(WL_ATAC, "rt")), (l.strip() for l in gzip.open(WL_GEX, "rt"))))
rng = np.random.default_rng(20261208)
batch = OUT / "batch"
batch.mkdir(parents=True, exist_ok=True)


def records(path):
    with gzip.open(path, "rt") as f:
        while True:
            rec = [f.readline() for _ in range(4)]
            if not rec[0]:
                return
            yield rec


def path(sample, lib, read, base=IN):
    return base / f"{sample}_{lib}_S1_L001_{read}_001.fastq.gz"


samples = sorted({p.name.split("_gex_")[0] for p in IN.glob("*_gex_S1_L001_R1_001.fastq.gz")})
for s in samples:
    cells = sorted({r[1][:16] for r in records(path(s, "gex", "R1"))})
    keep = set(rng.choice(cells, min(N_CELLS, len(cells)), replace=False))
    for lib, reads, bc in (("gex", ("R1", "R2"), lambda rs: rs[0][1][:16]),
                           ("atac", ("R1", "R2", "R3"), lambda rs: atac2gex.get(rs[1][1].strip()[-16:]))):
        outs = [gzip.open(path(s, lib, r, batch), "wt", compresslevel=9) for r in reads]
        n = 0
        for rs in zip(*(records(path(s, lib, r)) for r in reads)):
            if bc(rs) in keep and (lib == "atac" or rng.random() < GEX_FRAC):
                n += 1
                for k, (fh, rec) in enumerate(zip(outs, rs)):
                    fh.write(f"@{lib}_{n} {k + 1}:N:0:1\n{rec[1]}+\n{rec[3]}")
        for fh in outs:
            fh.close()
        print(f"{s} {lib}: {len(keep)} cells, {n:,} reads", flush=True)

single = OUT / "single"
single.mkdir(exist_ok=True)
for f in sorted(batch.glob("sample_1_*")):
    if not (single / f.name).exists():
        os.link(f, single / f.name)
