FROM python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

RUN apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends ffmpeg tini tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt \
 && pip uninstall -y pip
COPY docker/entrypoint.sh /usr/local/bin/ripaudit
COPY app/ /app/
RUN python -m compileall -q /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    RIPAUDIT_HOST=0.0.0.0 \
    RIPAUDIT_PORT=8787 \
    TZ=America/Chicago

EXPOSE 8787

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('RIPAUDIT_PORT','8787')+'/health', timeout=4)"]

STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/local/bin/ripaudit"]

ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="RipAudit" \
      org.opencontainers.image.description="Compares Plex movie runtimes with TMDB and lists possible incomplete rips." \
      org.opencontainers.image.source="https://github.com/justuspost/RipAudit" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      net.unraid.docker.icon="https://raw.githubusercontent.com/justuspost/RipAudit/main/docs/assets/ripaudit-icon.png" \
      net.unraid.docker.webui="http://[IP]:[PORT:8787]/"
