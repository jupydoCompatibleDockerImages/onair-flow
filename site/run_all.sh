#!/usr/bin/env bash
# Process every LBCL multiome sample (ATAC drives the list: each ATAC library has its RNA mate).
# Runs PARALLEL samples at a time with run_sample.sh; finished samples (results/<id>/DONE) are skipped,
# interrupted ones resume from their last completed step.
# Usage: run_all.sh [manifest.txt]   (default: build the list from the data server)
set -euo pipefail

HERE=$(dirname "$(realpath "$0")")
[[ -f "$HERE/site.env" ]] && source "$HERE/site.env"
BASE=${BASE:?set BASE in site/site.env}
REMOTE=${DATA_REMOTE:?set DATA_REMOTE in site/site.env}
D=${DATA_ROOT:?set DATA_ROOT in site/site.env}
PARALLEL=${PARALLEL:-2}
# per-sample resources: 2 x (12 cores, 45 GB) fits the free share of the compute server
export CORES=${CORES:-12} MEM_GB=${MEM_GB:-45}
MANIFEST=${1:-$BASE/manifest.txt}

if [[ ! -s "$MANIFEST" ]]; then
  echo "[run_all] building $MANIFEST from the data server"
  ssh "$REMOTE" "ls $D/EGAD50000001491_scATACseq/ $D/EGAD50000001491_scRNAseq/" |
    awk '/_snATAC_S1_L001_R1_001/ {sub(/^LBCL_scAtlas_/, ""); sub(/_snATAC.*/, ""); atac[$0]=1}
         /_snRNA_S1_L001_R1_001/  {sub(/^LBCL_scAtlas_/, ""); sub(/_snRNA.*/, "");  rna[$0]=1}
         END {for (s in atac) if (s in rna) print s; else print s > "/dev/stderr"}' 2> "$BASE/atac_without_rna.txt" |
    sort > "$MANIFEST"
  [[ -s "$BASE/atac_without_rna.txt" ]] && echo "[run_all] WARNING: ATAC without RNA: $(tr '\n' ' ' < "$BASE/atac_without_rna.txt")"
fi
echo "[run_all] $(wc -l < "$MANIFEST") samples, $PARALLEL in parallel"

mkdir -p "$BASE/logs"
todo=$(while read -r s; do if [[ -n "$s" && ! -f "$BASE/results/$s/DONE" ]]; then echo "$s"; fi; done < "$MANIFEST")  # if, not &&: a finished last sample must not stop the script (set -e)
echo "[run_all] to do: $(echo "$todo" | grep -c . || true)"
echo "$todo" | grep . | xargs -P "$PARALLEL" -I{} bash -c \
  '"$0/run_sample.sh" {} >> "$1/logs/{}.log" 2>&1 && echo "[run_all] $(date "+%F %T") done {}" || echo "[run_all] $(date "+%F %T") FAILED {} (see logs/{}.log)"' \
  "$HERE" "$BASE"
echo "[run_all] finished: $(ls "$BASE"/results/*/DONE 2>/dev/null | wc -l) samples complete"
