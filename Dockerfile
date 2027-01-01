FROM python:3.15.3-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS base

ARG DENO_VERSION=2.9.10
ARG TARGETARCH=amd64

# Install ffmpeg and the pinned official Deno release binary.
RUN set -eux; \
    case "${TARGETARCH}" in \
        amd64) deno_target="x86_64-unknown-linux-gnu"; deno_sha256="8ce63c0f2940d01c56d01c24669876398f2308ace98791f0648e882e09cb2b63" ;; \
        arm64) deno_target="aarch64-unknown-linux-gnu"; deno_sha256="1bd35139f9c0834e9b79d251584109cbe645954262f6378de313dae527d98e2c" ;; \
        *) echo "Unsupported architecture: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ca-certificates=20250419+deb13u1 \
        curl=8.14.1-2+deb13u7 \
        ffmpeg=7:7.1.6-0+deb13u1 \
        unzip=6.0-29+deb13u1; \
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
# pybcj may need a source build until wheels are published for this Python version.
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends gcc=4:14.2.0-1 libc6-dev=2.41-12+deb13u6; \
    python -m pip install --no-cache-dir -r requirements.txt; \
    apt-get purge -y --auto-remove gcc libc6-dev; \
    rm -rf /var/lib/apt/lists/*

FROM base AS verify

COPY main.py playlist_manifest.schema.json test_main.py ./
CMD ["python", "test_main.py"]

FROM base AS runtime

COPY main.py playlist_manifest.schema.json ./

# Output directory as mount point
VOLUME ["/output"]

# Default: output to /output (mounted as volume)
ENTRYPOINT ["python3", "/data/main.py", "--output", "/output"]
