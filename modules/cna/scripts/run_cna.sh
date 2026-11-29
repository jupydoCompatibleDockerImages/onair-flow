#!/usr/bin/env bash
# CNA module entrypoint (runs inside the onair/cna image).
# Usage: run_cna.sh <in_dir> <out_dir> <fragments_name> <barcodes_name> <normal_barcodes|dummy>
#                   <tools> <n_boot> <boot_fraction> <cores> <gain_thr> <loss_thr> <min_cell_frac>
#   in_dir      directory with the fragment file (+ .tbi) and barcodes
#   tools       comma list of atacnv,epianeufinder,congas
set -euo pipefail

IN=$1; OUT=$2; FRAG=$IN/$3; BC=$IN/$4; NORMAL=$5
TOOLS=$6; NBOOT=$7; FRAC=$8; CORES=$9; GAIN=${10}; LOSS=${11}; MINFRAC=${12}
S=/opt/cna
# containers may run with a uid that has no passwd entry (torch/getpass need a user name)
export USER=${USER:-onair} LOGNAME=${LOGNAME:-onair} HOME=${HOME:-/tmp}
export TORCHINDUCTOR_CACHE_DIR=/tmp/torchinductor MPLCONFIGDIR=/tmp/mpl
log() { echo "[cna $(date '+%F %T')] $*"; }

[[ -s "$FRAG" ]] || { echo "fragment file not found: $FRAG" >&2; exit 1; }
[[ -s "$BC" ]]   || { echo "barcodes file not found: $BC" >&2; exit 1; }
if [[ "$NORMAL" == dummy || "$NORMAL" == none || -z "$NORMAL" ]]; then NORMAL=none
elif [[ ! -s "$NORMAL" && -s "$IN/$NORMAL" ]]; then NORMAL=$IN/$NORMAL; fi
[[ "$NORMAL" == none || -e "$NORMAL" ]] || { echo "normal barcodes not found: $NORMAL" >&2; exit 1; }
if [[ "$NORMAL" != none && ! -s "$NORMAL" ]]; then
  echo "[cna] the normal barcode list is empty (no normal cells found): AtaCNV will select its reference automatically"
  NORMAL=none
fi

W=$OUT/tools; mkdir -p "$W" "$OUT/logs"
log "inputs: fragments=$FRAG barcodes=$BC normal=$NORMAL tools=$TOOLS n_boot=$NBOOT fraction=$FRAC cores=$CORES"

# barcodes may be the 10x barcodes.tsv(.gz) or a plain list: keep the first column only
zcat -f "$BC" | cut -f1 | grep -v '^$' > "$OUT/barcodes.txt"

Rscript -e 'suppressMessages(library(AtaCNV)); data(bin_info_hg38, package="AtaCNV");
            write.csv(bin_info_hg38, commandArgs(TRUE)[1], row.names=FALSE, quote=FALSE)' "$OUT/bins_hg38_1Mb.csv"

if [[ ! -s "$OUT/count.rds" ]]; then
  log "building count matrix"
  python3 $S/build_matrix.py "$FRAG" "$OUT/barcodes.txt" "$OUT/bins_hg38_1Mb.csv" "$OUT/count.rds"
fi

# One job = "<tool> <replicate> <fraction> <seed>"; full runs first (epiAneufinder bootstrap needs its count summary)
run_job() {
  local tool=$1 rep=$2 frac=$3 seed=$4 cores=$5
  local d=$W/$tool/$rep
  [[ -s "$d/calls.tsv.gz" ]] && { log "skip $tool/$rep"; return 0; }
  # keep every job within its share of cores (torch/BLAS would otherwise use all of them)
  export OMP_NUM_THREADS=$cores MKL_NUM_THREADS=$cores OPENBLAS_NUM_THREADS=$cores
  mkdir -p "$d"
  case $tool in
    atacnv)  Rscript $S/run_atacnv.R "$OUT/count.rds" "$d" "$NORMAL" "$frac" "$seed" "$GAIN" "$LOSS" "$OUT/barcodes.txt" ;;
    congas)  python3 $S/run_congas.py "$OUT/count.rds" "$d" "$frac" "$seed" 2,3,4 500 "$OUT/barcodes.txt" ;;
    epianeufinder)
      Rscript $S/run_epianeufinder.R "$FRAG" "$OUT/barcodes.txt" "$d" $S/hg38-blacklist.v2.bed "$cores" 1000 \
        "$frac" "$seed" "$W/epianeufinder/full/epiAneufinder_results/count_summary.rds" ;;
    *) echo "unknown tool $tool" >&2; return 1 ;;
  esac > "$OUT/logs/${tool}_${rep}.log" 2>&1 || { log "FAILED $tool/$rep (see logs/${tool}_${rep}.log)"; return 1; }
  log "done $tool/$rep"
}
export -f run_job log; export W OUT NORMAL GAIN LOSS FRAG S

IFS=, read -ra TL <<< "$TOOLS"
NT=${#TL[@]}
PER=$(( CORES / NT > 0 ? CORES / NT : 1 ))
log "full-data runs"
for t in "${TL[@]}"; do run_job "$t" full 1 0 "$PER" & done
wait || true

if (( NBOOT > 0 )); then
  log "bootstrap: $NBOOT replicates x ${#TL[@]} tools, fraction $FRAC"
  JOBS=()
  for t in "${TL[@]}"; do
    [[ -s "$W/$t/full/calls.tsv.gz" ]] || { log "no full result for $t, skipping its bootstrap"; continue; }
    for i in $(seq 1 "$NBOOT"); do JOBS+=("$t boot_$(printf %02d "$i") $FRAC $i"); done
  done
  PAR=$(( CORES / 2 > 0 ? CORES / 2 : 1 ))
  printf '%s\n' "${JOBS[@]}" | xargs -P "$PAR" -I{} bash -c 'run_job {} 2' || true
fi

log "robustness + consensus"
python3 $S/consensus.py "$W" "$OUT" "$OUT/bins_hg38_1Mb.csv" "$TOOLS" "$MINFRAC" "$OUT/count.rds" "$NORMAL"
log "finished -> $OUT/report.html"
