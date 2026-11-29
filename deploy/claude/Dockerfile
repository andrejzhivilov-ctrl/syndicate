# Eva as a full Claude Code (29.11.2026): terminal, files, web, her repository copy in /data/work and the
# Obsidian vault in /obsidian. No other production data, Docker or Vault inside. Pinned CLI, no auto-update.
# uid 1001 is the owner of the Obsidian vault on the server, so her notes keep one owner.
FROM node:22-slim
ARG CLAUDE_VERSION=2.1.332
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv python3-pip ca-certificates git curl jq ripgrep ffmpeg less procps \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g --no-fund --no-audit "@anthropic-ai/claude-code@${CLAUDE_VERSION}" \
    && npm cache clean --force \
    && claude --version \
    && useradd --uid 1001 --home-dir /data --shell /bin/bash runner \
    && mkdir -p /data && chown 1001:1001 /data
ENV HOME=/data DISABLE_AUTOUPDATER=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PATH=/data/.local/bin:$PATH PIP_USER=1 PIP_BREAK_SYSTEM_PACKAGES=1
COPY runner.py /srv/runner.py
USER 1001:1001
EXPOSE 8700
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python3 -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8700/',timeout=4)"
CMD ["python3", "/srv/runner.py"]
