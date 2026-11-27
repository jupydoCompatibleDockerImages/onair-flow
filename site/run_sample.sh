#!/usr/bin/env bash
# One sample end-to-end on the compute server: fetch -> decrypt -> count -> collect -> cleanup.
# Each step writes a .done marker so a rerun resumes where it stopped.
# Usage: run_sample.sh <sample_id>   (e.g. 1015-02_1_1)
set -euo pipefail

S=$1
HERE=$(dirname "$(realpath "$0")")
[[ -f "$HERE/site.env" ]] && source "$HERE/site.env"
BASE=${BASE:?set BASE in site/site.env}
REF=${REF:?set REF in site/site.env}
W=$BASE/work/$S; R=$BASE/results/$S; M=$W/markers
mkdir -p "$W" "$R" "$M"

step() { # step <name> <cmd...>
  local name=$1; shift
  if [[ -f "$M/$name.done" ]]; then echo "[$S] skip $name"; return; fi
  echo "[$S] $(date '+%F %T') start $name"
  local t0=$SECONDS
  "$@"
  echo "$((SECONDS - t0))" > "$M/$name.done"
  echo "[$S] $(date '+%F %T') end $name ($((SECONDS - t0)) s)"
}

collect() {
  local outs=$W/arc/$S/outs
  cp "$outs"/atac_fragments.tsv.gz{,.tbi} "$outs"/filtered_feature_bc_matrix.h5 \
     "$outs"/per_barcode_metrics.csv "$outs"/summary.csv "$outs"/web_summary.html "$R/"
  cp -r "$outs"/filtered_feature_bc_matrix "$R/"
  for f in "$M"/*.done; do echo "$(basename "$f" .done),$(cat "$f")"; done > "$R/timings.csv"
}

cleanup() { rm -rf "$W/c4gh" "$W/fastq" "$W/arc"; }

step fetch   "$HERE/fetch.sh" "$S" "$W/c4gh"
step decrypt "$HERE/modules/decrypt.sh" "$W/c4gh" "$W/fastq" "$BASE/secrets/cra_ega" "$BASE/secrets/c4gh_pass"
rm -rf "$W/c4gh"   # encrypted copies no longer needed
step count   "$HERE/modules/count.sh" "$S" "$W/fastq" "LBCL_scAtlas_${S}_snATAC" "LBCL_scAtlas_${S}_snRNA" "$REF" "$W/arc"
step collect collect
step cleanup cleanup
touch "$R/DONE"
echo "[$S] finished -> $R"
