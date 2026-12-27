FROM python:3.14-slim-trixie

LABEL org.opencontainers.image.title="Reikun" \
      org.opencontainers.image.description="Reikun (例訓) — Semantic Japanese Dictionary" \
      org.opencontainers.image.source="https://github.com/AnkS4/Reikun" \
      org.opencontainers.image.authors="Aniket Satbhai" \
      org.opencontainers.image.licenses="Apache-2.0"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MODELS_DIR=/app/models/fastembed \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_CACHE_DIR=/home/app/.cache/uv \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# DEBIAN_FRONTEND is set for this command only: debconf has no terminal in a
# build and otherwise prints a screenful of "unable to initialize frontend".
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends rsync \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 1000 app \
    && mkdir /app && chown app:app /app
USER app
WORKDIR /app

# deps layer — cached until uv.lock changes
COPY --chown=app:app pyproject.toml uv.lock ./
RUN /usr/local/bin/python -m pip install --no-cache-dir --target=/tmp/uvpkg uv==0.14.0 \
    && /tmp/uvpkg/bin/uv sync --frozen --no-default-groups --no-install-project \
    && rm -rf /tmp/uvpkg /home/app/.cache/uv
ENV PATH="/app/.venv/bin:$PATH"

# model warm layer — ~90 MB of downloads; depends only on the modules
# embedder imports, so code edits don't invalidate it
COPY --chown=app:app app/__init__.py app/config.py app/
COPY --chown=app:app app/common/embedder.py app/common/llm.py app/common/
RUN python -c "from app.common.embedder import warm_models; warm_models()"

# project layer — editable install provides the `reikun` script
COPY --chown=app:app LICENSE NOTICE ./
COPY --chown=app:app app/ app/
COPY --chown=app:app scripts/ scripts/
RUN /usr/local/bin/python -m pip install --no-cache-dir --target=/tmp/uvpkg uv==0.14.0 \
    && /tmp/uvpkg/bin/uv sync --frozen --no-default-groups --group ingest \
    && rm -rf /tmp/uvpkg /home/app/.cache/uv

COPY --chown=app:app \
    data/processed/ja/kanji_table.json \
    data/processed/ja/headword_index.marisa \
    data/processed/ja/strokes.json \
    data/processed/ja/kana.json \
    data/processed/ja/
# Small offline-derived Spanish word families (etymology links); the vectors
# live in Qdrant, this is just the static family index served by /es/families.
COPY --chown=app:app data/processed/es/families.json data/processed/es/verbs.json data/processed/es/idioms.json data/processed/es/

# shared UI strings — app/lite/i18n.py resolves i18n/ two levels above itself
COPY --chown=app:app i18n/ i18n/
# self-hosted IBM Plex mirror (committed at web/static/fonts, served under
# /lite/fonts; identical in the image and in a repo checkout)
COPY --chown=app:app web/static/fonts/ web/static/fonts/
COPY --chown=app:app web/static/icons/emblem*.svg web/static/icons/

RUN python -m compileall -q app scripts

EXPOSE 8000

HEALTHCHECK --interval=60s --timeout=5s --start-period=10m --retries=3 \
    CMD python -c "import httpx,sys,os; r=httpx.get(f\"http://localhost:{os.getenv('PORT','8000')}/health\", timeout=3); sys.exit(0 if r.status_code==200 else 1)"

CMD ["reikun"]
