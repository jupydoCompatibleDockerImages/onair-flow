#!/usr/bin/env python3
"""
Robustness (bootstrap) evaluation of each CNA tool and consensus across tools.

Layout expected in <run_dir>:
  <tool>/full/calls.tsv.gz, <tool>/full/signal.tsv.gz
  <tool>/boot_XX/calls.tsv.gz ...
Usage: consensus.py <run_dir> <out_dir> <bins.csv> <tools comma-separated> <min_cell_frac>
"""
import base64
import io
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

run, out, bins_csv = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
tools = sys.argv[4].split(",")
MIN_FRAC = float(sys.argv[5])
out.mkdir(parents=True, exist_ok=True)

bins = pd.read_csv(bins_csv)
bins.columns = [c.lower() for c in bins.columns]
# autosomes only: sex chromosomes depend on the patient's sex and epiAneufinder does not call them
bins = bins[~bins["chr"].isin(["chrX", "chrY"])]
bins["key"] = bins["chr"] + "_" + bins["start"].astype(int).astype(str)
order = bins["key"].tolist()
arm_of = dict(zip(bins["key"], bins["chr"] + bins["arm"].astype(str)))
chr_of = dict(zip(bins["key"], bins["chr"]))


def load(path):
    """Read a calls/signal table and align its columns to the 1Mb grid (key = chr_start)."""
    df = pd.read_csv(path, sep="\t", index_col=0, dtype={0: str})
    df.index = df.index.astype(str)
    df.columns = ["_".join(c.split("_")[:2]) if c.count("_") >= 2 else c for c in df.columns]
    df.columns = [f"{c.split('_')[0]}_{int(float(c.split('_')[1]))}" for c in df.columns]
    df = df.loc[:, ~df.columns.duplicated()]
    return df.reindex(columns=[k for k in order if k in df.columns])


def pseudobulk(calls):
    """Per-bin call: gain/loss when at least MIN_FRAC of cells agree."""
    g, l = (calls == 1).mean(), (calls == -1).mean()
    return pd.Series(np.where(g >= MIN_FRAC, 1, np.where(l >= MIN_FRAC, -1, 0)), index=calls.columns)


def kappa(a, b):
    a, b = np.asarray(a).ravel(), np.asarray(b).ravel()
    ok = ~(np.isnan(a) | np.isnan(b))
    a, b = a[ok], b[ok]
    if a.size == 0:
        return np.nan
    po = (a == b).mean()
    pe = sum((a == v).mean() * (b == v).mean() for v in (-1, 0, 1))
    return (po - pe) / (1 - pe) if pe < 1 else 1.0


def fig_b64(fig):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110, bbox_inches="tight")
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode()


full, rob_rows, bin_stab = {}, [], {}
for t in tools:
    f = run / t / "full" / "calls.tsv.gz"
    if not f.exists():
        print(f"[consensus] WARNING: {t} has no full result, skipped", flush=True)
        continue
    full[t] = load(f)
    pb_full = pseudobulk(full[t])
    sig_full = load(run / t / "full" / "signal.tsv.gz").mean()
    agree = []
    for rep in sorted((run / t).glob("boot_*")):
        if not (rep / "calls.tsv.gz").exists():
            continue
        c = load(rep / "calls.tsv.gz")
        cells = full[t].index.intersection(c.index)
        cols = full[t].columns.intersection(c.columns)
        A, B = full[t].loc[cells, cols], c.loc[cells, cols]
        pb = pseudobulk(c).reindex(pb_full.index)
        sig = load(rep / "signal.tsv.gz").mean().reindex(sig_full.index)
        agree.append((pb == pb_full).astype(float))
        rob_rows.append({
            "tool": t, "replicate": rep.name, "cells_shared": len(cells),
            "cell_bin_agreement": float((A.values == B.values).mean()),
            "cell_bin_kappa": kappa(A.values, B.values),
            "pseudobulk_call_agreement": float((pb == pb_full).mean()),
            "pseudobulk_signal_corr": float(sig.corr(sig_full)),
        })
    if agree:
        bin_stab[t] = pd.concat(agree, axis=1).mean(axis=1)

if not full:
    sys.exit("[consensus] no tool produced results")

rob = pd.DataFrame(rob_rows)
if not rob.empty:
    rob.to_csv(out / "robustness_replicates.tsv", sep="\t", index=False)
    summ = rob.drop(columns=["replicate", "cells_shared"]).groupby("tool").agg(["mean", "std"])
    summ.columns = [f"{a}_{b}" for a, b in summ.columns]
    summ = summ.sort_values("cell_bin_kappa_mean", ascending=False)
    summ["rank"] = range(1, len(summ) + 1)
    summ.to_csv(out / "robustness_summary.tsv", sep="\t")
    weights = summ["cell_bin_kappa_mean"].clip(lower=0.05).reindex(list(full)).fillna(0.05)
else:
    summ = pd.DataFrame()
    weights = pd.Series(1.0, index=list(full))
weights = weights / weights.sum()

# ── per-cell consensus: weighted vote over tools that called that cell/bin ──
cells = sorted(set().union(*[set(d.index) for d in full.values()]))
cols = [k for k in order if any(k in d.columns for d in full.values())]
score = {v: np.zeros((len(cells), len(cols))) for v in (-1, 0, 1)}
wsum = np.zeros((len(cells), len(cols)))
for t, d in full.items():
    m = d.reindex(index=cells, columns=cols).values
    have = ~np.isnan(m)
    wsum += have * weights[t]
    for v in score:
        score[v] += (m == v) * weights[t]
with np.errstate(invalid="ignore", divide="ignore"):
    sup = {v: score[v] / wsum for v in score}
stack = np.stack([sup[-1], sup[0], sup[1]])
best = np.nanargmax(np.nan_to_num(stack, nan=-1), axis=0) - 1
best_sup = np.nanmax(np.nan_to_num(stack, nan=0), axis=0)
cons = np.where(best_sup > 0.5, best, 0)
cons_df = pd.DataFrame(cons, index=cells, columns=cols)
cons_df.to_csv(out / "consensus_cell_calls.tsv.gz", sep="\t", index_label="barcode")
pd.DataFrame(best_sup, index=cells, columns=cols).round(3).to_csv(
    out / "consensus_cell_support.tsv.gz", sep="\t", index_label="barcode")

# ── per-bin table: each tool, consensus, bootstrap stability ──
tab = pd.DataFrame({"bin": cols, "chr": [chr_of[c] for c in cols], "arm": [arm_of[c] for c in cols]})
lab = {1: "gain", -1: "loss", 0: "neutral"}
for t, d in full.items():
    tab[f"{t}_call"] = pseudobulk(d).reindex(cols).map(lab).values
    tab[f"{t}_gain_frac"] = (d == 1).mean().reindex(cols).round(3).values
    tab[f"{t}_loss_frac"] = (d == -1).mean().reindex(cols).round(3).values
    if t in bin_stab:
        tab[f"{t}_bootstrap_stability"] = bin_stab[t].reindex(cols).round(3).values
tab["consensus_gain_frac"] = (cons_df == 1).mean().values.round(3)
tab["consensus_loss_frac"] = (cons_df == -1).mean().values.round(3)
tab["consensus_call"] = pseudobulk(cons_df).map(lab).values
call_cols = [f"{t}_call" for t in full]
tab["tools_agreeing"] = [sum(r[c] == r["consensus_call"] for c in call_cols) for _, r in tab.iterrows()]
tab.to_csv(out / "consensus_bins.tsv", sep="\t", index=False)

arm = tab.groupby("arm", sort=False).agg(
    n_bins=("bin", "size"),
    gain_frac=("consensus_gain_frac", "mean"), loss_frac=("consensus_loss_frac", "mean"),
    **{f"{t}": (f"{t}_call", lambda s: s.value_counts().idxmax() if s.notna().any() else "NA") for t in full})
arm["consensus_call"] = np.where(arm["gain_frac"] >= MIN_FRAC, "gain",
                                 np.where(arm["loss_frac"] >= MIN_FRAC, "loss", "neutral"))
arm.round(3).to_csv(out / "consensus_arms.tsv", sep="\t")

# ── figures ──
chr_change = [i for i in range(1, len(cols)) if chr_of[cols[i]] != chr_of[cols[i - 1]]]
cmap = matplotlib.colors.ListedColormap(["#3b6fb6", "#f2f2f2", "#c8423b"])
mats = {**{t: d.reindex(index=cells, columns=cols) for t, d in full.items()}, "consensus": cons_df}
row_order = np.argsort(cons_df.values @ np.random.default_rng(0).normal(size=len(cols)))
fig, axes = plt.subplots(len(mats), 1, figsize=(15, 2.4 * len(mats)), sharex=True)
for ax, (name, m) in zip(np.atleast_1d(axes), mats.items()):
    ax.imshow(m.values[row_order], aspect="auto", cmap=cmap, vmin=-1, vmax=1, interpolation="nearest")
    for x in chr_change:
        ax.axvline(x - 0.5, color="black", lw=0.4)
    ax.set_ylabel(name, rotation=0, ha="right", va="center")
    ax.set_yticks([])
mid = [(a + b) / 2 for a, b in zip([0] + chr_change, chr_change + [len(cols)])]
np.atleast_1d(axes)[-1].set_xticks(mid)
np.atleast_1d(axes)[-1].set_xticklabels([chr_of[cols[int(m)]].replace("chr", "") for m in mid], fontsize=7)
fig.suptitle("Per-cell CNA calls (red = gain, blue = loss)")
fig.savefig(out / "heatmaps.png", dpi=130, bbox_inches="tight")
heat_b64 = fig_b64(fig)

fig, ax = plt.subplots(figsize=(15, 3.5))
x = np.arange(len(cols))
for name, m in mats.items():
    ax.plot(x, (m == 1).mean().values - (m == -1).mean().values, lw=1.6 if name == "consensus" else 0.9,
            label=name, color="black" if name == "consensus" else None)
for xc in chr_change:
    ax.axvline(xc, color="grey", lw=0.3)
ax.axhline(0, color="grey", lw=0.5)
ax.set_xticks(mid)
ax.set_xticklabels([chr_of[cols[int(m)]].replace("chr", "") for m in mid], fontsize=7)
ax.set_ylabel("gain frac − loss frac")
ax.legend(ncol=len(mats), fontsize=8)
fig.savefig(out / "profile.png", dpi=130, bbox_inches="tight")
prof_b64 = fig_b64(fig)

rob_b64 = ""
if not rob.empty:
    fig, axs = plt.subplots(1, 3, figsize=(13, 3.5))
    for ax, metric in zip(axs, ["cell_bin_kappa", "pseudobulk_call_agreement", "pseudobulk_signal_corr"]):
        data = [rob.loc[rob.tool == t, metric].dropna().values for t in full]
        ax.boxplot(data)
        ax.set_xticks(range(1, len(full) + 1), list(full))
        ax.set_title(metric, fontsize=9)
    fig.tight_layout()
    fig.savefig(out / "robustness.png", dpi=130, bbox_inches="tight")
    rob_b64 = fig_b64(fig)

# ── HTML report ──
def html_table(df):
    return df.to_html(classes="t", float_format=lambda v: f"{v:.3f}", border=0)

altered = arm[arm["consensus_call"] != "neutral"]
html = f"""<!doctype html><html><head><meta charset="utf-8"><title>CNA consensus report</title>
<style>body{{font-family:system-ui,sans-serif;max-width:1200px;margin:24px auto;padding:0 16px;color:#222}}
.t{{border-collapse:collapse;font-size:13px}}.t td,.t th{{padding:4px 8px;border-bottom:1px solid #ddd;text-align:right}}
img{{max-width:100%}}h2{{margin-top:32px}}</style></head><body>
<h1>CNA consensus report</h1>
<p>Tools: {', '.join(full)} &middot; cells: {len(cells)} &middot; bins: {len(cols)} &middot;
bootstrap replicates: {rob['replicate'].nunique() if not rob.empty else 0}</p>
<h2>Tool robustness (bootstrap on fragments)</h2>
{html_table(summ) if not summ.empty else '<p>No bootstrap replicates were run.</p>'}
<p>Consensus weights: {', '.join(f'{t} {w:.2f}' for t, w in weights.items())}</p>
{f'<img src="data:image/png;base64,{rob_b64}">' if rob_b64 else ''}
<h2>Altered chromosome arms (consensus)</h2>
{html_table(altered) if not altered.empty else '<p>No arm-level alterations at the chosen threshold.</p>'}
<h2>Genome-wide profile</h2><img src="data:image/png;base64,{prof_b64}">
<h2>Per-cell heatmaps</h2><img src="data:image/png;base64,{heat_b64}">
<p>Files: consensus_bins.tsv, consensus_arms.tsv, consensus_cell_calls.tsv.gz, consensus_cell_support.tsv.gz,
robustness_summary.tsv, robustness_replicates.tsv; per-tool results in tools/&lt;tool&gt;/.</p>
</body></html>"""
(out / "report.html").write_text(html)
print(f"[consensus] done: {out}", flush=True)
