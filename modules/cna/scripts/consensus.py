#!/usr/bin/env python3
"""
Robustness (bootstrap) evaluation of each CNA tool and consensus across tools.

Layout expected in <run_dir>:
  <tool>/full/calls.tsv.gz, <tool>/full/signal.tsv.gz
  <tool>/boot_XX/calls.tsv.gz ...
Usage: consensus.py <run_dir> <out_dir> <bins.csv> <tools comma-separated> <min_cell_frac>
                    [count.rds] [normal_barcodes|none]
"""
import base64
import io
import os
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
COUNT_RDS = sys.argv[6] if len(sys.argv) > 6 else ""
NORMAL = sys.argv[7] if len(sys.argv) > 7 else "none"
# minimum depth validated in the toolEval coverage analysis (AtaCNV on DV90, 25-67% subsampling):
# ~33% of DV90 depth = ~12,000 median fragments per cell
MIN_FRAGS_ATACNV = 12000
# tools less stable than this under bootstrap do not vote in the consensus (the most stable tool always votes)
MIN_KAPPA = float(os.environ.get("ONAIR_MIN_KAPPA", "0.5"))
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


def arm_calls(calls: pd.DataFrame) -> pd.Series:
    """Arm-level call, same rule as the consensus: mean fraction of cells with gain (loss) over
    the arm's bins >= MIN_FRAC."""
    arms = calls.columns.map(arm_of)
    g = (calls == 1).mean().groupby(arms).mean()
    l = (calls == -1).mean().groupby(arms).mean()
    return pd.Series(np.where(g >= MIN_FRAC, 1, np.where(l >= MIN_FRAC, -1, 0)), index=g.index)


full, rob_rows, bin_stab, rep_arms = {}, [], {}, {}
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
        rep_arms.setdefault(t, []).append(arm_calls(c.loc[:, [k for k in c.columns if k in arm_of]]))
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
    weights[weights < MIN_KAPPA] = 0
    if weights.sum() == 0:
        weights[summ.index[0]] = 1.0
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
arm = arm[arm["n_bins"] >= 5]   # drop centromeric pseudo-arms made of 1-4 bins
# bootstrap support of the consensus arm calls: share of the replicates of all tools (weighted by
# stability) whose arm call equals the consensus call
code = {"gain": 1, "loss": -1, "neutral": 0}
arm["consensus_call"] = np.where(arm["gain_frac"] >= MIN_FRAC, "gain",
                                 np.where(arm["loss_frac"] >= MIN_FRAC, "loss", "neutral"))
support = []
for a_name, row in arm.iterrows():
    num = den = 0.0
    for t, reps in rep_arms.items():
        calls = [r.get(a_name) for r in reps if a_name in r.index]
        if calls:
            num += weights.get(t, 0) * np.mean([c == code[row["consensus_call"]] for c in calls])
            den += weights.get(t, 0)
    support.append(num / den if den else np.nan)
arm["bootstrap_support"] = support
arm.round(3).to_csv(out / "consensus_arms.tsv", sep="\t")

# ── data checks: depth and reference ──
checks = []
median_frags = None
if COUNT_RDS and Path(COUNT_RDS).exists():
    import pyreadr
    cm = list(pyreadr.read_r(COUNT_RDS).values())[0]
    median_frags = float(np.median(cm.values.sum(1)))
    ok = median_frags >= MIN_FRAGS_ATACNV
    checks.append(("Depth", f"{median_frags:,.0f} median fragments per cell",
                   "ok" if ok else "low",
                   "within the range validated for AtaCNV" if ok else
                   f"below the ~{MIN_FRAGS_ATACNV:,} validated for AtaCNV: per-cell calls are noisy, "
                   "rely on the sample-level (bin and arm) results. No validated threshold yet for "
                   "epiAneufinder and CONGASp."))
n_reps = rob["replicate"].nunique() if not rob.empty else 0
checks.append(("Bootstrap", f"{n_reps} replicates", "ok" if n_reps >= 20 else "low",
               "enough for the bootstrap support" if n_reps >= 20 else
               "fewer than 20 replicates: stability and support are rough estimates"))
n_normal = 0
if NORMAL not in ("none", "", "dummy") and Path(NORMAL).exists():
    n_normal = len(set(Path(NORMAL).read_text().split()) & set(cells))
checks.append(("Reference", f"{n_normal} normal cells" if n_normal >= 30 else "automatic",
               "ok" if n_normal >= 30 else "info",
               "AtaCNV used the given normal cells" if n_normal >= 30 else
               "AtaCNV chose its own reference (no or fewer than 30 known normal cells)"))

# ── one figure: genome-wide profile (fraction of cells with gain minus loss) ──
chr_change = [i for i in range(1, len(cols)) if chr_of[cols[i]] != chr_of[cols[i - 1]]]
mid = [(a + b) / 2 for a, b in zip([0] + chr_change, chr_change + [len(cols)])]
mats = {**{t: d.reindex(index=cells, columns=cols) for t, d in full.items()}, "consensus": cons_df}
fig, ax = plt.subplots(figsize=(12, 3))
x = np.arange(len(cols))
for name, m in mats.items():
    ax.plot(x, (m == 1).mean().values - (m == -1).mean().values, lw=2 if name == "consensus" else 0.8,
            color="black" if name == "consensus" else None, alpha=1 if name == "consensus" else 0.6, label=name)
for xc in chr_change:
    ax.axvline(xc, color="grey", lw=0.3)
ax.axhline(0, color="grey", lw=0.5)
ax.set_xticks(mid)
ax.set_xticklabels([chr_of[cols[int(m)]].replace("chr", "") for m in mid], fontsize=7)
ax.set_xlim(0, len(cols))
ax.set_ylabel("cells with gain − loss")
ax.legend(ncol=len(mats), fontsize=8, frameon=False, loc="upper right")
fig.savefig(out / "profile.png", dpi=130, bbox_inches="tight")
prof_b64 = fig_b64(fig)

# ── HTML report: one page ──
def table(df):
    return df.to_html(classes="t", index=False, border=0, float_format=lambda v: f"{v:.2f}")

if not rob.empty:
    tools_tab = pd.DataFrame({
        "tool": summ.index,
        "stability (kappa)": [f"{m:.2f} ± {sd:.2f}" for m, sd in zip(summ["cell_bin_kappa_mean"], summ["cell_bin_kappa_std"].fillna(0))],
        "sample-level agreement": [f"{v:.0%}" for v in summ["pseudobulk_call_agreement_mean"]],
        "weight": [f"{weights.get(t, 0):.2f}" for t in summ.index],
        "note": ["most stable" if i == 0 else ("unreliable on this sample" if k < 0.2 else "")
                 for i, k in enumerate(summ["cell_bin_kappa_mean"])],
    })
else:
    tools_tab = pd.DataFrame({"tool": list(full), "note": "no bootstrap: equal weights"})
altered = arm[arm["consensus_call"] != "neutral"].reset_index()[["arm", "consensus_call", "bootstrap_support", "gain_frac", "loss_frac", *full]]
altered["bootstrap_support"] = [f"{v:.0%}" if pd.notna(v) else "–" for v in altered["bootstrap_support"]]
altered = altered.rename(columns={"consensus_call": "call", "bootstrap_support": "bootstrap support",
                                  "gain_frac": "cells with gain", "loss_frac": "cells with loss"})
badge = {"ok": "#1f8a4c", "low": "#c23b3b", "info": "#6b7484"}
checks_html = "".join(f'<tr><td><b>{n}</b></td><td>{v}</td><td style="color:{badge[st]}">{"✓" if st == "ok" else "!" if st == "low" else "·"} {msg}</td></tr>'
                      for n, v, st, msg in checks)
nrep = rob["replicate"].nunique() if not rob.empty else 0
html = f"""<!doctype html><html><head><meta charset="utf-8"><title>CNA report</title>
<style>body{{font-family:system-ui,sans-serif;max-width:960px;margin:24px auto;padding:0 16px;color:#222}}
h1{{font-size:22px}} h2{{font-size:16px;margin-top:28px}} .t{{border-collapse:collapse;font-size:13px;width:100%}}
.t td,.t th{{padding:5px 8px;border-bottom:1px solid #e3e3e3;text-align:left}} img{{width:100%}} .m{{color:#666;font-size:13px}}</style></head><body>
<h1>Copy-number alterations</h1>
<p class="m">{len(cells)} cells · tools: {", ".join(full)} · {nrep} bootstrap replicates (fragments subsampled) · 1 Mb bins, autosomes</p>
<h2>Data checks</h2><table class="t">{checks_html}</table>
<h2>Tools</h2>{table(tools_tab)}
<p class="m">Stability: agreement (Cohen's kappa) between each bootstrap replicate and the full data. It measures reproducibility, not accuracy.
The consensus is a vote of the tools weighted by stability; tools with stability below {MIN_KAPPA} do not vote.</p>
<h2>Altered chromosome arms (consensus)</h2>
<p class="m">Bootstrap support: share of the subsampled replicates (all tools, weighted by stability) that give the same call.</p>
{table(altered) if not altered.empty else "<p>No arm altered in at least " + f"{MIN_FRAC:.0%}" + " of the cells.</p>"}
<h2>Genome-wide profile</h2><img src="data:image/png;base64,{prof_b64}">
<p class="m">Tables: consensus_bins.tsv, consensus_arms.tsv, consensus_cell_calls.tsv.gz, robustness_summary.tsv. Each tool: tools/&lt;tool&gt;/full/.</p>
</body></html>"""
(out / "report.html").write_text(html)
print(f"[consensus] done: {out}", flush=True)
