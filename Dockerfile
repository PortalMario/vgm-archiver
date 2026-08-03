FROM python:3.14-slim AS base

ARG DENO_VERSION=2.9.4
ARG TARGETARCH=amd64

# Install ffmpeg and the pinned official Deno release binary.
RUN set -eux; \
    case "${TARGETARCH}" in \
        amd64) deno_target="x86_64-unknown-linux-gnu"; deno_sha256="c24f955d9fbfe0ea5ae2b501c8e71ae76e31e4c9782390a54a284b3364fda725" ;; \
        arm64) deno_target="aarch64-unknown-linux-gnu"; deno_sha256="111da5c05c240cfdc4340f234a0e3539d39dbcb6755221f19dcd60bacc8be5aa" ;; \
        *) echo "Unsupported architecture: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl ffmpeg unzip; \
    curl -fsSLo /tmp/deno.zip "https://github.com/denoland/deno/releases/download/v${DENO_VERSION}/deno-${deno_target}.zip"; \
    printf '%s  %s\n' "${deno_sha256}" /tmp/deno.zip | sha256sum -c -; \
    unzip -q /tmp/deno.zip -d /usr/local/bin; \
    chmod +x /usr/local/bin/deno; \
    deno --version; \
    rm -f /tmp/deno.zip; \
    apt-get purge -y curl unzip; \
    apt-get autoremove -y; \
    rm -rf /var/lib/apt/lists/*

WORKDIR /data

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt

FROM base AS verify

COPY main.py playlist_manifest.schema.json test_main.py ./
CMD ["python", "test_main.py"]

FROM base AS runtime

COPY main.py playlist_manifest.schema.json ./

# Output directory as mount point
VOLUME ["/output"]

# Default: output to /output (mounted as volume)
ENTRYPOINT ["python3", "/data/main.py", "--output", "/output"]
