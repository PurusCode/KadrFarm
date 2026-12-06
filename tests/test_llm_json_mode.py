"""Проверка двух режимов JSON: строгого и обычного."""
from types import SimpleNamespace

from pydantic import BaseModel

from kadr_farm.llm_structured import StructuredLLMRouter


class TinyPlan(BaseModel):
    ok: bool


class _Message:
    def __init__(self, content):
        self.content = content
        self.refusal = None
        self.reasoning_content = None
        self.thinking = None


class _Choice:
    def __init__(self, content):
        self.message = _Message(content)
        self.finish_reason = "stop"


class _Response:
    def __init__(self, content):
        self.choices = [_Choice(content)]
        self.id = "fake"
        self.created = 0
        self.usage = None


class _Completions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return _Response(self.responses.pop(0))


class _Chat:
    def __init__(self, completions):
        self.completions = completions


class FakeClient:
    def __init__(self, responses):
        self.completions = _Completions(responses)
        self.chat = _Chat(self.completions)


def _router(client):
    router = StructuredLLMRouter.__new__(StructuredLLMRouter)
    router.router = SimpleNamespace(clients=[("mock", "mock-model", client)])
    return router


def test_strict_mode_uses_json_schema(monkeypatch):
    monkeypatch.setenv("KADR_LLM_JSON_MODE", "schema")
    client = FakeClient(['{"ok": true}'])
    result = _router(client).complete(TinyPlan, "system", "user")
    assert result.ok is True
    call = client.completions.calls[0]
    assert call["response_format"]["type"] == "json_schema"


def test_object_mode_sends_schema_inside_prompt(monkeypatch):
    monkeypatch.setenv("KADR_LLM_JSON_MODE", "object")
    client = FakeClient(['{"ok": true}'])
    result = _router(client).complete(TinyPlan, "system", "user")
    assert result.ok is True
    call = client.completions.calls[0]
    assert call["response_format"]["type"] == "json_object"
    assert "ОБЯЗАТЕЛЬНАЯ СХЕМА ОТВЕТА" in call["messages"][0]["content"]
