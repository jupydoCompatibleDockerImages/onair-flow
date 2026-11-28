# Thin layer on top of repbioinfo/scatomicr (used as-is): only adds the wrapper script.
FROM repbioinfo/scatomicr:latest
# Python packages of the base image (MAGIC, used by scATOMIC) live in /root/.local: make them
# readable and found when the container runs as a non-root user
RUN chmod 755 /root && chmod -R a+rX /root/.local
ENV PYTHONUSERBASE=/root/.local
COPY scripts/run_scatomic.R /opt/scatomic/run_scatomic.R
WORKDIR /data
ENTRYPOINT []
CMD ["bash"]
