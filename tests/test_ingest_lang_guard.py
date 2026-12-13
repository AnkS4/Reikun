"""Safety gate: a language pack must never ingest into the other pack's collection."""

import pytest

from scripts.common import ingest


def test_es_chunks_refuse_the_japanese_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "COLLECTION", "jmdict_chunks")
    with pytest.raises(ValueError, match="QDRANT_COLLECTION=es_words"):
        ingest.run(lang="es")


def test_ja_chunks_refuse_the_spanish_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "COLLECTION", "es_words")
    with pytest.raises(ValueError, match="QDRANT_COLLECTION=jmdict_chunks"):
        ingest.run(lang="ja")
