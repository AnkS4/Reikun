#!/usr/bin/env bash
# Refresh the Spanish edition's derived data from official exports.
#
# What this automates:
#   - weekly Tatoeba exports (sentences, links) into data/raw/es/
#   - rebuild of Spanish chunks with Tatoeba examples (scripts/es/build_chunks.py),
#     which in the same pass rebuilds the etymology-link families index and
#     the verb and idiom browse indexes (families/verbs/idioms.json)
#   - optional local Qdrant payload refresh + cloud snapshot upload
#
# NOT automated: the es-Wiktionary self-extract (scripts/es/filter_dumps.py →
# wiktextract --edition es, ~2 h). That stays a deliberate manual step; this
# script deliberately does not re-run it.
#
# Usage:
#   bash scripts/es/sync_data.sh                 # download + rebuild files only
#   bash scripts/es/sync_data.sh --upload        # also refresh local + cloud Qdrant
#
# --upload expects a local Qdrant at localhost:6333 with es_words already
# populated, and cloud credentials in .env (QDRANT_URL/QDRANT_API_KEY).
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)  # scripts/es/ → repo root
cd "$ROOT"
RAW="$ROOT/data/raw/es"  # matches raw_dir("es") in app/config.py
mkdir -p "$RAW"
usage() { echo "usage: bash scripts/es/sync_data.sh [--upload]" >&2; }
UPLOAD=false
for arg in "$@"; do
  case "$arg" in
    --upload) UPLOAD=true ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; usage; exit 2 ;;
  esac
done

TATOEBA="https://downloads.tatoeba.org/exports"
FILES=(
  "$TATOEBA/per_language/spa/spa_sentences_detailed.tsv.bz2"
  "$TATOEBA/per_language/eng/eng_sentences_detailed.tsv.bz2"
  "$TATOEBA/per_language/spa/spa-eng_links.tsv.bz2"
)

echo "Downloading Tatoeba exports…"
for url in "${FILES[@]}"; do
  name=$(basename "$url")
  tmp="$RAW/.$name.part"
  curl -fSL --retry 3 --retry-delay 5 -o "$tmp" "$url"
  mv "$tmp" "$RAW/$name"
  echo "  $name $(du -h "$RAW/$name" | cut -f1)"
done

echo "Rebuilding Spanish chunks, families and browse indexes…"
uv run python -m scripts.es.build_chunks

if $UPLOAD; then
  # .env is not sourced (it would run as shell code): both Python steps read
  # it through app.config's dotenv loader — push_snapshot takes the cloud
  # QDRANT_URL/QDRANT_API_KEY from there, and the local refresh overrides them.
  echo "Refreshing local es_words payloads (vectors reused where inputs match)…"
  QDRANT_URL=http://localhost:6333 QDRANT_API_KEY='' QDRANT_COLLECTION=es_words \
    uv run python -m scripts.common.ingest --lang es --update --reuse-vectors
  echo "Uploading snapshot to the cloud cluster…"
  # scripts/common/push_snapshot.py compares the target's point count with the source's and
  # exits non-zero on a mismatch, so no separate check is needed.
  uv run python -m scripts.common.push_snapshot --collection es_words --force
else
  echo "Files rebuilt. To refresh Qdrant, rerun with --upload."
fi
