# syntax=docker/dockerfile:1
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.10.12 /uv /usr/local/bin/uv

# OpenCV (used by Docling/RapidOCR) needs these shared libraries on slim images.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /data && chown app:app /data

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_CACHE_DIR=/root/.cache/uv \
    PATH="/opt/venv/bin:$PATH" \
    HOME=/home/app \
    MODEL_CACHE_DIR=/home/app/.cache/fastembed \
    DATA_DIR=/data

WORKDIR /app

# Dependencies first, for layer caching. CPU-only torch comes from the index in pyproject.toml.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-default-groups --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY src ./src
COPY docker/entrypoint.sh /entrypoint.sh
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-default-groups \
    && chmod +x /entrypoint.sh

# Bake every model into the image (Docling layout/table/OCR, tokenizer, embeddings, reranker),
# then run offline: a missing model fails loudly instead of downloading at request time.
# Runs as root because some libraries cache models inside site-packages; the app user's cache is
# handed over afterwards and the code stays read-only for it.
RUN JWT_SECRET=build-time-placeholder-not-used-at-runtime-000000 python -m rag.cli.warmup \
    && chown -R app:app /home/app
ENV HF_HUB_OFFLINE=1
USER app

EXPOSE 8000
VOLUME ["/data"]
ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "rag.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
