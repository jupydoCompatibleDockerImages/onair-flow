#!/usr/bin/env Rscript
# AtaCNV on a cells x bins count matrix (optionally binomially thinned for bootstrap).
# Usage: run_atacnv.R <count.rds> <out_dir> <normal_barcodes|none> <fraction> <seed> <gain_thr> <loss_thr> <barcodes.txt>
# count.rds has no row names (written by pyreadr): rows follow barcodes.txt
# Writes: calls.tsv.gz (cells x bins, -1/0/1), signal.tsv.gz (copy ratio)
suppressPackageStartupMessages(library(AtaCNV))
a <- commandArgs(TRUE)
count_rds <- a[1]; out <- a[2]; normal_f <- a[3]
frac <- as.numeric(a[4]); seed <- as.integer(a[5])
gain_thr <- as.numeric(a[6]); loss_thr <- as.numeric(a[7]); barcodes_f <- a[8]
dir.create(file.path(out, "tmp"), recursive = TRUE, showWarnings = FALSE)

count <- as.matrix(readRDS(count_rds))
bc <- readLines(barcodes_f)
if (length(bc) != nrow(count)) stop("barcodes and count matrix differ in length")
rownames(count) <- bc
if (frac < 1) {  # binomial thinning == keeping each fragment with probability frac
  set.seed(seed)
  count[] <- rbinom(length(count), size = as.vector(count), prob = frac)
}
count <- count[rowSums(count) > 0, , drop = FALSE]

mode <- "none"; normal_cells <- "none"
if (normal_f != "none" && file.exists(normal_f)) {
  nb <- intersect(trimws(readLines(normal_f)), rownames(count))
  if (length(nb) >= 30) { mode <- "normal cells"; normal_cells <- nb }
  else message(sprintf("[atacnv] only %d normal cells found, falling back to mode='none'", length(nb)))
}
message(sprintf("[atacnv] %d cells, mode=%s, fraction=%.2f", nrow(count), mode, frac))

norm_re <- AtaCNV::normalize(count = count, genome = "hg38", mode = mode, normal_cells = normal_cells,
                             gc_correction = TRUE, output_dir = file.path(out, "tmp", ""),
                             output_name = "norm.rds")
seg_re <- AtaCNV::calculate_CNV(norm_count = norm_re$norm_count, baseline = norm_re$baseline,
                                output_dir = file.path(out, "tmp", ""), output_name = "cnv.rds")
cr <- as.matrix(seg_re$copy_ratio)
calls <- ifelse(cr > gain_thr, 1L, ifelse(cr < loss_thr, -1L, 0L))
dimnames(calls) <- dimnames(cr)

w <- function(m, f) {
  con <- gzfile(file.path(out, f), "w")
  write.table(data.frame(barcode = rownames(m), m, check.names = FALSE), con,
              sep = "\t", quote = FALSE, row.names = FALSE)
  close(con)
}
w(round(cr, 4), "signal.tsv.gz"); w(calls, "calls.tsv.gz")
if (frac >= 1) saveRDS(seg_re, file.path(out, "atacnv_segmentation.rds"))
unlink(file.path(out, "tmp"), recursive = TRUE)
message("[atacnv] done")
