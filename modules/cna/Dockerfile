# Thin layer on top of the toolEval image (jupyter-r-bioinfo:final, used as-is):
# only adds the pipeline scripts and the hg38 blacklist.
FROM jupyter-r-bioinfo:final
COPY scripts/ /opt/cna/
COPY hg38-blacklist.v2.bed /opt/cna/
RUN chmod +x /opt/cna/*.sh /opt/cna/*.py /opt/cna/*.R
WORKDIR /data
ENTRYPOINT []
CMD ["bash"]
