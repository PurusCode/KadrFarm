import pytest


@pytest.fixture(autouse=True)
def _pin_llm_json_mode(monkeypatch):
    # Тесты не зависят от переменных окружения в консоли.
    monkeypatch.setenv("KADR_LLM_JSON_MODE", "schema")
