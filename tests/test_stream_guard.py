"""Проверяем, что поток пробелов обрывается рано, а обычные ответы не ломаются."""
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from kadr_farm.llm_structured import StructuredLLMError, StructuredLLMRouter


class TinyPlan(BaseModel):
    ok: bool


class _Delta:
    def __init__(self, content):
        self.content = content


class _ChunkChoice:
    def __init__(self, content, finish):
        self.delta = _Delta(content)
        self.finish_reason = finish


class _Chunk:
    def __init__(self, content, finish=None):
        self.choices = [_ChunkChoice(content, finish)]
        self.usage = None
        self.id = "chunk"
        self.created = 0


class FakeStream:
    def __init__(self, chunks):
        self._chunks = chunks
        self.consumed = 0
        self.closed = False

    def __iter__(self):
        for chunk in self._chunks:
            self.consumed += 1
            yield chunk

    def close(self):
        self.closed = True


class FakeStreamCompletions:
    def __init__(self, chunks):
        self._chunks = chunks
        self.calls = []
        self.last_stream = None

    def create(self, **kwargs):
        self.calls.append(kwargs)
        self.last_stream = FakeStream(self._chunks)
        return self.last_stream


def _router(client, extra_clients=()):
    router = StructuredLLMRouter.__new__(StructuredLLMRouter)
    router.router = SimpleNamespace(
        clients=[("primary", "primary-model", client), *list(extra_clients)]
    )
    return router


def test_whitespace_stream_is_aborted_early_and_never_repaired_or_fallback(monkeypatch):
    monkeypatch.setenv("KADR_LLM_JSON_MODE", "object")
    chunks = [_Chunk('{"ok": true')] + [_Chunk("\n        ") for _ in range(400)]
    primary_completions = FakeStreamCompletions(chunks)
    primary = SimpleNamespace(chat=SimpleNamespace(completions=primary_completions))

    secondary_completions = FakeStreamCompletions([_Chunk('{"ok": true}', finish="stop")])
    secondary = SimpleNamespace(chat=SimpleNamespace(completions=secondary_completions))

    router = _router(primary, [("secondary", "secondary-model", secondary)])
    with pytest.raises(StructuredLLMError, match="repair and provider fallback were not attempted"):
        router.complete(TinyPlan, "system", "user")

    assert primary_completions.last_stream.closed is True
    assert primary_completions.last_stream.consumed < 401
    assert len(primary_completions.calls) == 1, "repair request must not be sent"
    assert secondary_completions.calls == [], "secondary provider must not be called"


def test_truncated_length_response_is_not_repaired_or_fallback(monkeypatch):
    monkeypatch.setenv("KADR_LLM_JSON_MODE", "object")
    primary_completions = FakeStreamCompletions([_Chunk('{"ok": true', finish="length")])
    primary = SimpleNamespace(chat=SimpleNamespace(completions=primary_completions))
    secondary_completions = FakeStreamCompletions([_Chunk('{"ok": true}', finish="stop")])
    secondary = SimpleNamespace(chat=SimpleNamespace(completions=secondary_completions))

    router = _router(primary, [("secondary", "secondary-model", secondary)])
    with pytest.raises(StructuredLLMError, match="repair and provider fallback were not attempted"):
        router.complete(TinyPlan, "system", "user")

    assert len(primary_completions.calls) == 1, "truncated output must not trigger repair"
    assert secondary_completions.calls == [], "truncated output must not trigger provider fallback"


def test_streaming_params_are_sent(monkeypatch):
    monkeypatch.setenv("KADR_LLM_JSON_MODE", "object")
    chunks = [_Chunk('{"ok": true}', finish="stop")]
    completions = FakeStreamCompletions(chunks)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    result = _router(client).complete(TinyPlan, "system", "user")
    assert result.ok is True
    assert completions.calls[0]["stream"] is True