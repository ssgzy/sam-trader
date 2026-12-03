FROM python:3.13.5-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN groupadd --gid 10001 samapi \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin samapi \
    && install -d -m 755 /host/proc /host/sys/thermal /host/storage /host/etc /runtime \
    && touch /host/proc/stat /host/proc/meminfo /host/proc/uptime /host/proc/loadavg /host/etc/hostname

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir --requirement requirements.txt
COPY --chown=10001:10001 app ./app

USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=20s --timeout=3s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).read()"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
