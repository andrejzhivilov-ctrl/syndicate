# Eva: Claude Code with the tools for code, documents, audio and video (29.11.2026).
# uid 1001 owns the Obsidian vault on the server, so her notes keep one owner. Pinned CLI, no auto-update.
FROM node:22-slim
ARG CLAUDE_VERSION=2.1.332
ARG GH_VERSION=2.62.0
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-pip python3-venv ca-certificates git curl jq ripgrep ffmpeg pandoc poppler-utils \
        openssh-client less procps tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL "https://github.com/cli/cli/releases/download/v${GH_VERSION}/gh_${GH_VERSION}_linux_amd64.tar.gz" \
       | tar -xz -C /tmp && mv "/tmp/gh_${GH_VERSION}_linux_amd64/bin/gh" /usr/local/bin/gh && rm -rf /tmp/gh_* \
    && pip3 install --no-cache-dir --break-system-packages yt-dlp faster-whisper google-api-python-client \
       google-auth gspread pypdf python-docx openpyxl python-pptx pandas \
    && npm install -g --no-fund --no-audit "@anthropic-ai/claude-code@${CLAUDE_VERSION}" \
    && npm cache clean --force \
    && claude --version && gh --version \
    && useradd --uid 1001 --home-dir /data --shell /bin/bash eva \
    && mkdir -p /data && chown 1001:1001 /data \
    && printf '#!/bin/sh\nexec python3 /srv/eva/bridge.py say "$@"\n' > /usr/local/bin/tg-say \
    && printf '#!/bin/sh\nexec python3 /srv/eva/bridge.py send "$@"\n' > /usr/local/bin/tg-send \
    && chmod 755 /usr/local/bin/tg-say /usr/local/bin/tg-send
ENV HOME=/data TZ=Europe/Kyiv DISABLE_AUTOUPDATER=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PATH=/data/.local/bin:$PATH PIP_USER=1 PIP_BREAK_SYSTEM_PACKAGES=1
COPY bridge.py rules.md soul.md /srv/eva/
COPY skills /srv/eva/skills
USER 1001:1001
HEALTHCHECK --interval=60s --timeout=5s --retries=3 CMD python3 -c "import os,sys,time;sys.exit(time.time()-os.path.getmtime('/data/eva/heartbeat')>180)"
CMD ["python3", "/srv/eva/bridge.py"]
