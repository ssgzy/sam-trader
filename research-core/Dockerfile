FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/tmp \
    TMPDIR=/tmp

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

RUN python -m pip install . \
    && groupadd --gid 65532 research \
    && useradd --uid 65532 --gid 65532 --no-create-home --home-dir /tmp research \
    && mkdir -p /data \
    && chown 65532:65532 /data

# Compose may override this with the Pi data-owner's numeric UID:GID. The
# package itself never relies on a passwd entry or a writable application tree.
USER 65532:65532

VOLUME ["/data"]
ENTRYPOINT ["sam-research-core"]
