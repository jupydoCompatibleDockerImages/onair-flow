#!/usr/bin/env python3
"""
Accuracy of the CNA calls against a known truth (DV90 cell line, CCLE ABSOLUTE copy numbers).

For every 1 Mb bin: truth = gain (CN > 2), loss (CN < 2) or neutral, as in toolEval.
Reports, for each tool and for the consensus, sensitivity/specificity of gains and losses, and
how accuracy changes with the bootstrap stability of the call (is a stable call more often right?).

Usage: dv90_vs_ccle.py <cna_outdir> <DV90_CCLE_ABSOLUTE_segments.tsv> <out_dir> [baseline]
  cna_outdir: output of the cna_consensus module (consensus_bins.tsv)
  baseline:   "2" (default, as in toolEval: gain CN > 2) or "ploidy" (gain CN > rounded ploidy of the line,
              ploidy = length-weighted mean copy number of the autosomes)
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

cna, seg_file, out = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
out.mkdir(parents=True, exist_ok=True)
K = 1_000_000

seg = pd.read_csv(seg_file, sep="\t")
auto = seg[~seg["Chromosome"].astype(str).isin(["X", "Y"])]
ploidy = float((auto["Modal_Total_CN"] * (auto["End"] - auto["Start"])).sum() / (auto["End"] - auto["Start"]).sum())
base = round(ploidy) if (sys.argv[4] if len(sys.argv) > 4 else "2") == "ploidy" else 2
print(f"line ploidy {ploidy:.2f}, baseline copy number {base}")
truth = {}
for _, r in seg.iterrows():
    for b in range(int(r["Start"]) // K, int(r["End"]) // K + 1):
        cn = r["Modal_Total_CN"]
        truth[f"chr{r['Chromosome']}_{b * K}"] = "gain" if cn > base else ("loss" if cn < base else "neutral")

bins = pd.read_csv(cna / "consensus_bins.tsv", sep="\t")
bins["truth"] = bins["bin"].map(truth)
bins = bins.dropna(subset=["truth"])
tools = [c[:-5] for c in bins.columns if c.endswith("_call") and c != "consensus_call"] + ["consensus"]


def metrics(pred: pd.Series, true: pd.Series) -> dict:
    row = {"bins": len(true), "accuracy": float((pred == true).mean())}
    for k in ("gain", "loss"):
        tp = ((pred == k) & (true == k)).sum(); fn = ((pred != k) & (true == k)).sum()
        fp = ((pred == k) & (true != k)).sum(); tn = ((pred != k) & (true != k)).sum()
        row[f"{k}_sensitivity"] = tp / (tp + fn) if tp + fn else np.nan
        row[f"{k}_specificity"] = tn / (tn + fp) if tn + fp else np.nan
    return row


rows = [{"caller": t, **metrics(bins[f"{t}_call"], bins["truth"])} for t in tools]
acc = pd.DataFrame(rows).round(3)
acc.to_csv(out / "accuracy_vs_ccle.tsv", sep="\t", index=False)

# stability vs accuracy: per tool, bins split by their bootstrap stability
strat = []
for t in tools[:-1]:
    col = f"{t}_bootstrap_stability"
    if col not in bins:
        continue
    for lo, hi in ((0, 0.5), (0.5, 0.8), (0.8, 1.01)):
        m = (bins[col] >= lo) & (bins[col] < hi)
        if m.sum():
            strat.append({"caller": t, "stability": f"{lo:.1f}-{min(hi, 1):.1f}", "bins": int(m.sum()),
                          "accuracy": round(float((bins.loc[m, f"{t}_call"] == bins.loc[m, "truth"]).mean()), 3)})
pd.DataFrame(strat).to_csv(out / "accuracy_by_stability.tsv", sep="\t", index=False)

print("== accuracy against CCLE (1 Mb bins)")
print(acc.to_string(index=False))
print("\n== accuracy by bootstrap stability")
print(pd.DataFrame(strat).to_string(index=False) if strat else "no bootstrap results")

# ── the two questions of the validation ──
# 1) is the most stable tool (bootstrap) also the most accurate?  2) is the consensus better than the tools?
acc["balanced_accuracy"] = acc[["gain_sensitivity", "gain_specificity", "loss_sensitivity", "loss_specificity"]].mean(axis=1).round(3)
summary = acc[["caller", "balanced_accuracy", "accuracy"]].copy()
rob_file = cna / "robustness_summary.tsv"
if rob_file.exists():
    rob = pd.read_csv(rob_file, sep="\t", index_col=0)
    summary["stability_kappa"] = summary["caller"].map(rob["cell_bin_kappa_mean"]).round(3)
summary.to_csv(out / "validation_summary.tsv", sep="\t", index=False)
tools_only = summary[summary["caller"] != "consensus"]
print("\n== validation summary")
print(summary.to_string(index=False))
if "stability_kappa" in summary and tools_only["stability_kappa"].notna().all():
    most_stable = tools_only.loc[tools_only["stability_kappa"].idxmax(), "caller"]
    most_accurate = tools_only.loc[tools_only["balanced_accuracy"].idxmax(), "caller"]
    print(f"most stable tool: {most_stable} | most accurate tool: {most_accurate} | same: {most_stable == most_accurate}")
cons = summary.loc[summary["caller"] == "consensus", "balanced_accuracy"].item()
print(f"consensus balanced accuracy {cons:.3f} vs best tool {tools_only['balanced_accuracy'].max():.3f}, "
      f"mean of tools {tools_only['balanced_accuracy'].mean():.3f}, worst tool {tools_only['balanced_accuracy'].min():.3f}")

# ── same metric as toolEval (4_Comparison.ipynb): mean signal per 1 Mb bin with each tool's thresholds ──
TOOLEVAL = {"atacnv": (1.05, 0.95), "epianeufinder": (1.01, 0.99), "congas": (2.1, 1.9)}   # epiAneufinder signal: 0 loss, 1 normal, 2 gain
te_rows = []
for t, (hi, lo) in TOOLEVAL.items():
    f = cna / "tools" / t / "full" / "signal.tsv.gz"
    if not f.exists():
        continue
    sig = pd.read_csv(f, sep="\t", index_col=0, dtype={0: str})
    sig.columns = [f"{c.split('_')[0]}_{int(float(c.split('_')[1]))}" for c in sig.columns]
    m = sig.mean()
    call = pd.Series(np.where(m > hi, "gain", np.where(m < lo, "loss", "neutral")), index=m.index)
    common = [b for b in call.index if b in truth]
    te_rows.append({"caller": t, **metrics(call[common], pd.Series({b: truth[b] for b in common}))})
if te_rows:
    te = pd.DataFrame(te_rows).round(3)
    te.to_csv(out / "accuracy_tooleval_metric.tsv", sep="\t", index=False)
    print("\n== toolEval metric (mean signal per bin, toolEval thresholds)")
    print(te.drop(columns=["accuracy"]).to_string(index=False))
