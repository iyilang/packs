FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391

RUN set -eu; fix_missing=; packages='ca-certificates curl gcc git libc6-dev socat'; \
    for attempt in 1 2 3 4 5; do \
      if apt-get -o Acquire::Retries=5 update && \
         DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 install -y --no-install-recommends ${fix_missing} $packages && \
         (for package in $packages; do [ "$(dpkg-query -W -f='${db:Status-Status}' "$package")" = installed ] || exit 1; done); then break; fi; \
      if [ "$attempt" -eq 5 ]; then exit 1; fi; \
      fix_missing=--fix-missing; sleep 5; \
    done; \
    rm -rf /var/lib/apt/lists/*

RUN mkdir -p /opt/iyi \
    && curl -fsSL --retry 3 -o /tmp/iyi.tar.gz https://github.com/iyilang/iyi/releases/download/v0.22.0/iyi-0.22.0-linux-x86_64.tar.gz \
    && echo 'a6e5710e276b2b63b93591e1a6c6012d6df2a091898fc34ff3fdb99bb13d2038  /tmp/iyi.tar.gz' | sha256sum -c - \
    && tar xzf /tmp/iyi.tar.gz -C /opt/iyi \
    && rm /tmp/iyi.tar.gz

ENV PATH=/opt/iyi/bin:/usr/bin:/bin
USER 65534:65534
