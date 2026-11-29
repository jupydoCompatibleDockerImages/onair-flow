#!/usr/bin/env python3
"""
CONGASp (LatentCategorical) on the cells x bins count matrix, K selected by BIC.
Clone copy numbers are projected back onto cells. Settings follow toolEval/3_congas.py.

Usage: run_congas.py <count.rds> <out_dir> <fraction> <seed> <k_list e.g. 2,3,4> <steps> <barcodes.txt>
(count.rds has no row names: rows follow barcodes.txt)
Writes: calls.tsv.gz (cells x bins, -1/0/1 vs diploid), signal.tsv.gz (integer CN),
        clones.tsv (barcode, clone), model_selection.tsv
"""
import os
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pyreadr
import torch
from pyro.infer import Trace_ELBO
from pyro.optim import ClippedAdam

from congas.Interface import Interface
from congas.models.LatentCategorical import LatentCategorical

warnings.filterwarnings("ignore")
torch.set_num_threads(int(os.environ.get("OMP_NUM_THREADS", "1")))
count_rds, out = sys.argv[1], Path(sys.argv[2])
frac, seed = float(sys.argv[3]), int(sys.argv[4])
k_list = [int(k) for k in sys.argv[5].split(",")]
steps = int(sys.argv[6])
barcode_list = [l.strip() for l in open(sys.argv[7]) if l.strip()]
MIN_FRAGS, MIN_BIN_OCC, HIDDEN_DIM = 500, 0.05, 5
out.mkdir(parents=True, exist_ok=True)

df = list(pyreadr.read_r(count_rds).values())[0]
if len(barcode_list) != len(df):
    sys.exit("barcodes and count matrix differ in length")
df.index = barcode_list
X = df.values.astype(np.int64)
if frac < 1:
    X = np.random.default_rng(seed).binomial(X, frac)

cells = X.sum(1) >= MIN_FRAGS
occ = (X[cells] > 0).sum(0)
bins = occ >= int(cells.sum() * MIN_BIN_OCC)
X = X[cells][:, bins].T.astype(np.float32)  # bins x cells
barcodes = df.index.values[cells]
bin_names = df.columns.values[bins]
seg = pd.DataFrame([n.split("_") for n in bin_names], columns=["chr", "start", "end"])
seg[["start", "end"]] = seg[["start", "end"]].astype(int)
n_bins, n_cells = X.shape
print(f"[congas] {n_cells} cells x {n_bins} bins, fraction={frac}", flush=True)

tot = X.sum(0)
data = {
    "data_atac": torch.tensor(X),
    "norm_factor_atac": torch.tensor(tot / tot.mean(), dtype=torch.float32),
    "pld": torch.full((n_bins,), 2.0),
    "segments": seg,
}

fits, rows = {}, []
for K in k_list:
    torch.manual_seed(seed)
    params = {
        "K": K, "hidden_dim": HIDDEN_DIM,
        "probs": torch.tensor([0.05, 0.25, 0.4, 0.2, 0.1]),
        "likelihood_atac": "NB", "likelihood_rna": "NB", "lambda": 0.0,
        "theta_shape_atac": torch.full((n_bins,), 10.0),
        "theta_rate_atac": torch.full((n_bins,), 0.2),
        "binom_prior_limits": [10, 10_000], "equal_sizes_sd": False,
        "nb_size_init_atac": torch.full((K, n_bins), 50.0),
        "init_probs": 0.7, "mixture": torch.full((K,), 1.0 / K),
        "CUDA": False, "multiome": False, "normal_cells": False,
    }
    it = Interface(model=LatentCategorical, optimizer=ClippedAdam, loss=Trace_ELBO)
    it.initialize_model(data)
    it.set_model_params(params)
    it.run(steps=steps, param_optimizer={"lr": 0.05}, e=1e-3, patience=10, seed=seed)
    ics = it.calculate_ICs()
    fits[K] = it.learned_parameters()
    rows.append({"K": K, "BIC": float(ics["BIC"]), "ICL": float(ics["ICL"]), "NLL": float(ics["NLL"])})
    print(f"[congas] K={K} BIC={rows[-1]['BIC']:.1f}", flush=True)

ms = pd.DataFrame(rows)
ms.to_csv(out / "model_selection.tsv", sep="\t", index=False)
best = int(ms.loc[ms["BIC"].idxmin(), "K"])
p = fits[best]
cna = np.asarray(p["CNA"])                      # K x bins, integer CN states
assign = np.asarray(p["assignment_atac"]).astype(int)
cell_cn = cna[assign]                           # cells x bins
cols = [f"{c}_{s}" for c, s in zip(seg["chr"], seg["start"])]

pd.DataFrame({"barcode": barcodes, "clone": assign}).to_csv(out / "clones.tsv", sep="\t", index=False)
sig = pd.DataFrame(cell_cn, index=barcodes, columns=cols)
sig.to_csv(out / "signal.tsv.gz", sep="\t", index_label="barcode")
np.sign(sig - 2).astype(int).to_csv(out / "calls.tsv.gz", sep="\t", index_label="barcode")
print(f"[congas] done, best K={best}", flush=True)
