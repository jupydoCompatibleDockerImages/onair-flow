# Build from the repository root: docker build -f gui/Dockerfile -t onair/flow-gui .
FROM python:3.12-slim

# docker CLI only: jobs run on the host daemon through the mounted socket (no docker-in-docker)
ARG DOCKER_VERSION=27.3.1
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates zip \
 && curl -fsSL https://download.docker.com/linux/static/stable/x86_64/docker-${DOCKER_VERSION}.tgz \
    | tar -xz --strip-components=1 -C /usr/local/bin docker/docker \
 && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir fastapi==0.165.0 "uvicorn[standard]==0.32.1" python-multipart==0.0.34 \
    "fastapi-users[sqlalchemy]==15.0.5" aiosqlite==0.22.1 slowapi==0.1.9 pyotp==2.12.2 segno==1.6.6 \
    https://github.com/Fairflow-BioinformaticsFramework/Baryonlang/archive/refs/heads/main.zip

COPY gui/app/ /opt/onair/gui/
COPY gui/start.sh /opt/onair/start.sh
COPY baryon_addon/ /opt/onair/baryon_addon/
COPY catalog/ /opt/onair/catalog/
COPY workflows/ /opt/onair/workflows/

ENV ONAIR_CATALOG=/opt/onair/catalog ONAIR_WORKFLOWS=/opt/onair/workflows PYTHONUNBUFFERED=1 PYTHONPATH=/opt/onair
WORKDIR /opt/onair/gui
EXPOSE 3000
CMD ["/opt/onair/start.sh"]
