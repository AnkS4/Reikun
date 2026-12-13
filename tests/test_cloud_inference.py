from types import SimpleNamespace

import pytest
from qdrant_client.models import Document, Filter, Prefetch

from app.common import embedder
from app.config import DENSE_VECTOR, EMBED_MODEL, SPARSE_MODEL, SPARSE_VECTOR
from app.es import search as es
from app.ja import retrieval


@pytest.mark.parametrize(("language", "expected"), [
    ("ja", {SPARSE_VECTOR: SPARSE_MODEL}),
    ("en", {DENSE_VECTOR: EMBED_MODEL, SPARSE_VECTOR: SPARSE_MODEL}),
    ("es", {SPARSE_VECTOR: SPARSE_MODEL}),
    ("es-en", {DENSE_VECTOR: EMBED_MODEL, SPARSE_VECTOR: SPARSE_MODEL}),
])
def test_cloud_search_sends_named_model_prefetches(monkeypatch, language, expected):
    sent = {}

    def query_points(collection, **params):
        sent.update(params)
        return SimpleNamespace(points=[])

    client = SimpleNamespace(query_points=query_points)
    monkeypatch.setattr(embedder, "QDRANT_CLOUD_INFERENCE", True)
    monkeypatch.setattr(retrieval, "qdrant_client", lambda: client)
    monkeypatch.setattr(retrieval, "_exact_filter", lambda _: Filter())
    monkeypatch.setattr(es, "qdrant_client", lambda: client)
    monkeypatch.setattr(es, "_looks_spanish", lambda _: language == "es")
    if language.startswith("es"):
        es._es_query("casa", 4)
    else:
        vectors = embedder.embed_query("test", dense=language != "ja")
        route = "ja" if language == "ja" else "en_word"
        retrieval._auto_search("test", 4, vectors=vectors, route=route)
    prefetch = sent["prefetch"]
    arms = prefetch.prefetch if isinstance(prefetch, Prefetch) else prefetch
    names = {arm.using: arm.query.model for arm in arms if isinstance(arm.query, Document)}
    assert names == expected


def test_cloud_direct_modes_use_the_requested_vector(monkeypatch):
    sent = []

    def query_points(collection, *, query, using, **kwargs):
        sent.append((query.model, using))
        return SimpleNamespace(points=[])

    monkeypatch.setattr(embedder, "QDRANT_CLOUD_INFERENCE", True)
    monkeypatch.setattr(retrieval, "qdrant_client", lambda: SimpleNamespace(query_points=query_points))
    retrieval.vector_search("word")
    retrieval.text_search("word")
    assert sent == [(EMBED_MODEL, DENSE_VECTOR), (SPARSE_MODEL, SPARSE_VECTOR)]
