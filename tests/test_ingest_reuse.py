"""--reuse-vectors reads exactly the changed ids and re-embeds only what drifted."""

from types import SimpleNamespace

import numpy as np
import pytest
from qdrant_client import QdrantClient

from app.common.embedder import VECTOR_DIM
from app.config import COLLECTION, DENSE_VECTOR
from scripts.common import ingest


def _chunk(cid: int, meaning: str, **extra) -> dict:
    return {"id": cid, "kanji_form": None, "reading": f"r{cid}", "meanings": [meaning],
            "gloss_keys": [meaning], "example_sentences": [], "text": f"r{cid}: {meaning}",
            "sparse_text": f"r{cid}: {meaning}", **extra}


@pytest.fixture
def embedded(monkeypatch):
    """Fake embedder: dense vector filled with a per-call counter, so a reused
    vector is distinguishable from a re-embedded one."""
    calls: list[list[str]] = []

    def fake(texts, batch_size, sparse_texts):
        texts, sparse = list(texts), list(sparse_texts)
        calls.append(texts)
        for _ in zip(texts, sparse, strict=True):
            dense = np.ones(VECTOR_DIM, dtype=np.float32)
            dense[0] = 10.0 * len(calls)  # survives cosine normalisation
            yield dense, SimpleNamespace(indices=np.array([1, 2]), values=np.array([0.5, 0.5]))

    monkeypatch.setattr(ingest, "embed_documents", fake)
    return calls


@pytest.mark.filterwarnings("ignore:Payload indexes have no effect")
def test_reuse_vectors_reembeds_only_drifted_and_missing(embedded):
    client = QdrantClient(":memory:")
    ingest.recreate_collection(client)
    original = [_chunk(1, "cat"), _chunk(2, "dog"), _chunk(3, "bird")]
    ingest._upsert_pipelined(client, [ingest._embed_points(original, {})], len(original))
    assert len(embedded) == 1

    todo = [
        _chunk(2, "dog", notes=["payload-only change"]),  # same embed inputs: reuse
        _chunk(3, "sparrow"),                              # meanings drifted: re-embed
        _chunk(4, "fish"),                                 # not stored yet: embed
    ]
    ingest.reuse_vectors_upload(client, todo, {})

    assert embedded[1:] == [["sparrow", "fish"]]  # one re-embed call, only the two
    points = {int(p.id): p for p in client.retrieve(COLLECTION, ids=[1, 2, 3, 4], with_vectors=True)}
    assert set(points) == {1, 2, 3, 4}
    assert points[2].vector[DENSE_VECTOR][0] == pytest.approx(points[1].vector[DENSE_VECTOR][0])
    assert points[2].payload["notes"] == ["payload-only change"]
    assert points[3].vector[DENSE_VECTOR][0] != pytest.approx(points[1].vector[DENSE_VECTOR][0])
    assert points[3].payload["meanings"] == ["sparrow"]


@pytest.mark.filterwarnings("ignore:Payload indexes have no effect")
def test_failed_seed_build_drops_the_partial_collection(monkeypatch):
    """--seed-from builds a fresh collection; dying mid-way must not leave a
    partial one that check_state() would serve as ready."""
    local = QdrantClient(":memory:")
    monkeypatch.setattr(ingest, "QdrantClient", lambda **kw: local)
    monkeypatch.setattr(ingest, "load_chunks", lambda *a, **k: [_chunk(1, "cat")])

    def boom(*a, **k):
        raise ConnectionError("source went away")

    monkeypatch.setattr(ingest, "reuse_vectors_upload", boom)
    with pytest.raises(ConnectionError):
        ingest.run(seed_from="http://source.invalid")
    assert not local.collection_exists(COLLECTION)
