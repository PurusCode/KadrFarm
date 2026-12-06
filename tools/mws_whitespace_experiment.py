"""Эксперимент v2: ищем режим, где модель даёт ПОЛНЫЙ и валидный план.
Запуск:  python tools\\mws_whitespace_experiment.py [имя_другой_модели]"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from openai import OpenAI

from kadr_farm.config import load_settings
from kadr_farm.llm_response_guard import WhitespaceRunMonitor, analyze_raw

REQUIRED = [
    "spoken_text", "visual_type", "visual_description", "asset_strategy",
    "provider_id", "gen_prompt", "search_queries", "on_screen_text",
    "motion", "transition_in", "audio_sfx", "shot_id", "source_beat_id",
]

SHOT_ITEM = {
    "type": "object", "additionalProperties": False, "required": REQUIRED,
    "properties": {
        "spoken_text": {"type": "string"},
        "visual_type": {"type": "string"},
        "visual_description": {"type": "string"},
        "asset_strategy": {"type": "string"},
        "provider_id": {"type": "string"},
        "gen_prompt": {"type": ["string", "null"]},
        "search_queries": {"type": "array", "items": {"type": "string"}},
        "on_screen_text": {"type": "array", "items": {"type": "string"}},
        "motion": {"type": "string"},
        "transition_in": {"type": "string"},
        "audio_sfx": {"type": "array", "items": {"type": "object"}},
        "shot_id": {"type": "string"},
        "source_beat_id": {"type": "string"},
    },
}
SCENE_ITEM = {
    "type": "object", "additionalProperties": False,
    "required": ["scene_id", "shots"],
    "properties": {"scene_id": {"type": "string"},
                   "shots": {"type": "array", "items": SHOT_ITEM}},
}
SHOT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["scenes"],
    "properties": {"scenes": {"type": "array", "items": SCENE_ITEM}},
}

BASE_SYSTEM = ("Ты монтажёр-режиссёр. Для сцены s_013 верни 1-2 кадра (shots). "
               "spoken_text копируй дословно из входа. Верни только JSON.")
OBJECT_SYSTEM = (BASE_SYSTEM +
                 "\n\nОБЯЗАТЕЛЬНАЯ СХЕМА ОТВЕТА. Заполни ВСЕ обязательные поля каждого кадра:\n" +
                 json.dumps(SHOT_SCHEMA, ensure_ascii=False))
USER = json.dumps(
    {"scene_id": "s_013",
     "source_beats": [{"source_beat_id": "b01", "spoken_text": "Вторая — давление формата."}]},
    ensure_ascii=False)


def content_check(raw):
    """Проверяет не только JSON, но и полноту: сколько кадров и каких полей не хватает."""
    try:
        data = json.loads(raw)
    except Exception:
        return {"shots": 0, "missing_fields": ["невалидный JSON"], "complete": False}
    scenes = data.get("scenes")
    if scenes is None:
        scenes = [data] if "shots" in data else []
    shots = []
    for scene in scenes:
        shots.extend(scene.get("shots") or [])
    missing = sorted({f for sh in shots for f in REQUIRED if f not in sh})
    return {"shots": len(shots), "missing_fields": missing,
            "complete": bool(shots) and not missing}


def run_condition(client, model, fmt, temperature, reasoning, label, out_dir):
    system = OBJECT_SYSTEM if fmt == "object" else BASE_SYSTEM
    params = {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": USER}],
        "temperature": temperature,
        "max_completion_tokens": 4800,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if reasoning is not None:
        params["extra_body"] = {"reasoning_effort": reasoning}
    if fmt == "schema":
        params["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "shot_plan", "strict": True, "schema": SHOT_SCHEMA}}
    else:
        params["response_format"] = {"type": "json_object"}

    monitor = WhitespaceRunMonitor(max_run=2000)
    parts, finish, usage = [], None, None
    aborted = False
    error_message = None
    started = time.monotonic()
    try:
        stream = client.chat.completions.create(**params)
        for chunk in stream:
            if getattr(chunk, "usage", None):
                usage = (chunk.usage.model_dump()
                         if hasattr(chunk.usage, "model_dump") else dict(chunk.usage))
            if chunk.choices:
                choice = chunk.choices[0]
                if getattr(choice, "finish_reason", None):
                    finish = choice.finish_reason
                delta = getattr(choice.delta, "content", None)
                if delta:
                    parts.append(delta)
                    if monitor.feed(delta):
                        aborted = True
                        stream.close()
                        break
    except Exception as exc:
        error_message = str(exc)[:1000]
        finish = finish or ("error:" + type(exc).__name__)

    raw = "".join(parts)
    record = {
        "condition": label, "model": model, "format": fmt,
        "temperature": temperature, "reasoning_effort": reasoning,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "aborted_early": aborted, "error_message": error_message, "usage": usage,
    }
    record.update(analyze_raw(raw, finish))
    record.update(content_check(raw))
    (out_dir / (label + ".raw.txt")).write_text(raw, encoding="utf-8")
    (out_dir / (label + ".json")).write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def main():
    settings = load_settings()
    provider = settings.providers[0]
    client = OpenAI(base_url=provider.base_url, api_key=provider.api_key,
                    timeout=180.0, max_retries=0)
    alt = sys.argv[1] if len(sys.argv) > 1 else "video-farm-gpt-oss-120b-test"
    out_dir = Path("output/mws_experiment") / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir.mkdir(parents=True, exist_ok=True)

    conditions = [
        (provider.model, "schema", 0.2, "none", "1_schema_strict"),
        (provider.model, "object", 0.2, "none", "2_object_with_schema"),
        (alt,            "object", 0.2, None,   "3_alt_object_with_schema"),
        (alt,            "schema", 0.2, None,   "4_alt_schema_no_reasoning"),
    ]
    results = []
    for model, fmt, temp, reasoning, label in conditions:
        print("-> " + label + " (model=" + model + ") ...", flush=True)
        r = run_condition(client, model, fmt, temp, reasoning, label, out_dir)
        results.append(r)
        print("   пробелов {:.0%}, кадров={}, не хватает полей={}, полный={}, {}с".format(
            r["whitespace_ratio"], r["shots"], len(r["missing_fields"]),
            r["complete"], r["elapsed_seconds"]))
        if r["error_message"]:
            print("   ОШИБКА: " + r["error_message"][:300])

    winners = [r["condition"] for r in results if r["complete"] and not r["aborted_early"]]
    summary = {"results": results, "winners": winners,
               "recommendation": winners[0] if winners else "ни одно условие не дало полный план"}
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("")
    print("ИТОГ: " + str(summary["recommendation"]))
    print("Журнал: " + str(out_dir))


if __name__ == "__main__":
    main()