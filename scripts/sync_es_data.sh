#!/usr/bin/env bash
# Refresh the Spanish edition's derived data from official exports.
#
# What this automates:
#   - weekly Tatoeba exports (sentences, links) into data/raw/es/
#   - rebuild of the etymology-link families index (scripts/build_es_families.py)
#   - rebuild of Spanish chunks, reattaching Tatoeba examples (build_chunks_es.py)
#   - rebuild of the verb and idiom browse indexes (build_es_explore.py)
#   - optional local Qdrant payload refresh + cloud snapshot upload
#
# NOT automated: the es-Wiktionary self-extract (scripts/filter_namespaces.py →
# wiktextract --edition es, ~2 h). That stays a deliberate manual step; this
# script deliberately does not re-run it.
#
# Usage:
#   bash scripts/sync_es_data.sh                 # download + rebuild files only
#   bash scripts/sync_es_data.sh --upload        # also refresh local + cloud Qdrant
#
# --upload expects a local Qdrant at localhost:6333 with es_words already
# populated, and cloud credentials in .env (QDRANT_URL/QDRANT_API_KEY).
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
RAW="$ROOT/data/raw/es"
mkdir -p "$RAW"
UPLOAD=false
[[ "${1:-}" == "--upload" ]] && UPLOAD=true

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

echo "Rebuilding Spanish chunks and browse indexes…"
uv run python scripts/build_es_families.py
uv run python scripts/build_chunks_es.py
uv run python scripts/build_es_explore.py

if $UPLOAD; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/.env"
  set +a
  echo "Refreshing local es_words payloads (vectors reused where inputs match)…"
  QDRANT_URL=http://localhost:6333 QDRANT_COLLECTION=es_words \
    uv run python scripts/ingest.py --lang es --update --reuse-vectors
  echo "Uploading snapshot to the cloud cluster…"
  uv run python scripts/cloud_ingest.py --collection es_words --force
  echo "Verifying cloud counts…"
  curl -sS "${QDRANT_URL%/}/collections/es_words" | head -c 200 || true
else
  echo "Files rebuilt. To refresh Qdrant, rerun with --upload."
fi
