OnAir Flow mini FASTQ example (single-cell multiome: snATAC + gene expression).

Source: 10x Genomics public dataset "PBMC from a healthy donor - granulocytes removed through cell sorting (3k)",
Cell Ranger ARC 2.0.0, licensed CC BY 4.0 (https://www.10xgenomics.com/datasets). Reduced for OnAir Flow
(make_fastq_mini.py, then shrink_fastq.py): cells present in both libraries, 40 per sample (sample_1, sample_2),
one sequencing lane per library, 40% of the gene expression reads (about 9,000 RNA reads and 6,000 ATAC read pairs
per cell); read names replaced by neutral ones; index reads removed.

batch/   both samples in one folder (Batch tab, regex (?P<sample>sample_\d+)_gex_S1_L001_R2_001\.fastq\.gz)
single/  sample_1 alone (same files)

FASTQ prefixes: ATAC sample_N_atac, gene expression sample_N_gex. Needs cellranger-arc 2.0 and the 10x GRCh38
reference refdata-cellranger-arc-GRCh38-2020-A-2.0.0 (install.sh --with-arc downloads both).
Workflows: "OnAir · FASTQ example" and "OnAir · FASTQ batch example".
Tested: cellranger-arc on sample_1 calls 34 cells, median 5,000 ATAC fragments and about 1,260 genes per cell.
