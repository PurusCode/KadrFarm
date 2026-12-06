"""Какой способ передачи схемы надёжнее: 3 способа по 5 попыток.
Запуск из корня:  python tools\\mws_transport_trials.py"""
from __future__ import annotations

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
TRIALS = 5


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


TASK = (
    "Ты монтажёр-режиссёр. Для сцены s_013 верни РОВНО 5 кадров (shots) — "
    "по одному на каждый source_beat, в том же порядке. "
    "spoken_text копируй дословно. shot_id делай вида b01_s01, b02_s01 и так далее. "
    "Заполни ВСЕ обязательные поля каждого кадра. Верни только JSON."
)
USER = json.dumps(
    {"scene_id": "s_013",
     "source_beats": [{"source_beat_id": b, "spoken_text": t} for b, t in BEATS]},
    ensure_ascii=False)
SCHEMA = _schema_for_provider(ShotPlan)
SCHEMA_TEXT = json.dumps(SCHEMA, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
WITH_SCHEMA = TASK + "\n\nОБЯЗАТЕЛЬНАЯ СХЕМА ОТВЕТА:\n" + SCHEMA_TEXT


def check(raw):
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    try:
        data = json.loads(text)
    except Exception:
        return {"shots": 0, "complete": False}
    scenes = data.get("scenes") or ([data] if "shots" in data else [])
    shots = [s for sc in scenes for s in (sc.get("shots") or [])]
    missing = {f for s in shots for f in REQUIRED if f not in s}
    covered = {s.get("source_beat_id") for s in shots}
    expected = {b for b, _ in BEATS}
    texts = {b: t for b, t in BEATS}
    wrong = [s.get("source_beat_id") for s in shots
             if texts.get(s.get("source_beat_id"), "").strip() != str(s.get("spoken_text", "")).strip()]
    return {"shots": len(shots),
            "complete": len(shots) == 5 and not missing and expected <= covered and not wrong}


def one_trial(client, model, transport, index, out_dir):
    params = {
        "model": model,
        "messages": [
            {"role": "system", "content": TASK if transport == "strict" else WITH_SCHEMA},
            {"role": "user", "content": USER}],
        "temperature": 0.2,
        "max_tokens": 6000,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if transport == "strict":
        params["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "shot_plan", "strict": True, "schema": SCHEMA}}
    elif transport == "object":
        params["response_format"] = {"type": "json_object"}
    # prompt_only: response_format не отправляем вообще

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
        error = str(exc)[:400]
        finish = finish or ("error:" + type(exc).__name__)

    raw = "".join(parts)
    record = {"transport": transport, "trial": index, "aborted_early": aborted,
              "error": error, "elapsed_seconds": round(time.monotonic() - started, 2)}
    record.update(analyze_raw(raw, finish))
    record.update(check(raw))
    label = f"{transport}_{index}"
    (out_dir / (label + ".raw.txt")).write_text(raw, encoding="utf-8")
    (out_dir / (label + ".json")).write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def main():
    p = load_settings().providers[0]
    client = OpenAI(base_url=p.base_url, api_key=p.api_key, timeout=180.0, max_retries=0)
    out_dir = Path("output/mws_trials") / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir.mkdir(parents=True, exist_ok=True)

    summary = {}
    for transport in ("strict", "object", "prompt_only"):
        print("=== способ:", transport, flush=True)
        rows = []
        for i in range(1, TRIALS + 1):
            r = one_trial(client, p.model, transport, i, out_dir)
            rows.append(r)
            print("   попытка {}: пробелов {:.0%}, кадров {}, полный {}, обрыв {}".format(
                i, r["whitespace_ratio"], r["shots"], r["complete"], r["aborted_early"]))
        complete = sum(1 for r in rows if r["complete"])
        aborts = sum(1 for r in rows if r["aborted_early"])
        avg_ws = sum(r["whitespace_ratio"] for r in rows) / len(rows)
        summary[transport] = {"complete": complete, "trials": TRIALS,
                              "aborts": aborts, "avg_whitespace": round(avg_ws, 3),
                              "results": rows}
        print("   ИТОГ: полных {}/{}, срывов {}, средних пробелов {:.0%}".format(
            complete, TRIALS, aborts, avg_ws))

    best = max(summary, key=lambda k: (summary[k]["complete"], -summary[k]["aborts"]))
    report = {"model": p.model, "trials_per_transport": TRIALS,
              "summary": {k: {kk: vv for kk, vv in v.items() if kk != "results"}
                          for k, v in summary.items()},
              "recommended_transport": best, "details": summary}
    (out_dir / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("")
    print("РЕКОМЕНДАЦИЯ: " + best + " (полных {}/{})".format(
        summary[best]["complete"], TRIALS))
    print("Журнал: " + str(out_dir))


if __name__ == "__main__":
    main()