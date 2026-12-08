OnAir Flow example: two cancer cell lines profiled by single-cell multiome (snATAC + snRNA), 100 cells each.
Anonymised: samples renamed sample_A and sample_B, cell barcodes replaced by random barcodes (the same in ATAC and RNA).
ATAC fragments downsampled to about 8,000 per cell (made with make_cell_line_examples.py).

sample_X/atac_fragments.tsv.gz (+ .tbi)          ATAC fragments (cellranger-arc format)
sample_X/barcodes.tsv                            cell barcodes
sample_X/filtered_feature_bc_matrix/             RNA counts (Gene Expression, with gene coordinates)

Workflows: "OnAir · cell line example" (sample_A) and "OnAir · cell line batch example"
(Batch tab: folder onair_cell_lines, regex (?P<sample>sample_[A-Z])).
