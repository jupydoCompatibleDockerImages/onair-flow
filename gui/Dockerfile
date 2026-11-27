# Build from the repository root: docker build -f gui/Dockerfile -t onair/flow-gui .
FROM python:3.12-slim

# docker CLI only: jobs run on the host daemon through the mounted socket (no docker-in-docker)
ARG DOCKER_VERSION=27.3.1
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates zip unzip \
 && curl -fsSL https://download.docker.com/linux/static/stable/x86_64/docker-${DOCKER_VERSION}.tgz \
    | tar -xz --strip-components=1 -C /usr/local/bin docker/docker \
    # Baryon (front-end generator): copied as a plain package, its pyproject.toml is not pip-installable
 && curl -fsSL -o /tmp/b.zip https://github.com/Fairflow-BioinformaticsFramework/Baryonlang/archive/refs/heads/main.zip \
 && unzip -q /tmp/b.zip -d /tmp && mv /tmp/*-main/baryonlang /opt/baryonlang && rm -rf /tmp/b.zip /tmp/*-main \
 && printf '#!/bin/sh\nPYTHONPATH=/opt exec python -m baryonlang.baryon "$@"\n' > /usr/local/bin/baryon && chmod +x /usr/local/bin/baryon \
 && apt-get purge -y curl unzip && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir fastapi==0.165.0 "uvicorn[standard]==0.32.1" python-multipart==0.0.34 \
    "fastapi-users[sqlalchemy]==15.0.5" aiosqlite==0.22.1

COPY gui/app/ /opt/onair/gui/
COPY catalog/ /opt/onair/catalog/
COPY workflows/ /opt/onair/workflows/

ENV ONAIR_CATALOG=/opt/onair/catalog ONAIR_WORKFLOWS=/opt/onair/workflows PYTHONUNBUFFERED=1
WORKDIR /opt/onair/gui
EXPOSE 3000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "3000"]
