FROM node:22.19-bookworm-slim AS pi-runtime

WORKDIR /opt/pi-runtime
COPY package.json package-lock.json ./
# Pi 0.82.1 ships a nested shrinkwrap pinning brace-expansion 5.0.7.
# Replace that vulnerable transitive package without changing Pi itself.
RUN npm ci --ignore-scripts \
    && npm install \
        --prefix node_modules/@earendil-works/pi-coding-agent \
        --ignore-scripts \
        --no-save \
        brace-expansion@5.0.8 \
    && test "$(node -p \
        "require('./node_modules/@earendil-works/pi-coding-agent/node_modules/brace-expansion/package.json').version")" \
        = "5.0.8"

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    NLTK_DATA=/app/nltk_data \
    PI_CODING_AGENT_DIR=/app/data/pi/agent \
    MCP_UI_VIEWER=none

WORKDIR /app

COPY --from=pi-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=pi-runtime /opt/pi-runtime/node_modules ./node_modules

COPY pyproject.toml requirements.lock ./
RUN apt-get update \
    && apt-get install --yes --no-install-recommends bubblewrap ripgrep \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --upgrade pip \
    && pip install -r requirements.lock
COPY app ./app
RUN pip install --no-deps .

COPY skills ./skills

RUN mkdir -p /app/data /app/nltk_data/tokenizers/punkt_tab \
    && useradd --create-home --uid 10001 agent \
    && chown -R agent:agent /app
USER agent

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=3)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8765", "--proxy-headers", "--forwarded-allow-ips=*"]
