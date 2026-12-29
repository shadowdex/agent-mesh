# One worker image per provider: each holds only the CLI it needs.
FROM python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS base
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv==0.14.0
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv export --frozen --no-emit-project -q -o /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt
COPY swarm swarm
COPY examples examples
COPY swarm.toml .
RUN useradd --create-home --uid 10001 agent && mkdir /data && chown agent /data
ENV PYTHONPATH=/app SWARM_HOME=/data DISABLE_AUTOUPDATER=1 \
    SWARM_REDIS_URL=redis://redis:6379/0
ENTRYPOINT ["python", "-m", "swarm"]

FROM base AS worker-mock
USER agent

FROM base AS node
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm \
    && rm -rf /var/lib/apt/lists/*

FROM node AS worker-claude
RUN npm install -g @anthropic-ai/claude-code@2.1.358
USER agent

FROM node AS worker-codex
RUN npm install -g @openai/codex@0.160.0
USER agent

FROM node AS worker-gemini
RUN npm install -g @google/gemini-cli@0.74.1
USER agent
