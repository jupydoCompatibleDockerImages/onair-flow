# Thin layer on top of repbioinfo/cellranger_atac (used as-is, ships cellranger-arc 2.0.2).
FROM repbioinfo/cellranger_atac:latest
COPY arc_count.sh /opt/arc/arc_count.sh
RUN chmod +x /opt/arc/arc_count.sh
ENTRYPOINT []
CMD ["bash"]
