#!/usr/bin/env bash
# cellranger-arc count on one multiome sample (runs inside the onair/arc-count image).
# Usage: arc_count.sh <fastq_dir> <reference_dir> <out_dir> <sample_id> <atac_prefix> <rna_prefix> <cores> <mem_gb>
set -euo pipefail
FASTQ=$1; REF=$2; OUT=$3; ID=$4; ATAC=$5; RNA=$6; CORES=$7; MEM=$8
ARC=${ARC_BIN:-/tmp/cellranger-arc-2.0.2/cellranger-arc}

[[ -f "$REF/reference.json" ]] || { echo "invalid reference: $REF" >&2; exit 1; }
ls "$FASTQ/${ATAC}"_S*_R3_001.fastq.gz >/dev/null || { echo "ATAC R3 FASTQ missing for prefix $ATAC" >&2; exit 1; }
ls "$FASTQ/${RNA}"_S*_R2_001.fastq.gz  >/dev/null || { echo "RNA R2 FASTQ missing for prefix $RNA" >&2; exit 1; }

RUN=/workDir/arc; mkdir -p "$RUN" "$OUT"
cat > "$RUN/libraries.csv" <<EOF
fastqs,sample,library_type
$FASTQ,$ATAC,Chromatin Accessibility
$FASTQ,$RNA,Gene Expression
EOF
cd "$RUN"
"$ARC" count --id="$ID" --reference="$REF" --libraries="$RUN/libraries.csv" \
  --localcores="$CORES" --localmem="$MEM" --disable-ui

O=$RUN/$ID/outs
cp "$O"/atac_fragments.tsv.gz "$O"/atac_fragments.tsv.gz.tbi "$O"/filtered_feature_bc_matrix.h5 \
   "$O"/per_barcode_metrics.csv "$O"/summary.csv "$O"/web_summary.html "$OUT/"
cp -r "$O"/filtered_feature_bc_matrix "$OUT/"
cp "$O"/filtered_feature_bc_matrix/barcodes.tsv.gz "$OUT/barcodes.tsv.gz"
rm -rf "$RUN/$ID"   # BAMs and intermediate files are not kept
echo "[arc_count] done -> $OUT"
