"""Проверка ответов модели: не пробелы ли это, и ранний стоп потока пробелов."""
from __future__ import annotations

import json
from typing import Any


class ModelOutputValidationError(RuntimeError):
    """Ответ модели — мусор (пробелы/обрывок). Такой ответ нельзя сохранять."""


def whitespace_ratio(text: str) -> float:
    """Доля пробельных символов: 0.0 = совсем нет, 1.0 = одни пробелы."""
    if not text:
        return 0.0
    ws = sum(1 for ch in text if ch.isspace())
    return ws / len(text)


def nonempty_lines(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.strip())


def _json_ok(raw: str) -> bool:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    try:
        json.loads(cleaned)
        return True
    except Exception:
        return False


def analyze_raw(raw: str, finish_reason: str | None = None) -> dict[str, Any]:
    """Отчёт о качестве ответа: цифры + вердикт."""
    ratio = whitespace_ratio(raw)
    ok = _json_ok(raw)
    degenerate = (
        not raw.strip()
        or ratio > 0.5
        or finish_reason == "whitespace_abort"
        or (finish_reason == "length" and not ok)
    )
    return {
        "content_chars": len(raw),
        "whitespace_ratio": round(ratio, 4),
        "nonempty_lines": nonempty_lines(raw),
        "json_valid": ok,
        "finish_reason": finish_reason,
        "degenerate": degenerate,
    }


def guard_raw_response(raw: str, metadata: dict[str, Any] | None = None) -> None:
    """Бракует мусорный ответ. Вызывается сразу после получения ответа модели."""
    report = analyze_raw(raw, (metadata or {}).get("finish_reason"))
    if report["degenerate"]:
        raise ModelOutputValidationError(
            "Мусорный ответ модели: "
            f"пробелов {report['whitespace_ratio']:.0%}, "
            f"непустых строк {report['nonempty_lines']}, "
            f"finish_reason={report['finish_reason']}, json_valid={report['json_valid']}. "
            "Ответ не сохранён как успешный."
        )


class WhitespaceRunMonitor:
    """Следит за потоком: если подряд идёт много пробелов — пора обрывать."""

    def __init__(self, max_run: int = 2000):
        self.max_run = max_run
        self.run = 0          # сколько пробелов подряд сейчас
        self.total = 0
        self.whitespace = 0
        self.aborted = False

    def feed(self, chunk: str) -> bool:
        """Скормить кусочек ответа. Вернёт True, если поток пора обрывать."""
        if not chunk or self.aborted:
            return self.aborted
        self.total += len(chunk)
        self.whitespace += sum(1 for ch in chunk if ch.isspace())
        stripped = chunk.rstrip()
        if stripped:
            # были непробельные символы: серия = пробелы после последнего из них
            self.run = len(chunk) - len(stripped)
        else:
            self.run += len(chunk)
        if self.run >= self.max_run:
            self.aborted = True
        return self.aborted