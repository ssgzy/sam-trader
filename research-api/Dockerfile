FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache \
    SAM_RESEARCH_DATA_ROOT=/data \
    SAM_RESEARCH_POINTER=/data/CURRENT.json

RUN groupadd --gid 10002 research \
    && useradd --uid 10002 --gid 10002 --no-create-home --shell /usr/sbin/nologin research \
    && install -d -o 10002 -g 10002 -m 755 /app /data /tmp/.cache

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir --requirement requirements.txt
COPY --chown=10002:10002 app ./app

USER 10002:10002
EXPOSE 8002
HEALTHCHECK --interval=20s --timeout=3s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8002/healthz', timeout=2).read()"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002", "--workers", "1", "--no-access-log"]
