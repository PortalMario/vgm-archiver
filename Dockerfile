FROM python:3.12-slim

# Install ffmpeg + deno
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg curl unzip && \
    curl -fsSL https://deno.land/install.sh | sh && \
    apt-get purge -y curl unzip && \
    apt-get autoremove -y && \
    rm -rf /var/lib/apt/lists/*

ENV DENO_DIR="/root/.deno"
ENV PATH="/root/.deno/bin:${PATH}"

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy script
COPY download.py .

# Output directory as mount point
VOLUME ["/output"]

# Default: output to /output (mounted as volume)
ENTRYPOINT ["python3", "/app/download.py", "--output", "/output"]
