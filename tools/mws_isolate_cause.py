"""Ищем настоящую причину пробелов: меняем строго по одному параметру.
Запуск из корня:  python tools\\mws_isolate_cause.py"""
from __future__ import annotations

import copy
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from openai import OpenAI
from pydantic import BaseModel

from kadr_farm.config import load_settings
from kadr_farm.llm_structured import _schema_for_provider
from kadr_farm.llm_response_guard import WhitespaceRunMonitor, analyze_raw

BEATS = [
    ("b01", "Первая ошибка — верить уверенному тону."),
    ("b02", "Вторая — давление формата."),
    ("b03", "Третья — путать источник и пересказ."),
    ("b04", "Четвёртая — принимать дату за истину."),
    ("b05", "Пятая — считать длинный ответ точным."),
]
REQUIRED = [
    "spoken_text", "visual_type", "visual_description", "asset_strategy",
    "provider_id", "gen_prompt", "search_queries", "on_screen_text",
    "motion", "transition_in", "audio_sfx", "shot_id", "source_beat_id",
]


class Shot(BaseModel):
    spoken_text: str
    visual_type: str
    visual_description: str
    asset_strategy: str
    provider_id: str
    gen_prompt: str | None
    search_queries: list[str]
    on_screen_text: list[str]
    motion: str
    transition_in: str
    audio_sfx: list[dict]
    shot_id: str
    source_beat_id: str


class Scene(BaseModel):
    scene_id: str
    shots: list[Shot]


class ShotPlan(BaseModel):
    scenes: list[Scene]


EXPLICIT = (
    "Ты монтажёр-режиссёр. Для сцены s_013 верни РОВНО 5 кадров (shots) — "
    "по одному на каждый source_beat, в том же порядке. "
    "spoken_text копируй дословно. shot_id делай вида b01_s01, b02_s01 и так далее. "
    "Заполни ВСЕ обязательные поля каждого кадра. Верни только JSON."
)
VAGUE = ("Ты монтажёр-режиссёр. Верни JSON по схеме: для сцены s_013 один-два shot. "
         "spoken_text дословно из входа. Верни только JSON.")
USER = json.dumps(
    {"scene_id": "s_013",
     "source_beats": [{"source_beat_id": b, "spoken_text": t} for b, t in BEATS]},
    ensure_ascii=False)

REAL_SCHEMA = _schema_for_provider(ShotPlan)


def _find(node, key):
    if isinstance(node, dict):
        if key in node and isinstance(node[key], dict):
            yield node[key]
        for value in node.values():
            yield from _find(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from _find(value, key)


# Та же схема, но «может быть null» записано неправильно — как в моём прошлом эксперименте.
BAD_SCHEMA = copy.deepcopy(REAL_SCHEMA)
for gp in _find(BAD_SCHEMA, "gen_prompt"):
    gp.clear()
    gp["type"] = ["string", "null"]


def check(raw):
    try:
        data = json.loads(raw)
    except Exception:
        return {"shots": 0, "complete": False}
    scenes = data.get("scenes") or ([data] if "shots" in data else [])
    shots = [s for sc in scenes for s in (sc.get("shots") or [])]
    missing = {f for s in shots for f in REQUIRED if f not in s}
    covered = {s.get("source_beat_id") for s in shots}
    expected = {b for b, _ in BEATS}
    return {"shots": len(shots),
            "complete": len(shots) == 5 and not missing and expected <= covered}


def run(client, model, schema, system, reasoning, label, out_dir):
    params = {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": USER}],
        "temperature": 0.2,
        "max_tokens": 6000,
        "stream": True,
        "stream_options": {"include_usage": True},
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "shot_plan", "strict": True, "schema": schema}},
    }
    if reasoning is not None:
        params["extra_body"] = {"reasoning_effort": reasoning}

    monitor = WhitespaceRunMonitor(max_run=2000)
    parts, finish = [], None
    aborted = False
    error = None
    started = time.monotonic()
    try:
        stream = client.chat.completions.create(**params)
        for chunk in stream:
            if chunk.choices:
                ch = chunk.choices[0]
                if getattr(ch, "finish_reason", None):
                    finish = ch.finish_reason
                delta = getattr(ch.delta, "content", None)
                if delta:
                    parts.append(delta)
                    if monitor.feed(delta):
                        aborted = True
                        stream.close()
                        break
    except Exception as exc:
        error = str(exc)[:600]
        finish = finish or ("error:" + type(exc).__name__)

    raw = "".join(parts)
    record = {"condition": label, "reasoning_effort": reasoning,
              "schema": "hand_written_null" if schema is BAD_SCHEMA else "pydantic",
              "prompt": "vague" if system is VAGUE else "explicit",
              "aborted_early": aborted, "error": error,
              "elapsed_seconds": round(time.monotonic() - started, 2)}
    record.update(analyze_raw(raw, finish))
    record.update(check(raw))
    (out_dir / (label + ".raw.txt")).write_text(raw, encoding="utf-8")
    (out_dir / (label + ".json")).write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def main():
    p = load_settings().providers[0]
    client = OpenAI(base_url=p.base_url, api_key=p.api_key, timeout=180.0, max_retries=0)
    out_dir = Path("output/mws_isolate") / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir.mkdir(parents=True, exist_ok=True)

    conditions = [
        (REAL_SCHEMA, EXPLICIT, None,   "1_real_explicit_noreasoning"),
        (REAL_SCHEMA, EXPLICIT, "none", "2_real_explicit_reasoning_none"),
        (REAL_SCHEMA, VAGUE,    None,   "3_real_vague_noreasoning"),
        (BAD_SCHEMA,  EXPLICIT, None,   "4_badnull_explicit_noreasoning"),
    ]
    results = []
    for schema, system, reasoning, label in conditions:
        print("-> " + label + " ...", flush=True)
        r = run(client, p.model, schema, system, reasoning, label, out_dir)
        results.append(r)
        print("   пробелов {:.0%}, кадров={}, полный={}, обрыв_рано={}, {}с".format(
            r["whitespace_ratio"], r["shots"], r["complete"],
            r["aborted_early"], r["elapsed_seconds"]))
        if r["error"]:
            print("   ОШИБКА: " + r["error"][:250])

    broken = [r["condition"] for r in results if r["aborted_early"] or r["whitespace_ratio"] > 0.5]
    summary = {"results": results, "broken_conditions": broken,
               "cause_hint": broken[0] if broken else "пробелы не воспроизвелись ни в одном условии"}
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("")
    print("СЛОМАЛОСЬ: " + str(broken or "нигде"))
    print("Журнал: " + str(out_dir))


if __name__ == "__main__":
    main()