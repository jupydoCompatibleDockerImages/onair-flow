#!/usr/bin/env Rscript
# scATOMIC cell classification (malignant vs normal + cell type) from a 10x RNA matrix.
# Usage: run_scatomic.R <in_dir> <out_dir> <matrix_name> <min_genes> <cores>
#   matrix_name: a 10x matrix folder (matrix.mtx[.gz] + features/genes + barcodes) inside in_dir,
#                or an .h5 file. Multiome matrices are reduced to "Gene Expression" features.
# Writes: annotations.tsv, normal_barcodes.txt, tumor_barcodes.txt, summary.tsv
Sys.setenv(RETICULATE_PYTHON = Sys.which("python"))
suppressPackageStartupMessages({
  library(scATOMIC); library(Matrix); library(Seurat); library(cutoff.scATOMIC)
  library(plyr); library(dplyr); library(data.table); library(randomForest); library(caret)
  library(parallel); library(reticulate); library(Rmagic); library(agrmt); library(copykat)
})
a <- commandArgs(TRUE)
in_dir <- a[1]; out <- a[2]; mname <- a[3]; min_genes <- as.integer(a[4]); cores <- as.integer(a[5])
dir.create(out, recursive = TRUE, showWarnings = FALSE)
path <- file.path(in_dir, mname)
if (!file.exists(path)) stop("matrix not found: ", path)

m <- if (dir.exists(path)) Read10X(path, gene.column = 2) else Read10X_h5(path)
if (is.list(m)) m <- m[["Gene Expression"]]
m <- m[!duplicated(rownames(m)), ]
ng <- Matrix::colSums(m > 0)
m <- m[, ng >= min_genes, drop = FALSE]
message(sprintf("[scatomic] %d genes x %d cells (>= %d genes per cell)", nrow(m), ncol(m), min_genes))
if (ncol(m) < 10) stop("too few cells after filtering")

pred <- run_scATOMIC(m, mc.cores = cores)
res <- create_summary_matrix(prediction_list = pred, use_CNVs = FALSE, modify_results = TRUE,
                             mc.cores = cores, raw_counts = m, min_prop = 0.5)
res <- as.data.frame(res)
res$barcode <- rownames(res)
fwrite(res[, c("barcode", setdiff(names(res), "barcode"))], file.path(out, "annotations.tsv"), sep = "\t")

is_tumor <- grepl("Cancer", res$pan_cancer_cluster, ignore.case = TRUE) |
            grepl("Cancer|Tumor|Malignant", res$scATOMIC_pred, ignore.case = TRUE)
writeLines(res$barcode[!is_tumor], file.path(out, "normal_barcodes.txt"))
writeLines(res$barcode[is_tumor], file.path(out, "tumor_barcodes.txt"))
fwrite(as.data.frame(table(prediction = res$scATOMIC_pred)), file.path(out, "summary.tsv"), sep = "\t")
message(sprintf("[scatomic] done: %d tumor, %d normal cells", sum(is_tumor), sum(!is_tumor)))
