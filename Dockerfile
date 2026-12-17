FROM python:3.13-slim-bookworm

ARG VERSION=0.2.0
LABEL org.opencontainers.image.title="RipAudit" \
      org.opencontainers.image.description="Compares Plex movie runtimes with TMDB and flags possible incomplete rips." \
      org.opencontainers.image.source="https://github.com/justuspost/RipAudit" \
      org.opencontainers.image.version="${VERSION}"

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg tini \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ /app/

ENV PYTHONUNBUFFERED=1 \
    RIPAUDIT_HOST=0.0.0.0 \
    RIPAUDIT_PORT=8787 \
    TZ=America/Chicago

EXPOSE 8787

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os,urllib.request,sys; url='http://127.0.0.1:'+os.environ.get('RIPAUDIT_PORT','8787')+'/health'; sys.exit(0 if urllib.request.urlopen(url, timeout=4).status==200 else 1)"]

STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "serve.py"]
