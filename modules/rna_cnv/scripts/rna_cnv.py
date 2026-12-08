#!/usr/bin/env python3
"""
Copy-number alterations from the RNA of single-cell multiome data (infercnvpy), summarised per chromosome arm,
and optionally compared with the ATAC calls of cna_consensus for the same cells.

Each cell's arm score is the mean infercnvpy gene value over the genes of the arm, expressed as a z-score against
the reference (normal) cells. A cell carries a gain/loss on an arm when |z| > z_thr; the sample carries it when at
least min_cell_frac of the analysed (non-reference) cells do, as in cna_consensus.

At most MAX_CELLS analysed cells are used (random, fixed seed) to bound memory.

Usage: rna_cnv.py <inputdir> <outdir> <matrix> <normal_barcodes|none> <cells|none> <window_size> <threads>
                  <z_thr> <min_cell_frac> <cna_dir|none>
  matrix          10x matrix folder inside inputdir (cellranger-arc: filtered_feature_bc_matrix)
  normal_barcodes reference cells (e.g. normal_barcodes.txt of normal_from_annotation or scATOMIC); none = all cells
  cells           cells to analyse besides the reference (e.g. tumour cells); none = every other cell
  cna_dir         output folder of cna_consensus for the same sample; none = no comparison
Writes: rna_cnv_arms.tsv, rna_cnv_cell_arm_z.tsv.gz, rna_cnv_cell_arm_calls.tsv.gz, rna_cnv_heatmap.png,
        and with cna_dir: atac_vs_rna_arms.tsv, atac_vs_rna_summary.tsv
"""
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import scanpy as sc
import scipy.io
import scipy.sparse as sp
import infercnvpy as cnv

IN, OUT, MATRIX, NORMAL, CELLS = sys.argv[1:6]
WINDOW, THREADS = int(sys.argv[6]), int(sys.argv[7])
Z_THR, MIN_FRAC = float(sys.argv[8]), float(sys.argv[9])
CNA_DIR = sys.argv[10]
MIN_UMI, MIN_REF = 500, 30
MAX_CELLS = 5000   # analysed cells above this are subsampled (fixed seed): enough for arm-level calls, bounded memory
out = Path(OUT); out.mkdir(parents=True, exist_ok=True)
sc.settings.n_jobs = THREADS


def log(m):
    print(f"[rna_cnv] {m}", flush=True)


def read_list(path):
    if path in ("none", "dummy", "") or not os.path.exists(path):
        return None
    return {l.strip().split("\t")[0] for l in open(path) if l.strip()}


# ── RNA matrix with gene positions (cellranger-arc features carry chrom/start/end) ──
md = Path(IN) / MATRIX
feat = pd.read_csv(md / "features.tsv.gz", sep="\t", header=None)
if feat.shape[1] < 6:
    sys.exit("features.tsv.gz has no gene coordinates (columns chrom/start/end): a cellranger-arc matrix is needed")
feat.columns = ["gene_id", "gene", "type", "chromosome", "start", "end"][:feat.shape[1]] + list(feat.columns[6:])
X = sp.csr_matrix(scipy.io.mmread(md / "matrix.mtx.gz").T)
bc = pd.read_csv(md / "barcodes.tsv.gz", header=None)[0].astype(str).to_numpy()
keep = (feat["type"] == "Gene Expression").to_numpy()
ad = sc.AnnData(X[:, keep], obs=pd.DataFrame(index=bc), var=feat[keep].set_index("gene_id"))
ad.var_names_make_unique()
ad.var["chromosome"] = ad.var["chromosome"].astype(str)
ad = ad[:, ad.var["chromosome"].str.match(r"^chr([0-9]+|X)$")].copy()

normal, cells = read_list(NORMAL), read_list(CELLS)
ad.obs["group"] = "query"
if normal:
    ad.obs.loc[ad.obs_names.isin(normal), "group"] = "normal"
if cells:
    ad = ad[(ad.obs["group"] == "normal") | ad.obs_names.isin(cells)].copy()
ad = ad[np.asarray(ad.X.sum(1)).ravel() >= MIN_UMI].copy()
q_idx = np.where(ad.obs["group"].to_numpy() == "query")[0]
if len(q_idx) > MAX_CELLS:
    drop = np.random.default_rng(1).choice(q_idx, len(q_idx) - MAX_CELLS, replace=False)
    ad = ad[~np.isin(np.arange(ad.n_obs), drop)].copy()
    log(f"{len(q_idx)} analysed cells, {MAX_CELLS} kept at random (fixed seed)")
n_ref = int((ad.obs["group"] == "normal").sum())
use_ref = n_ref >= MIN_REF
log(f"{ad.n_obs} cells ({n_ref} reference, {ad.n_obs - n_ref} analysed), {ad.n_vars} genes")
if not use_ref:
    log(f"fewer than {MIN_REF} reference cells: the mean of all cells is used as reference")
sc.pp.filter_genes(ad, min_cells=max(3, int(0.01 * ad.n_obs)))
sc.pp.normalize_total(ad, target_sum=1e4)
sc.pp.log1p(ad)

cnv.tl.infercnv(ad, reference_key="group" if use_ref else None, reference_cat="normal" if use_ref else None,
                window_size=WINDOW, calculate_gene_values=True, n_jobs=THREADS)
cnv.pl.chromosome_heatmap(ad, groupby="group", show=False, save=False)
import matplotlib.pyplot as plt
plt.savefig(out / "rna_cnv_heatmap.png", dpi=120, bbox_inches="tight"); plt.close("all")

# ── per-cell arm scores, z against the reference cells ──
arms = pd.read_csv(Path(__file__).with_name("hg38_arms.tsv"), sep="\t")
arms = arms[arms["arm"].str.match(r"^chr([0-9]+|X)[pq]$")]
gv = ad.layers["gene_values_cnv"]
gv = gv.toarray() if sp.issparse(gv) else np.asarray(gv)
gstart = pd.to_numeric(ad.var["start"], errors="coerce").to_numpy()
gchr = ad.var["chromosome"].to_numpy()
score, n_genes = {}, {}
for _, a in arms.iterrows():
    m = (gchr == a["chr"]) & (gstart >= a["start"]) & (gstart < a["end"]) & ~np.isnan(gv).all(0)
    if m.sum() >= 10:
        score[a["arm"]] = np.nanmean(gv[:, m], axis=1); n_genes[a["arm"]] = int(m.sum())
S = pd.DataFrame(score, index=ad.obs_names)
ref = S[ad.obs["group"].to_numpy() == "normal"] if use_ref else S
mu, sd = ref.mean(), ref.std().replace(0, np.nan)
Z = (S - mu) / sd
calls = pd.DataFrame(np.where(Z > Z_THR, 1, np.where(Z < -Z_THR, -1, 0)), index=Z.index, columns=Z.columns)
query = ad.obs["group"].to_numpy() == "query"
gain, loss = (calls[query] == 1).mean(), (calls[query] == -1).mean()
arm_tab = pd.DataFrame({"arm": Z.columns, "n_genes": [n_genes[a] for a in Z.columns],
                        "gain_frac": gain.round(3).values, "loss_frac": loss.round(3).values})
arm_tab["rna_call"] = np.where(arm_tab["gain_frac"] >= MIN_FRAC, "gain",
                               np.where(arm_tab["loss_frac"] >= MIN_FRAC, "loss", "neutral"))
arm_tab.to_csv(out / "rna_cnv_arms.tsv", sep="\t", index=False)
Z.round(3).to_csv(out / "rna_cnv_cell_arm_z.tsv.gz", sep="\t", index_label="barcode")
calls.assign(group=ad.obs["group"]).to_csv(out / "rna_cnv_cell_arm_calls.tsv.gz", sep="\t", index_label="barcode")
altered = arm_tab[arm_tab["rna_call"] != "neutral"]
log(f"arms altered from RNA: {', '.join(altered['arm'] + ' ' + altered['rna_call']) or 'none'}")

# ── comparison with the ATAC consensus of the same sample ──
if CNA_DIR not in ("none", "dummy", "") and (Path(CNA_DIR) / "consensus_arms.tsv").exists():
    at = pd.read_csv(Path(CNA_DIR) / "consensus_arms.tsv", sep="\t")[["arm", "consensus_call", "gain_frac", "loss_frac"]]
    cmp = arm_tab.merge(at.rename(columns={"consensus_call": "atac_call", "gain_frac": "atac_gain_frac",
                                           "loss_frac": "atac_loss_frac"}), on="arm")
    cmp["agree"] = cmp["rna_call"] == cmp["atac_call"]
    cmp.to_csv(out / "atac_vs_rna_arms.tsv", sep="\t", index=False)
    po = cmp["agree"].mean()
    pe = sum((cmp["rna_call"] == k).mean() * (cmp["atac_call"] == k).mean() for k in ("gain", "loss", "neutral"))
    kappa = (po - pe) / (1 - pe) if pe < 1 else np.nan
    summ = {"arms": len(cmp), "agreement": round(po, 3), "cohen_kappa": round(kappa, 3),
            "altered_atac": int((cmp["atac_call"] != "neutral").sum()), "altered_rna": int((cmp["rna_call"] != "neutral").sum()),
            "altered_both_same_direction": int(((cmp["atac_call"] != "neutral") & cmp["agree"]).sum())}
    # per cell: correlation across arms between the ATAC consensus calls and the RNA z-scores
    cc = Path(CNA_DIR) / "consensus_cell_calls.tsv.gz"
    if cc.exists():
        A = pd.read_csv(cc, sep="\t", index_col=0)
        arm_of = {}
        for c in A.columns:
            ch, s = c.split("_")[0], int(float(c.split("_")[1]))
            hit = arms[(arms["chr"] == ch) & (arms["start"] <= s) & (arms["end"] > s)]
            if len(hit):
                arm_of[c] = hit["arm"].iloc[0]
        Aa = A[list(arm_of)].T.groupby(pd.Series(arm_of)).mean().T
        common_c = Aa.index.intersection(Z.index[query]); common_a = Aa.columns.intersection(Z.columns)
        r = [np.corrcoef(Aa.loc[c, common_a], Z.loc[c, common_a])[0, 1] for c in common_c]
        summ.update({"cells_compared": len(common_c), "median_cell_correlation": round(float(np.nanmedian(r)), 3)})
    pd.DataFrame([summ]).to_csv(out / "atac_vs_rna_summary.tsv", sep="\t", index=False)
    log("ATAC vs RNA: " + ", ".join(f"{k} {v}" for k, v in summ.items()))
log("done")
