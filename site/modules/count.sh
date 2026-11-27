#!/usr/bin/env bash
# Module: count — cellranger-arc on one 10x Multiome sample
# Produces ATAC fragments + RNA count matrix.
# Usage: count.sh <sample_id> <fastq_dir> <atac_sample_name> <rna_sample_name> <reference_dir> <out_dir>
#   atac/rna_sample_name = FASTQ prefix before _S1_L001_R*, e.g. LBCL_scAtlas_1015-02_1_1_snATAC
set -euo pipefail

SAMPLE=$1; FASTQ=$(realpath "$2"); ATAC=$3; RNA=$4
REF=$(realpath "$5"); OUT=$(realpath -m "$6")
IMAGE=${ARC_IMAGE:-repbioinfo/cellranger_atac:latest}
ARC_BIN=${ARC_BIN:-/tmp/cellranger-arc-2.0.2/cellranger-arc}
CORES=${CORES:-16}; MEM=${MEM_GB:-64}

[[ -f "$REF/reference.json" ]] || { echo "[count] invalid reference: $REF" >&2; exit 1; }
ls "$FASTQ/${ATAC}"_S*_R3_001.fastq.gz >/dev/null || { echo "[count] ATAC R3 missing" >&2; exit 1; }
ls "$FASTQ/${RNA}"_S*_R2_001.fastq.gz  >/dev/null || { echo "[count] RNA R2 missing" >&2; exit 1; }

mkdir -p "$OUT"
cat > "$OUT/libraries.csv" <<EOF
fastqs,sample,library_type
/fastq,$ATAC,Chromatin Accessibility
/fastq,$RNA,Gene Expression
EOF

# cellranger refuses to reuse a non-pipestance directory; resume works on an existing one
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$FASTQ":/fastq:ro -v "$REF":/ref:ro -v "$OUT":/out -w /out \
  "$IMAGE" "$ARC_BIN" count \
    --id="$SAMPLE" --reference=/ref --libraries=/out/libraries.csv \
    --localcores="$CORES" --localmem="$MEM" --disable-ui

[[ -s "$OUT/$SAMPLE/outs/atac_fragments.tsv.gz" ]] || { echo "[count] fragments missing" >&2; exit 1; }
echo "[count] done: $OUT/$SAMPLE/outs"
