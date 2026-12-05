FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl gcc git libc6-dev socat \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /opt/iyi \
    && curl -fsSL --retry 3 -o /tmp/iyi.tar.gz https://github.com/iyilang/iyi/releases/download/v0.22.0/iyi-0.22.0-linux-x86_64.tar.gz \
    && echo 'a6e5710e276b2b63b93591e1a6c6012d6df2a091898fc34ff3fdb99bb13d2038  /tmp/iyi.tar.gz' | sha256sum -c - \
    && tar xzf /tmp/iyi.tar.gz -C /opt/iyi \
    && rm /tmp/iyi.tar.gz

ENV PATH=/opt/iyi/bin:/usr/bin:/bin
USER 65534:65534
