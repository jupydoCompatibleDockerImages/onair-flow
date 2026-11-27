# Thin layer on top of repbioinfo/scatomicr (used as-is): only adds the wrapper script.
FROM repbioinfo/scatomicr:latest
COPY scripts/run_scatomic.R /opt/scatomic/run_scatomic.R
WORKDIR /data
ENTRYPOINT []
CMD ["bash"]
