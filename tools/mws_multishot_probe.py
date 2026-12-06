"""Проверка: выдаст ли модель 5 кадров подряд со всеми полями.
Идёт через настоящую рабочую программу, поэтому проверяет все патчи сразу.
Запуск из корня:  python tools\\mws_multishot_probe.py"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pydantic import BaseModel

from kadr_farm.config import load_settings
from kadr_farm.llm_structured import StructuredLLMRouter

BEATS = [
    ("b01", "Первая ошибка — верить уверенному тону."),
    ("b02", "Вторая — давление формата."),
    ("b03", "Третья — путать источник и пересказ."),
    ("b04", "Четвёртая — принимать дату за истину."),
    ("b05", "Пятая — считать длинный ответ точным."),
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


SYSTEM = (
    "Ты монтажёр-режиссёр. Для сцены s_013 верни РОВНО 5 кадров (shots) — "
    "по одному на каждый source_beat, в том же порядке. "
    "spoken_text копируй дословно. shot_id делай вида b01_s01, b02_s01 и так далее. "
    "Заполни ВСЕ обязательные поля каждого кадра. Верни только JSON."
)
USER = json.dumps(
    {"scene_id": "s_013",
     "source_beats": [{"source_beat_id": bid, "spoken_text": text} for bid, text in BEATS]},
    ensure_ascii=False)


def make_settings(model):
    base = load_settings().providers[0]
    provider = SimpleNamespace(
        name="probe", model=model, base_url=base.base_url, api_key=base.api_key,
        timeout_seconds=getattr(base, "timeout_seconds", 120.0))
    return SimpleNamespace(providers=[provider])


def run(model, mode, label, out_dir):
    os.environ["KADR_LLM_JSON_MODE"] = mode
    started = time.monotonic()
    record = {"condition": label, "model": model, "json_mode": mode}
    try:
        router = StructuredLLMRouter(make_settings(model))
        plan = router.complete(ShotPlan, SYSTEM, USER, temperature=0.2, max_tokens=6000)
        shots = [s for scene in plan.scenes for s in scene.shots]
        expected = [bid for bid, _ in BEATS]
        got = [s.source_beat_id for s in shots]
        texts = {bid: text for bid, text in BEATS}
        wrong_text = [s.source_beat_id for s in shots
                      if texts.get(s.source_beat_id, "").strip() != s.spoken_text.strip()]
        record.update({
            "ok": True,
            "shots": len(shots),
            "beats_expected": len(expected),
            "beats_covered": len(set(got) & set(expected)),
            "missing_beats": sorted(set(expected) - set(got)),
            "wrong_spoken_text": wrong_text,
            "complete": len(shots) == 5 and not (set(expected) - set(got)) and not wrong_text,
        })
        (out_dir / (label + ".plan.json")).write_text(
            plan.model_dump_json(indent=2), encoding="utf-8")
    except Exception as exc:
        record.update({"ok": False, "complete": False, "error": str(exc)[:1200]})
    record["elapsed_seconds"] = round(time.monotonic() - started, 2)
    (out_dir / (label + ".json")).write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def main():
    primary = load_settings().providers[0].model
    alt = sys.argv[1] if len(sys.argv) > 1 else "video-farm-gpt-oss-120b-test"
    out_dir = Path("output/mws_multishot") / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir.mkdir(parents=True, exist_ok=True)

    conditions = [
        (primary, "object", "A_gemma_object_5shots"),
        (primary, "schema", "B_gemma_schema_5shots"),
        (alt,     "schema", "C_alt_schema_5shots"),
    ]
    results = []
    for model, mode, label in conditions:
        print("-> " + label + " ...", flush=True)
        r = run(model, mode, label, out_dir)
        results.append(r)
        if r["ok"]:
            print("   кадров {}/{}, покрыто фраз {}, текст искажён у {}, полный={}, {}с".format(
                r["shots"], r["beats_expected"], r["beats_covered"],
                r["wrong_spoken_text"] or "нет", r["complete"], r["elapsed_seconds"]))
        else:
            print("   НЕ УДАЛОСЬ за {}с: {}".format(r["elapsed_seconds"], r["error"][:300]))

    winners = [r["condition"] for r in results if r.get("complete")]
    summary = {"results": results, "winners": winners,
               "recommendation": winners[0] if winners else "ни одно условие не дало 5 полных кадров"}
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("")
    print("ИТОГ: " + str(summary["recommendation"]))
    print("Журнал: " + str(out_dir))


if __name__ == "__main__":
    main()