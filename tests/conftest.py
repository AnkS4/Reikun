"""Shared test setup.

Tests run against an unreachable Qdrant by default, so a local run behaves
like CI and can never touch the database a developer's .env points at (some
tests exercise ingest guards). Set REIKUN_TEST_LIVE=1 to keep the .env values.
The environment is pinned before any `app` import, because app.config reads
it (and loads .env without overriding set variables) at import time.
"""

import os

if os.environ.get("REIKUN_TEST_LIVE") != "1":
    os.environ["QDRANT_URL"] = "http://127.0.0.1:1"
    os.environ["QDRANT_API_KEY"] = ""
    os.environ["QUERY_REWRITE"] = "heuristic"  # no LLM calls from a .env setting

import pytest


@pytest.fixture(autouse=True)
def _fresh_process_caches():
    """Clear the per-process caches and rate-limit windows around every test,
    so cached fakes or spent request budgets never leak into the next test."""
    from app import api
    from app.common import query_rewrite, ratelimit
    from app.es import search as es_search
    from app.ja import loanwords, retrieval

    def reset() -> None:
        retrieval._search_cached.cache_clear()
        es_search._search_cached.cache_clear()
        es_search._facets_cache = None
        api._ready_cache.clear()
        loanwords._failure = None
        loanwords._empty_at = None
        query_rewrite.reset_breaker()
        query_rewrite.llm_rewrite.cache_clear()
        for limiter in ratelimit.LIMITERS:
            limiter._hits.clear()

    reset()
    yield
    reset()
