"""LLM failover/retry behavior of the grammar explainer (SDK mocked out)."""

from contextlib import closing, contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import app.ja.grammar as ge
from app.config import LLM_MODEL, LLM_MODEL_FALLBACK


def _resp(text: str, finish: str = "stop"):
    """Minimal stand-in for a ChatCompletion / stream chunk."""
    choice = MagicMock()
    choice.message.content = text
    choice.delta.content = text
    choice.finish_reason = finish
    resp = MagicMock()
    resp.choices = [choice]
    return resp


def _client(create):
    client = MagicMock()
    client.chat.completions.create.side_effect = create
    return client


@contextmanager
def _stream(chunks):
    yield iter(chunks)


def _no_sleep(monkeypatch):
    monkeypatch.setattr(ge.time, "sleep", lambda _: None)


def _patch_client(monkeypatch, client):
    monkeypatch.setattr(ge, "_llm_client", lambda: client)


def test_chat_primary_success(monkeypatch):
    client = _client(lambda **kw: _resp("answer"))
    _patch_client(monkeypatch, client)
    run = ge.ExplanationRun(model="")
    assert ge.chat("sys", "user", run=run) == "answer"
    assert client.chat.completions.create.call_args.kwargs["model"] == LLM_MODEL
    assert run.model == LLM_MODEL


def test_chat_fails_over_to_fallback(monkeypatch):
    def create(**kw):
        if kw["model"] == LLM_MODEL:
            raise RuntimeError("429: daily quota exhausted")
        return _resp("fallback answer")

    _patch_client(monkeypatch, _client(create))
    _no_sleep(monkeypatch)
    run = ge.ExplanationRun(model="")
    assert ge.chat("sys", "user", retries=0, run=run) == "fallback answer"
    assert run.model == LLM_MODEL_FALLBACK


def test_chat_all_models_down(monkeypatch):
    def create(**kw):
        raise RuntimeError("boom")

    _patch_client(monkeypatch, _client(create))
    _no_sleep(monkeypatch)
    with pytest.raises(RuntimeError, match="service is down"):
        ge.chat("sys", "user", retries=0)


def test_chat_skips_empty_fallback(monkeypatch):
    calls = []

    def create(**kw):
        calls.append(kw["model"])
        return _resp("ok")

    _patch_client(monkeypatch, _client(create))
    monkeypatch.setattr(ge, "LLM_MODEL", "primary")
    monkeypatch.setattr(ge, "LLM_MODEL_FALLBACK", "")
    assert ge.chat("sys", "user", retries=0) == "ok"
    assert calls == ["primary"]


def test_chat_retries_same_model_then_succeeds(monkeypatch):
    calls = []

    class FlakeError(Exception):
        status_code = 500

    def create(**kw):
        calls.append(kw["model"])
        if len(calls) == 1:
            raise FlakeError("transient 5xx")
        return _resp("ok")

    _patch_client(monkeypatch, _client(create))
    _no_sleep(monkeypatch)
    assert ge.chat("sys", "user", retries=1) == "ok"
    assert calls == [LLM_MODEL, LLM_MODEL]  # retried before falling over


@pytest.mark.parametrize("value", ["nan", "-1", "inf"])
def test_invalid_provider_retry_after_uses_default_delay(value):
    error = RuntimeError("try again")
    error.response = SimpleNamespace(headers={"retry-after": value})
    assert ge._retry_after(error) == 3.0


def test_chat_truncated_retries_with_bigger_budget(monkeypatch):
    budgets = []
    from app.common.llm import provider

    token_param = provider().token_param

    def create(**kw):
        budgets.append(kw[token_param])
        if len(budgets) == 1:
            return _resp("cut off mid-", finish="length")
        return _resp("full answer")

    _patch_client(monkeypatch, _client(create))
    _no_sleep(monkeypatch)
    assert ge.chat("sys", "user", max_tokens=100, retries=1) == "full answer"
    assert budgets == [100, 150]


def test_stream_failover(monkeypatch):
    def create(**kw):
        if kw["model"] == LLM_MODEL:
            raise RuntimeError("stream refused")
        return _stream([_resp("hel", None), _resp("lo", "stop")])

    _patch_client(monkeypatch, _client(create))
    _no_sleep(monkeypatch)
    run = ge.ExplanationRun(model="")
    assert "".join(ge.explain_grammar_stream("文です。", "It is a sentence.", run=run)) == "hello"
    assert run.model == LLM_MODEL_FALLBACK


def test_stream_blocking_fallback_keeps_pinned_model(monkeypatch):
    """A pinned model must not silently widen to the primary/fallback pair
    when every stream attempt fails and the blocking call takes over."""
    calls = []

    def create(**kw):
        calls.append(kw["model"])
        if kw.get("stream"):
            raise RuntimeError("stream refused")
        return _resp("blocking answer")

    _patch_client(monkeypatch, _client(create))
    _no_sleep(monkeypatch)
    out = "".join(ge.explain_grammar_stream("文です。", "It is a sentence.", model="pinned-model"))
    assert out == "blocking answer"
    assert calls == ["pinned-model", "pinned-model"]


def test_stream_tidy_strips_repeated_parentheticals(monkeypatch):
    """Live deltas obey tidy_bullets' rules: `**が** (が)` loses the echo
    parenthetical and a repeated pattern bullet vanishes entirely."""
    chunks = [
        _resp("- **が** (が) — marks", None),
        _resp(" the subject.\n- **を** (を) — marks", None),
        _resp(" the object.\n- **が** (が) — marks the subject again.", "stop"),
    ]
    _patch_client(monkeypatch, _client(lambda **kw: _stream(chunks)))
    _no_sleep(monkeypatch)
    out = "".join(ge.explain_grammar_stream("誰が食べますか。", "who eats"))
    assert out == "- **が** — marks the subject.\n- **を** — marks the object.\n"


def test_stream_eof_without_provider_finish_is_an_error(monkeypatch):
    _patch_client(monkeypatch, _client(lambda **kw: _stream([_resp("partial", None)])))
    with pytest.raises(RuntimeError, match="did not finish"):
        list(ge.explain_grammar_stream("文です。", "It is a sentence."))


def test_interleaved_streams_keep_their_own_model(monkeypatch):
    _patch_client(monkeypatch, _client(lambda **kw: _stream([_resp(kw["model"])])))
    first, second = ge.ExplanationRun("default"), ge.ExplanationRun("default")
    with (
        closing(ge._explain_grammar_stream("例", "", model="first", run=first)) as first_stream,
        closing(ge._explain_grammar_stream("例", "", model="second", run=second)) as second_stream,
    ):
        assert next(first_stream) == "first"
        assert next(second_stream) == "second"
        assert first.model == "first"
        assert second.model == "second"


def test_tidy_bullets_dedupes_and_deparenthesises():
    text = ("- **が** (が) — marks the subject.\n"
            "- **が** — marks the subject again.\n"
            "- **を** (を) — marks the object.\n"
            "- **。** (。) — 。\n")
    out = ge.tidy_bullets(text, 4)
    assert out == "- **が** — marks the subject.\n- **を** — marks the object."


def test_tidy_bullets_preserves_prose_parentheticals_and_empty_scaffolds():
    text = ("- **が** (が) — explains that (が) marks the subject.\n"
            "- **〜たい** (たい) — \n"
            "- **〜たい** (たい) — expresses desire.\n"
            "- **たい** — also expresses desire.\n"
            "- **を** — marks object.\n")
    out = ge.tidy_bullets(text, 4)
    assert out == ("- **が** — explains that (が) marks the subject.\n"
                   "- **〜たい** — expresses desire.\n"
                   "- **を** — marks object.")


def test_tidy_bullets_strips_fullwidth_echo_parenthetical():
    text = "- **は**\uff08は\uff09— marks the topic.\n- **が**\uff08が\uff09— marks the subject."
    assert ge.tidy_bullets(text, 4) == "- **は** — marks the topic.\n- **が** — marks the subject."


def test_tidy_bullets_keeps_pattern_match_in_prose():
    """A parenthetical in the explanation that happens to repeat the pattern
    is prose, not the echo parenthesis — only a pattern-segment one goes."""
    text = ("- **は** — the topic marker; (は) is pronounced wa.\n"
            "- **が** — marks the subject (が) in this sentence.\n")
    out = ge.tidy_bullets(text, 4)
    assert out == ("- **は** — the topic marker; (は) is pronounced wa.\n"
                   "- **が** — marks the subject (が) in this sentence.")


def test_stream_tidy_suppresses_cut_off_when_cap_satisfied():
    deltas = [
        "- **が** — marks subject\n",
        "- **を** — marks object\n",
        "- **に** — marks target\n",
        "\n\n*(cut off — press Explain again)*",
    ]
    out = "".join(ge._tidy_stream(iter(deltas), max_bullets=3))
    assert out == "- **が** — marks subject\n- **を** — marks object\n- **に** — marks target\n"


def test_stream_tidy_keeps_cut_off_when_cap_not_satisfied():
    deltas = [
        "- **が** — marks subject\n",
        "- **を** — marks the obj",
        "\n\n*(cut off — press Explain again)*",
    ]
    out = "".join(ge._tidy_stream(iter(deltas), max_bullets=3))
    assert out == "- **が** — marks subject\n- **を** — marks the obj\n\n*(cut off — press Explain again)*"


def test_stream_all_down_raises_service_down(monkeypatch):
    def create(**kw):
        raise RuntimeError("429: quota")

    _patch_client(monkeypatch, _client(create))
    _no_sleep(monkeypatch)
    with pytest.raises(RuntimeError, match="service is down"):
        list(ge.explain_grammar_stream("文です。", "It is a sentence."))


def test_explain_grammar_uses_level_budget(monkeypatch):
    client = _client(lambda **kw: _resp("answer"))
    _patch_client(monkeypatch, client)
    ge.explain_grammar("文です。", "It is a sentence.", "N5")
    kw = client.chat.completions.create.call_args.kwargs
    from app.common.llm import provider

    assert kw[provider().token_param] == ge._LEVEL["N5"].token_budget
    assert "<sentence>文です。</sentence>" in kw["messages"][1]["content"]
    assert "<meaning>It is a sentence.</meaning>" in kw["messages"][1]["content"]


def test_chat_permanent_error_skips_to_fallback(monkeypatch):
    """A non-retryable error (401/bad request) must not burn retry attempts —
    it fails over to the next model immediately."""
    calls = []

    def create(**kw):
        calls.append(kw["model"])
        if kw["model"] == LLM_MODEL:
            raise RuntimeError("401 invalid api key")  # no status_code → non-retryable
        return _resp("fallback ok")

    _patch_client(monkeypatch, _client(create))
    _no_sleep(monkeypatch)
    assert ge.chat("sys", "user", retries=2) == "fallback ok"
    assert calls == [LLM_MODEL, LLM_MODEL_FALLBACK]  # one attempt each, no retries


def test_chat_long_retry_after_fails_over(monkeypatch):
    """429 with retry-after > MAX_BACKOFF_S = daily quota gone → next model."""
    calls = []

    class RateLimited(Exception):
        status_code = 429
        response = MagicMock(headers={"retry-after": "86400"})

    def create(**kw):
        calls.append(kw["model"])
        if kw["model"] == LLM_MODEL:
            raise RateLimited("quota")
        return _resp("fallback ok")

    _patch_client(monkeypatch, _client(create))
    _no_sleep(monkeypatch)
    assert ge.chat("sys", "user", retries=2) == "fallback ok"
    assert calls == [LLM_MODEL, LLM_MODEL_FALLBACK]


def test_chat_drops_reasoning_effort_when_model_rejects_it(monkeypatch):
    """A non-reasoning model 400s on reasoning_effort — the param is dropped
    and the same model retried inside that attempt (reasoning-capable path)."""
    from app.common.llm import Provider

    calls = []

    def create(**kw):
        calls.append(dict(kw))
        if "reasoning_effort" in kw:
            raise RuntimeError("400: reasoning_effort is not supported")
        return _resp("plain ok")

    # Force a reasoning-capable provider so the first attempt includes the param.
    monkeypatch.setattr(
        ge,
        "_llm_provider",
        lambda: Provider(
            name="groq",
            base_url="https://api.groq.com/openai/v1",
            api_key_env="GROQ_API_KEY",
            default_model=LLM_MODEL,
            default_fallback=LLM_MODEL_FALLBACK,
            reasoning=True,
            token_param="max_completion_tokens",
        ),
    )
    _patch_client(monkeypatch, _client(create))
    _no_sleep(monkeypatch)
    assert ge.chat("sys", "user", retries=0) == "plain ok"
    assert "reasoning_effort" in calls[0] and "reasoning_effort" not in calls[1]
    assert calls[0]["model"] == calls[1]["model"] == LLM_MODEL


def test_validate_input_caps_and_normalises():
    s, e, _h = ge.validate_input("  日本語　を  話す  ", "  speak Japanese  ")
    assert s == "日本語 を 話す" and e == "speak Japanese"
    assert ge.validate_input("文", "en", "x" * 9999)[2] == "x" * ge.MAX_HINT_CHARS
    with pytest.raises(ValueError, match="empty"):
        ge.validate_input("   ")
    with pytest.raises(ValueError, match="too long"):
        ge.validate_input("あ" * (ge.MAX_SENTENCE_CHARS + 1))


def test_prompt_is_data_only_and_system_carries_level():
    """The level lives once, in the system prompt — not duplicated per call."""
    user = ge.level_aware_prompt("文", "en", "N1")
    assert "Student level" not in user
    assert "Student level: N1" in ge.level_aware_system("N1")
    assert ge.level_aware_system("N1") is ge.level_aware_system("N1")  # cached


def test_llm_client_owns_retries(monkeypatch):
    """SDK-level retries must be off (our ladder owns them) and a timeout set."""
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    import app.common.llm as llm

    monkeypatch.setattr(llm, "api_key", lambda: "test-key")
    monkeypatch.setattr(
        llm,
        "provider",
        lambda: llm.PROVIDERS["groq"],
    )
    llm.client.cache_clear()
    client = llm.client()
    assert client.max_retries == 0 and client.timeout == 30.0
    llm.client.cache_clear()


def test_prompt_rules_present():
    sys_prompt = ge.level_aware_system("N1")
    assert "English" in sys_prompt and "hard limits" in sys_prompt
    assert "never paraphrase or revisit" in sys_prompt  # anti-repetition remains a rule
    assert "<sentence>" in ge.level_aware_prompt("文", "en", "N5")
    assert "<analysis>" in ge.level_aware_prompt("文", "en", "N5", hint="verb/past")




def test_providers_registered():
    from app.common.llm import PROVIDERS

    assert set(PROVIDERS) == {"groq", "gemini", "cohere", "nebius"}


def test_stream_drops_leaked_control_tokens():
    out = "".join(ge._tidy_stream(iter(["- ok\n- fine<|im", "_end|>junk\nmore"]), 5))
    assert "junk" not in out and "<|" not in out and "fine" in out
