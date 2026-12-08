# Copy-number inference from the RNA of single-cell multiome data (infercnvpy), to check the ATAC calls
# of cna_consensus against an independent readout of the same cells.
FROM python:3.11-slim
RUN pip install --no-cache-dir infercnvpy==0.6.1 scanpy==1.11.5
COPY scripts/ /opt/rna_cnv/
COPY hg38_arms.tsv /opt/rna_cnv/
RUN chmod +x /opt/rna_cnv/*.py
ENV NUMBA_CACHE_DIR=/tmp/numba MPLCONFIGDIR=/tmp/mpl HOME=/tmp
WORKDIR /data
CMD ["bash"]
