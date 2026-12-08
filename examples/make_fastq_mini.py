#!/usr/bin/env python3
"""
Builds the mini FASTQ example from the public 10x Genomics multiome dataset "PBMC from a healthy donor,
granulocytes removed through cell sorting (3k)" (CC BY 4.0): two small samples of 100 cells each, plus the same
first sample in a folder of its own.

Cells are the most frequent barcodes present in both libraries (ATAC barcodes are translated to gene expression
barcodes with the cellranger-arc whitelists, same line = same cell). One lane per library is used, so a cell keeps
about half of its RNA reads and a quarter of its ATAC reads (a few thousand fragments, the depth of patient
samples). Read names are replaced by neutral ones (no instrument, run or flowcell); index reads are dropped.

Usage: make_fastq_mini.py <fastqs.tar> <atac_whitelist.txt.gz> <gex_whitelist.txt.gz> <out_dir>
Output: out_dir/batch/sample_{1,2}_{atac,gex}_S1_L001_R*_001.fastq.gz and out_dir/single/ (sample_1, hard links)
"""
import gzip
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import numpy as np

TAR, WL_ATAC, WL_GEX, OUT = sys.argv[1:5]
OUT = Path(OUT)
DS = "pbmc_granulocyte_sorted_3k"
GEX = {r: f"{DS}/gex/{DS}_S1_L003_{r}_001.fastq.gz" for r in ("R1", "R2")}
ATAC = {r: f"{DS}/atac/{DS}_S12_L001_{r}_001.fastq.gz" for r in ("R1", "R2", "R3")}
N_CELLS, N_SAMPLES = 100, 2
COMP = str.maketrans("ACGTN", "TGCAN")


def records(member):
    """FASTQ records (header, seq, plus, qual) streamed from a member of the tar (tar | gzip -dc)."""
    p = subprocess.Popen(f"tar -xOf '{TAR}' '{member}' | gzip -dc", shell=True, stdout=subprocess.PIPE, text=True,
                         bufsize=1 << 20)
    it = iter(p.stdout)
    for h in it:
        yield h, next(it), next(it), next(it)
    p.wait()


def log(m):
    print(f"[fastq_mini] {m}", flush=True)


wl_atac = [l.strip() for l in gzip.open(WL_ATAC, "rt")]
wl_gex = [l.strip() for l in gzip.open(WL_GEX, "rt")]
atac2gex = dict(zip(wl_atac, wl_gex))
gex_set = set(wl_gex)

# ── pass 1: barcode counts ──
gc = Counter(s[:16] for _, s, _, _ in records(GEX["R1"]))
log(f"gene expression: {sum(gc.values()):,} reads")
raw = Counter(s.strip()[-16:] for _, s, _, _ in records(ATAC["R2"]))   # R2 (i5): barcode = last 16 bp (after a spacer if any)
fwd = sum(n for b, n in raw.items() if b in atac2gex)
rev = sum(n for b, n in raw.items() if b.translate(COMP)[::-1] in atac2gex)
orient = (lambda b: b) if fwd >= rev else (lambda b: b.translate(COMP)[::-1])
log(f"ATAC: {sum(raw.values()):,} reads, barcodes {'as read' if fwd >= rev else 'reverse-complemented'} "
    f"({max(fwd, rev):,} on the whitelist)")
ac = Counter()
for b, n in raw.items():
    g = atac2gex.get(orient(b))
    if g:
        ac[g] += n
top_g = {b for b, _ in gc.most_common(3000) if b in gex_set}
top_a = {b for b, _ in ac.most_common(3000)}
both = sorted(top_g & top_a)
rng = np.random.default_rng(20261208)
chosen = rng.choice(both, N_CELLS * N_SAMPLES, replace=False)
sample_of = {b: f"sample_{i // N_CELLS + 1}" for i, b in enumerate(chosen)}
log(f"{len(both)} cells in both libraries, {len(chosen)} kept ({N_SAMPLES} samples of {N_CELLS})")

# ── pass 2: write the reads of the chosen cells ──
batch = OUT / "batch"
batch.mkdir(parents=True, exist_ok=True)
names = [f"sample_{i + 1}" for i in range(N_SAMPLES)]


def open_out(sample, lib, read):
    return gzip.open(batch / f"{sample}_{lib}_S1_L001_{read}_001.fastq.gz", "wt", compresslevel=6)


def write(fh, name, rec, read_no):
    _, s, p, q = rec
    fh.write(f"@{name} {read_no}:N:0:1\n{s}+\n{q}")


for lib, files, bc in (("gex", GEX, lambda recs: recs[0][1][:16]),
                       ("atac", ATAC, lambda recs: atac2gex.get(orient(recs[1][1].strip()[-16:])))):
    reads = list(files)
    outs = {s: {r: open_out(s, lib, r) for r in reads} for s in names}
    n = Counter()
    for i, recs in enumerate(zip(*(records(files[r]) for r in reads))):
        s = sample_of.get(bc(recs))
        if s:
            n[s] += 1
            for k, (r, rec) in enumerate(zip(reads, recs)):
                write(outs[s][r], f"{lib}_{n[s]}", rec, k + 1)
    for s in names:
        for fh in outs[s].values():
            fh.close()
    log(f"{lib}: " + ", ".join(f"{s} {n[s]:,} reads" for s in names))

single = OUT / "single"
single.mkdir(exist_ok=True)
for f in sorted(batch.glob("sample_1_*")):
    if not (single / f.name).exists():
        os.link(f, single / f.name)            # same files, stored once in the archive
log("done")
