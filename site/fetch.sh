#!/usr/bin/env bash
# Site-specific: copy one sample's encrypted FASTQs from the data server.
# Not part of the generalized pipeline (there the data is already local).
# Usage: fetch.sh <sample_id> <dest_dir>
set -euo pipefail

S=$1; DEST=$2
HERE=$(dirname "$(realpath "$0")")
[[ -f "$HERE/site.env" ]] && source "$HERE/site.env"
REMOTE=${DATA_REMOTE:?set DATA_REMOTE in site/site.env}
D=${DATA_ROOT:?set DATA_ROOT in site/site.env}
mkdir -p "$DEST"

rsync -a --partial \
  "$REMOTE:$D/EGAD50000001491_scATACseq/LBCL_scAtlas_${S}_snATAC_S1_L001_R[123]_001.fastq.gz.c4gh" \
  "$REMOTE:$D/EGAD50000001491_scRNAseq/LBCL_scAtlas_${S}_snRNA_S1_L001_R[12]_001.fastq.gz.c4gh" \
  "$DEST/"

# Verify sizes against the source
ssh "$REMOTE" "stat -c '%s %n' $D/EGAD50000001491_scATACseq/LBCL_scAtlas_${S}_snATAC_*.c4gh $D/EGAD50000001491_scRNAseq/LBCL_scAtlas_${S}_snRNA_*.c4gh" |
while read -r size path; do
  local_size=$(stat -c %s "$DEST/$(basename "$path")" 2>/dev/null || echo 0)
  [[ "$size" == "$local_size" ]] || { echo "[fetch] size mismatch $(basename "$path"): $local_size vs $size" >&2; exit 1; }
done
[[ $(ls "$DEST"/*.c4gh | wc -l) -eq 5 ]] || { echo "[fetch] expected 5 files" >&2; exit 1; }
echo "[fetch] done: $S"
