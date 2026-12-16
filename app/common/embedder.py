"""
Embedding models (fastembed / ONNX, CPU-only).

    dense   - all-MiniLM-L6-v2 (384-d). Chosen over bge-small-en-v1.5 and
              snowflake-arctic-embed-xs after benchmarking on the gold set
              (see eval/embed_model_bench.py, eval/reports/embed_model_bench.json):
              both alternatives are English-only tuned and score ~0 MRR on
              Japanese-typed queries in this bilingual corpus.
    sparse  - Qdrant/bm25 for the text-search arm of hybrid retrieval.

Everything is lazily instantiated once per process (a lock serialises the first
load, so concurrent first calls don't each load the model); later calls are free.

When QDRANT_CLOUD_INFERENCE is enabled, embeddings are handled by Qdrant Cloud
via models.Document instead of local FastEmbed — the container no longer needs
FastEmbed/ONNX for query-side work (ingest still uses local models).
"""

import threading
from collections.abc import Iterable, Iterator

import numpy as np
from fastembed import SparseTextEmbedding, TextEmbedding
from fastembed.sparse.sparse_embedding_base import SparseEmbedding
from qdrant_client.models import Document

from app.config import EMBED_MODEL, MODELS_DIR, QDRANT_CLOUD_INFERENCE, SPARSE_MODEL

VECTOR_DIM = 384
CACHE_DIR = str(MODELS_DIR)
type QueryVectors = tuple[list[float] | Document | None, SparseEmbedding | Document | None]


_dense: TextEmbedding | None = None
_sparse: SparseTextEmbedding | None = None
_dense_lock = threading.Lock()
_sparse_lock = threading.Lock()
def dense_model() -> TextEmbedding:
    global _dense
    if _dense is None:
        with _dense_lock:
            if _dense is None:  # another thread may have loaded it while we waited
                _dense = TextEmbedding(EMBED_MODEL, cache_dir=CACHE_DIR)
    return _dense
def sparse_model() -> SparseTextEmbedding:
    global _sparse
    if _sparse is None:
        with _sparse_lock:
            if _sparse is None:
                _sparse = SparseTextEmbedding(SPARSE_MODEL, cache_dir=CACHE_DIR)
    return _sparse
def embed_query(
    text: str, *, dense: bool = True, sparse: bool = True,
) -> QueryVectors:
    """
    Dense + sparse embeddings for a single query (uses query-side prefixes).

    Either side can be switched off to skip that model entirely — the
    Japanese route and `text` mode never read the dense vector (the
    English-tuned dense model adds nothing but latency there), `vector` mode
    never reads the sparse one. A skipped side comes back as None.

    In cloud mode, each enabled side is a Document for its own model. The
    caller still selects and fuses the named vectors, just as in local mode.
    """
    if QDRANT_CLOUD_INFERENCE:
        return (
            Document(text=text, model=EMBED_MODEL) if dense else None,
            Document(text=text, model=SPARSE_MODEL) if sparse else None,
        )

    # Local inference: compute vectors with FastEmbed
    dense_vec = next(iter(dense_model().query_embed(text))).tolist() if dense else None
    sparse_vec = next(iter(sparse_model().query_embed(text))) if sparse else None
    return dense_vec, sparse_vec


def embed_documents(
    texts: Iterable[str],
    batch_size: int = 128,
    *,
    sparse_texts: Iterable[str] | None = None,
) -> Iterator[tuple[np.ndarray, SparseEmbedding]]:
    """
    Yield (dense, sparse) pairs for each document, streaming in batches.

    `sparse_texts` overrides the input to the BM25 embedder while `texts`
    feeds the dense model — used at ingest so the dense vector sees glosses
    only while BM25 still indexes headword + reading + glosses (the `ja`
    route is BM25-only and needs the Japanese tokens).
    """
    texts = list(texts)
    sparse_texts = texts if sparse_texts is None else list(sparse_texts)
    dense_iter = dense_model().embed(texts, batch_size=batch_size)
    sparse_iter = sparse_model().embed(sparse_texts, batch_size=batch_size)
    # strict=True: the two models must yield one vector per document. A length
    # mismatch would otherwise truncate silently and misalign dense/sparse
    # pairs — i.e. a corrupt index that only shows up as bad search results.
    for dense, sparse in zip(dense_iter, sparse_iter, strict=True):
        yield np.asarray(dense, dtype=np.float32), sparse


def warm_models() -> None:
    """Download/load every model once (used at Docker build time)."""
    dense_model()
    sparse_model()
