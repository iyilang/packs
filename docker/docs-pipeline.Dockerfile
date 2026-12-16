FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 AS build
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN set -eu; fix_missing=; packages='ca-certificates curl gcc git libc6-dev make python3'; \
    for attempt in 1 2 3 4 5; do \
      if apt-get -o Acquire::Retries=5 update && \
         DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 install -y --no-install-recommends ${fix_missing} $packages && \
         (for package in $packages; do [ "$(dpkg-query -W -f='${db:Status-Status}' "$package")" = installed ] || exit 1; done); then break; fi; \
      if [ "$attempt" -eq 5 ]; then exit 1; fi; \
      fix_missing=--fix-missing; sleep 5; \
    done; \
    rm -rf /var/lib/apt/lists/*
RUN mkdir -p /opt/iyi && \
    curl -fsSL --retry 3 -o /tmp/iyi.tar.gz https://github.com/iyilang/iyi/releases/download/v0.22.0/iyi-0.22.0-linux-x86_64.tar.gz && \
    echo 'a6e5710e276b2b63b93591e1a6c6012d6df2a091898fc34ff3fdb99bb13d2038  /tmp/iyi.tar.gz' | sha256sum -c - && \
    tar xzf /tmp/iyi.tar.gz -C /opt/iyi && rm /tmp/iyi.tar.gz
ENV IYI=/opt/iyi/bin/iyi IYI_CACHE_DIR=/opt/iyi/cache PATH=/opt/iyi/bin:/usr/bin:/bin
WORKDIR /app
COPY Makefile iyi.mod iyi.sum docs.iyi ./
COPY src ./src
COPY scripts ./scripts
COPY public/docs-assets ./public/docs-assets
COPY public/chrome ./public/chrome
COPY sandbox ./sandbox
COPY spec/fixtures/docs-builder ./spec/fixtures/docs-builder
RUN sha256sum -c sandbox/SHA256SUMS && \
    mkdir -p /opt/docs/bin && \
    gcc -static -O2 -o /opt/docs/bin/no-egress sandbox/no-egress.c && \
    gcc -static -O2 -o /opt/docs/bin/extra-deny sandbox/extra-deny.c && \
    make build-docs IYI="$IYI"
RUN --network=none set -eu; \
    std_dir=; IFS=: read -ra search_paths <<< "$("$IYI" env IYI_PATH)"; \
    for path in "${search_paths[@]}"; do if [[ -d "$path/std" ]]; then std_dir="$path/std"; break; fi; done; \
    test -n "$std_dir"; \
    python3 scripts/docs_std.py --iyi "$IYI" --std-dir "$std_dir" --compiler-version 0.22.0 \
      --lines-command /app/bin/docs_lines --output /opt/docs/std; \
    printf 'module docs_target\n' > /tmp/docs_target.iyi; \
    "$IYI" build /tmp/docs_target.iyi --single-module --emit llvm-ir -o /tmp/docs_target --no-color; \
    sed -n 's/^target triple = "\(.*\)"$/\1/p' /tmp/docs_target.ll > /opt/docs/compiler-target; \
    test -s /opt/docs/compiler-target; rm /tmp/docs_target*
RUN printf '%s\n' a6e5710e276b2b63b93591e1a6c6012d6df2a091898fc34ff3fdb99bb13d2038 > /opt/docs/compiler-sha256 && \
    { printf '%s' a6e5710e276b2b63b93591e1a6c6012d6df2a091898fc34ff3fdb99bb13d2038; \
      cat scripts/docs_build.py scripts/docs_confine.py scripts/docs_egress.py scripts/docs_lines.iyi \
          sandbox/no-egress.c sandbox/extra-deny.c; } | sha256sum | cut -d' ' -f1 > /opt/docs/pipeline-id && \
    cp bin/docs_lines bin/docs_publish bin/docs_read_current /opt/docs/bin/ && \
    cp scripts/docs-pipeline /opt/docs/docs-pipeline && chmod 755 /opt/docs/docs-pipeline && \
    cp -R scripts /opt/docs/scripts && mkdir -p /opt/docs/fixtures && \
    cp -R spec/fixtures/docs-builder /opt/docs/fixtures/

FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391
RUN set -eu; fix_missing=; packages='ca-certificates curl gcc git libc6-dev postgresql-client python3 socat util-linux'; \
    for attempt in 1 2 3 4 5; do \
      if apt-get -o Acquire::Retries=5 update && \
         DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 install -y --no-install-recommends ${fix_missing} $packages && \
         (for package in $packages; do [ "$(dpkg-query -W -f='${db:Status-Status}' "$package")" = installed ] || exit 1; done); then break; fi; \
      if [ "$attempt" -eq 5 ]; then exit 1; fi; \
      fix_missing=--fix-missing; sleep 5; \
    done; \
    rm -rf /var/lib/apt/lists/* && \
    groupadd -g 10001 docsworker && useradd -u 10001 -g 10001 -M docsworker && \
    groupadd -g 20001 docscompile && useradd -u 20001 -g 20001 -M docscompile && \
    groupadd -g 20002 docsfetch && useradd -u 20002 -g 20002 -M docsfetch && \
    mkdir -p /scratch && chmod 711 /scratch && chmod 755 /tmp /var/tmp && \
    find / -xdev -type f -perm /6000 -exec chmod a-s {} + && \
    find / -xdev -type d -perm /022 -exec chmod go-w {} +
COPY --from=build /opt/iyi /opt/iyi
COPY --from=build /opt/docs /opt/docs
RUN chown -R root:root /opt/iyi /opt/docs && chmod -R go-w /opt/iyi /opt/docs
ENV PATH=/opt/iyi/bin:/opt/docs/bin:/usr/bin:/bin
ENTRYPOINT ["/opt/docs/docs-pipeline"]
