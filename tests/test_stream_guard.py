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


def _router(client):
    router = StructuredLLMRouter.__new__(StructuredLLMRouter)
    router.router = SimpleNamespace(clients=[("mock", "mock-model", client)])
    return router


def test_whitespace_stream_is_aborted_early():
    chunks = [_Chunk('{"ok": true')] + [_Chunk("\n        ") for _ in range(400)]
    completions = FakeStreamCompletions(chunks)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    with pytest.raises(StructuredLLMError):
        _router(client).complete(TinyPlan, "system", "user")
    assert completions.last_stream.closed is True
    assert completions.last_stream.consumed < 401


def test_streaming_params_are_sent():
    chunks = [_Chunk('{"ok": true}', finish="stop")]
    completions = FakeStreamCompletions(chunks)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    result = _router(client).complete(TinyPlan, "system", "user")
    assert result.ok is True
    assert completions.calls[0]["stream"] is True