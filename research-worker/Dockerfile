FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    TMPDIR=/tmp

RUN groupadd --gid 65532 research \
    && useradd --uid 65532 --gid 65532 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin research

WORKDIR /app
COPY --chown=65532:65532 src/sam_research_worker ./sam_research_worker

USER 65532:65532
ENTRYPOINT ["python", "-m", "sam_research_worker"]

