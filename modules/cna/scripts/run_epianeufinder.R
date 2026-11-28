#!/usr/bin/env Rscript
# epiAneufinder on a fragment file. For bootstrap replicates the window count matrix of the
# full run (count_summary.rds) is binomially thinned and reused, which is equivalent to
# subsampling fragments but avoids re-reading the fragment file.
# Usage: run_epianeufinder.R <fragments.tsv.gz> <barcodes> <out_dir> <blacklist.bed> <cores> <min_frags>
#                            <fraction> <seed> <full_count_summary.rds|none>
# Writes: calls.tsv.gz, signal.tsv.gz (cells x 1Mb bins; epiAneufinder 0/1/2 -> -1/0/1)
suppressPackageStartupMessages({library(epiAneufinder); library(SummarizedExperiment); library(data.table)})
a <- commandArgs(TRUE)
frag <- a[1]; barcodes <- a[2]; out <- a[3]; blacklist <- a[4]
cores <- as.integer(a[5]); min_frags <- as.integer(a[6])
frac <- as.numeric(a[7]); seed <- as.integer(a[8]); base_cs <- a[9]
res_dir <- file.path(out, "epiAneufinder_results")
dir.create(res_dir, recursive = TRUE, showWarnings = FALSE)

# selected_cells expects a one-column table without header
sel <- file.path(out, "selected_cells.txt")
bc <- fread(barcodes, header = FALSE)$V1
writeLines(bc, sel)

if (frac < 1) {
  cs <- readRDS(base_cs)
  set.seed(seed)
  m <- assays(cs)$counts
  m[] <- rbinom(length(m), size = as.vector(m), prob = frac)
  assays(cs)$counts <- m
  saveRDS(cs, file.path(res_dir, "count_summary.rds"))
}

epiAneufinder(input = frag, outdir = out, blacklist = blacklist, windowSize = 1e6,
              genome = "BSgenome.Hsapiens.UCSC.hg38", exclude = c("chrX", "chrY", "chrM"),
              reuse.existing = TRUE, ncores = cores, minFrags = min_frags, minsizeCNV = 0,
              k = 4, selected_cells = sel, plotKaryo = FALSE, title_karyo = "epiAneufinder")

rt <- fread(file.path(res_dir, "results_table.tsv"))
cells <- grep("^cell-", names(rt), value = TRUE)
key <- paste(rt$seq, format((rt$start %/% 1e6) * 1e6, scientific = FALSE, trim = TRUE), sep = "_")
m <- t(as.matrix(rt[, ..cells]))
colnames(m) <- key
rownames(m) <- sub("^cell-", "", cells)
calls <- m - 1L  # 0 loss, 1 normal, 2 gain -> -1/0/1

w <- function(x, f) {
  con <- gzfile(file.path(out, f), "w")
  write.table(data.frame(barcode = rownames(x), x, check.names = FALSE), con,
              sep = "\t", quote = FALSE, row.names = FALSE)
  close(con)
}
w(m, "signal.tsv.gz"); w(calls, "calls.tsv.gz")
# keep only what is needed: the count summary of the full run (for bootstrap) and results
if (frac < 1) unlink(res_dir, recursive = TRUE) else
  unlink(file.path(res_dir, c("counts_gc_corrected.rds", "results_gc_corrected.rds")))
message("[epianeufinder] done")
