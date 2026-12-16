"""Query-rewrite tests that do not touch a live LLM or Qdrant."""

import pytest

import app.common.query_rewrite as query_rewrite
import app.ja.grammar as grammar_explain


@pytest.fixture(autouse=True)
def _clear_llm_cache():
    query_rewrite.llm_rewrite.cache_clear()
    yield
    query_rewrite.llm_rewrite.cache_clear()


def _patch_chat(monkeypatch: pytest.MonkeyPatch, reply: str, calls: list[str] | None = None):
    def fake_chat(system: str, user: str, **kwargs) -> str:
        if calls is not None:
            calls.append(user)
        return reply

    monkeypatch.setattr(grammar_explain, "chat", fake_chat)


def test_parse_pivot_json_tolerates_fences_and_prose():
    raw = """```json
    {"english":"supermarket","japanese":["スーパー","スーパーマーケット","コンビニ"]}
    ```"""
    assert query_rewrite._parse_llm_rewrite(raw, "fallback") == (
        "supermarket",
        ("スーパー", "スーパーマーケット", "コンビニ"),
    )


def test_parse_pivot_rejects_romaji_and_keeps_english_fallback():
    assert query_rewrite._parse_llm_rewrite("market", "market") == ("market", ())
    assert query_rewrite._parse_llm_rewrite(
        '{"english":"cat","japanese":["neko","猫"]}', "cat"
    ) == ("cat", ("猫",))
    assert query_rewrite._parse_llm_rewrite(
        '{"english":"cat","japanese":["猫(ねこ)"]}', "cat"
    ) == ("cat", ("猫",))


def test_heuristic_short_circuits_one_word_lookups(monkeypatch):
    calls: list[str] = []
    _patch_chat(monkeypatch, "{}", calls)
    rw = query_rewrite.rewrite_query("what is the word for weather", mode="auto")
    assert rw.query == "weather"
    assert rw.method == "heuristic"
    assert rw.japanese == ()
    assert calls == []


def test_heuristic_phrase_is_sent_to_llm(monkeypatch):
    calls: list[str] = []
    _patch_chat(
        monkeypatch,
        '{"english":"tired","japanese":["疲れる","疲れている"]}',
        calls,
    )
    rw = query_rewrite.rewrite_query("a word for feeling very tired", mode="auto")
    assert rw.query == "tired"
    assert rw.method == "llm"
    assert rw.japanese == ("疲れる", "疲れている")
    assert calls == ["a word for feeling very tired"]


def test_three_word_description_gets_a_pivot(monkeypatch):
    calls: list[str] = []
    _patch_chat(monkeypatch, '{"english":"puppy","japanese":["子犬"]}', calls)
    rw = query_rewrite.rewrite_query("a baby dog", mode="auto")
    assert rw.query == "puppy"
    assert rw.japanese == ("子犬",)
    assert calls == ["a baby dog"]


def test_llm_failure_falls_back_to_heuristic(monkeypatch):
    def failing_chat(*args, **kwargs):
        raise RuntimeError("down")

    monkeypatch.setattr(grammar_explain, "chat", failing_chat)
    rw = query_rewrite.rewrite_query("a word for feeling very tired", mode="auto")
    assert rw.query == "feeling very tired"
    assert rw.method == "heuristic"
    assert rw.japanese == ()


def test_malformed_llm_reply_falls_back_to_heuristic(monkeypatch):
    _patch_chat(monkeypatch, "")
    rw = query_rewrite.rewrite_query("a word for feeling very tired", mode="auto")
    assert rw.query == "feeling very tired"
    assert rw.method == "heuristic"
    assert rw.japanese == ()


def test_heuristic_mode_never_calls_the_llm(monkeypatch):
    calls: list[str] = []
    _patch_chat(monkeypatch, "{}", calls)
    rw = query_rewrite.rewrite_query("a word for feeling very tired", mode="heuristic")
    assert rw.query == "feeling very tired"
    assert rw.method == "heuristic"
    assert rw.japanese == ()
    assert calls == []


def test_japanese_input_is_not_pivoted(monkeypatch):
    calls: list[str] = []
    _patch_chat(monkeypatch, "{}", calls)
    for q in ("猫", "「猫」", "〜たい", "\uff08東京\uff09"):
        rw = query_rewrite.rewrite_query(q, mode="auto")
        assert rw.query == q
        assert rw.method == "none"
        assert rw.japanese == ()
    assert calls == []


def test_is_japanese_detection():
    assert query_rewrite.is_japanese("猫")
    assert query_rewrite.is_japanese("「猫」")
    assert query_rewrite.is_japanese("〜たい")
    assert query_rewrite.is_japanese("\uff08美味しいケーキ\uff09")
    assert not query_rewrite.is_japanese("how to say 食べる")
    assert not query_rewrite.is_japanese("water")
    assert not query_rewrite.is_japanese("")


def test_llm_failure_is_flagged_and_search_is_not_cached(monkeypatch: pytest.MonkeyPatch):
    """A failed LLM rewrite falls back to the heuristic, but the response must be
    degraded so `_search_cached` retries instead of pinning the fallback."""
    from app.ja import retrieval

    calls: list[str] = []

    def failing_chat(system: str, user: str, **kwargs) -> str:
        calls.append(user)
        raise TimeoutError("llm down")

    monkeypatch.setattr(grammar_explain, "chat", failing_chat)
    rw = query_rewrite.rewrite_query("a word for feeling very tired", "auto")
    assert rw.failed and rw.method == "heuristic" and rw.query == "feeling very tired"
    assert not query_rewrite.rewrite_query("a word for feeling very tired", "heuristic").failed

    monkeypatch.setattr(retrieval, "embed_query", lambda query, **kwargs: (None, None))
    monkeypatch.setattr(retrieval, "_auto_search", lambda *a, **k: [])
    first = retrieval.search("a word for feeling very tired", 5, "auto", rewrite_mode="auto")
    second = retrieval.search("a word for feeling very tired", 5, "auto", rewrite_mode="auto")
    assert first.degraded and second.degraded
    assert "cached" not in second.meta
    assert len(calls) == 1  # only the direct call: the breaker skips the LLM for the searches


def test_llm_outage_trips_a_breaker_so_repeat_searches_call_chat_once(monkeypatch: pytest.MonkeyPatch):
    from app.ja import retrieval
    calls: list[dict] = []
    def failing_chat(system: str, user: str, **kwargs) -> str:
        calls.append(kwargs)
        raise TimeoutError("llm down")
    monkeypatch.setattr(grammar_explain, "chat", failing_chat)
    monkeypatch.setattr(retrieval, "embed_query", lambda query, **kwargs: (None, None))
    monkeypatch.setattr(retrieval, "_auto_search", lambda *a, **k: [{"kanji_form": "x"}])
    responses = [retrieval.search("a word for feeling very tired", 5, "auto", rewrite_mode="auto") for _ in range(3)]
    assert len(calls) == 1
    assert calls[0]["retries"] == 0 and len(calls[0]["models"]) <= 1  # the rewrite is a single cheap attempt
    # Breaker-skipped calls are flagged failed too, so none of them is cached.
    assert all(r.degraded and r.rewrite.failed for r in responses)
    assert all(r.rewrite.query == "feeling very tired" for r in responses)

def test_breaker_closes_after_its_window(monkeypatch: pytest.MonkeyPatch):
    calls: list[str] = []
    def failing_chat(system: str, user: str, **kwargs) -> str:
        calls.append(user)
        raise TimeoutError("llm down")
    monkeypatch.setattr(grammar_explain, "chat", failing_chat)
    query_rewrite.rewrite_query("a word for feeling very tired", "auto")
    query_rewrite.rewrite_query("a word for feeling very tired", "auto")
    assert len(calls) == 1
    monkeypatch.setattr(query_rewrite, "_breaker_until", 0.0)
    query_rewrite.rewrite_query("a word for feeling very tired", "auto")
    assert len(calls) == 2
