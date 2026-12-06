from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

BASE_URL = "http://localhost:11434"
DEFAULT_MODELS = [
    "frob/qwen3.5-instruct:latest",
    "qwen3.5:9b",
    "frob/qwen3.5-instruct:27b",
    "qwen3.8:27b",
    "qwen2.5:14b-instruct",  # текущая резервная модель — контрольная группа
]

NARRATION = [
    {
        "scene_id": "s_001",
        "text": "Это так называемое правило четырех процентов.",
    },
    {
        "scene_id": "s_002",
        "text": (
            "Суть его предельно проста: если ты ежегодно снимаешь с инвестиционного "
            "портфеля четыре процента от его первоначальной стоимости, "
            "скорректировав эту сумму на уровень инфляции,"
        ),
    },
    {
        "scene_id": "s_003",
        "text": "то с очень высокой долей вероятности твоих денег хватит на тридцать лет и даже больше.",
    },
    {
        "scene_id": "s_004",
        "text": "Откуда вообще взялась эта цифра?",
    },
    {
        "scene_id": "s_005",
        "text": (
            "Она основана на многолетних исторических данных доходности акций и облигаций, "
            "так называемом исследовании Тринити."
        ),
    },
]

SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["visual_story_arc", "visual_style_rules", "continuity_motif", "scenes"],
    "properties": {
        "visual_story_arc": {"type": "string"},
        "visual_style_rules": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 5},
        "continuity_motif": {"type": "string"},
        "scenes": {
            "type": "array",
            "minItems": 5,
            "maxItems": 5,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "scene_id", "narration_excerpt", "visual_goal", "visual_type",
                    "composition", "elements", "development_from_previous", "transition_to_next",
                ],
                "properties": {
                    "scene_id": {"type": "string"},
                    "narration_excerpt": {"type": "string"},
                    "visual_goal": {"type": "string"},
                    "visual_type": {
                        "type": "string",
                        "enum": ["stock_video", "stock_photo", "diagram", "chart", "table", "mixed_composition", "typography"],
                    },
                    "composition": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["layout", "background", "focal_point", "depth"],
                        "properties": {
                            "layout": {"type": "string"},
                            "background": {"type": "string"},
                            "focal_point": {"type": "string"},
                            "depth": {"type": "string"},
                        },
                    },
                    "elements": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 7,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["element_id", "kind", "content", "purpose", "entrance_order", "motion"],
                            "properties": {
                                "element_id": {"type": "string"},
                                "kind": {
                                    "type": "string",
                                    "enum": ["photo", "video", "title", "label", "number", "shape", "arrow", "chart", "table", "highlight", "icon", "line", "background"],
                                },
                                "content": {"type": "string"},
                                "purpose": {"type": "string"},
                                "entrance_order": {"type": "integer", "minimum": 1, "maximum": 7},
                                "motion": {"type": "string"},
                            },
                        },
                    },
                    "development_from_previous": {"type": "string"},
                    "transition_to_next": {"type": "string"},
                },
            },
        },
    },
}

SYSTEM_PROMPT = """Ты — опытный режиссёр документальных и научно-популярных видеороликов.
Твоя задача — не подобрать отдельную картинку к каждой фразе, а спроектировать единый
последовательный визуальный рассказ, в котором каждая следующая сцена развивает предыдущую.

КРИТИЧЕСКИЕ ПРАВИЛА:
1. Дикторский текст уже написан. Не переписывай его, не сокращай и не добавляй слова.
2. narration_excerpt должен дословно и полностью совпадать с текстом соответствующей сцены.
3. Не выдумывай числовые данные, значения доходности, графики измерений, факты и источники.
   Визуально можно показать сам принцип, но условные данные нельзя выдавать за реальные.
4. Не делай пять одинаковых карточек. Выбирай тип визуала по смыслу: stock video/photo,
   диаграмма, таблица, схема, многослойная композиция или типографика.
5. Не используй стоковую фотографию как замену объясняющей схеме, когда речь описывает механизм.
6. Для каждого элемента композиции укажи функцию: зачем он находится в кадре и что объясняет.
7. Опиши порядок появления элементов и движение. Анимация должна помогать пониманию,
   а не быть декоративной.
8. Сохраняй единый визуальный мотив на протяжении фрагмента, но развивай его, а не копируй
   одну и ту же композицию.
9. Для таблиц и диаграмм указывай только то, что подтверждено дикторским текстом.
10. Верни только JSON, соответствующий переданной JSON Schema. Никакого Markdown.

Нужно спроектировать именно режиссёрскую постановку: композицию, визуальные слои,
отношения между объектами, последовательность раскрытия и переходы между сценами."""

USER_PROMPT = (
    "Создай единый визуальный рассказ для пяти последовательных сцен. "
    "Не рассматривай их как независимые иллюстрации. В начале введи визуальную метафору "
    "инвестиционного портфеля, затем постепенно преврати её в наглядное объяснение правила, "
    "после этого покажи временной горизонт и вопрос о происхождении метода. "
    "К финалу зритель должен увидеть связь между портфелем, ежегодным изъятием и исторической "
    "основой метода. Не добавляй неподтверждённые значения или вымышленные числа.\n\n"
    "Исходная речь (сохрани каждый фрагмент дословно):\n"
    + json.dumps(NARRATION, ensure_ascii=False, indent=2)
)


def safe_name(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", model).strip("_")


def request_model(model: str, timeout: int) -> tuple[dict[str, Any], str]:
    url = f"{BASE_URL}/v1/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_PROMPT},
        ],
        "temperature": 0.2,
        "top_p": 0.85,
        "seed": 20261118,
        "max_tokens": 3600,
        "stream": False,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "visual_story_benchmark", "strict": True, "schema": SCHEMA},
        },
    }
    start = time.perf_counter()
    response = requests.post(url, json=payload, timeout=(15, timeout))
    elapsed = time.perf_counter() - start
    if response.status_code >= 400:
        # Match the production router's compatibility fallback for providers
        # that do not implement JSON Schema but do implement JSON mode.
        detail = response.text[:1200]
        if response.status_code == 400 and any(
            marker in detail.lower()
            for marker in ("response_format", "json_schema", "unsupported", "not support", "invalid schema")
        ):
            payload["response_format"] = {"type": "json_object"}
            start = time.perf_counter()
            response = requests.post(url, json=payload, timeout=(15, timeout))
            elapsed = time.perf_counter() - start
            mode = "json_object_fallback"
        else:
            response.raise_for_status()
            mode = "json_schema"
    else:
        mode = "json_schema"

    response.raise_for_status()
    body = response.json()
    choices = body.get("choices") or []
    if not choices:
        raise RuntimeError(f"Ollama вернула ответ без choices: {json.dumps(body, ensure_ascii=False)[:1200]}")
    content = choices[0].get("message", {}).get("content") or ""
    if not content.strip():
        raise RuntimeError("Ollama вернула пустой message.content")
    return {
        "model": model,
        "elapsed_seconds": round(elapsed, 2),
        "format_mode": mode,
        "usage": body.get("usage", {}),
        "ollama_created": body.get("created"),
        "content": content,
    }, mode


def validate_result(content: str) -> dict[str, Any]:
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Ответ не является чистым JSON: {exc}") from exc

    required_top = {"visual_story_arc", "visual_style_rules", "continuity_motif", "scenes"}
    missing_top = required_top - set(data)
    if missing_top:
        raise ValueError(f"Нет обязательных полей верхнего уровня: {sorted(missing_top)}")

    if not isinstance(data["visual_story_arc"], str) or not data["visual_story_arc"].strip():
        raise ValueError("visual_story_arc должен быть непустой строкой")
    if not isinstance(data["continuity_motif"], str) or not data["continuity_motif"].strip():
        raise ValueError("continuity_motif должен быть непустой строкой")
    rules = data["visual_style_rules"]
    if not isinstance(rules, list) or not 3 <= len(rules) <= 5 or not all(isinstance(x, str) and x.strip() for x in rules):
        raise ValueError("visual_style_rules должен содержать 3–5 непустых правил")

    scenes = data.get("scenes")
    if not isinstance(scenes, list) or len(scenes) != len(NARRATION):
        raise ValueError(f"Ожидалось ровно {len(NARRATION)} сцен, получено: {len(scenes) if isinstance(scenes, list) else type(scenes).__name__}")

    expected_by_id = {item["scene_id"]: item["text"] for item in NARRATION}
    received_ids = [scene.get("scene_id") for scene in scenes]
    if received_ids != list(expected_by_id):
        raise ValueError(f"Нарушены идентификаторы/порядок сцен: {received_ids}")
    visual_types = {"stock_video", "stock_photo", "diagram", "chart", "table", "mixed_composition", "typography"}
    element_kinds = {"photo", "video", "title", "label", "number", "shape", "arrow", "chart", "table", "highlight", "icon", "line", "background"}

    for scene in scenes:
        scene_id = scene["scene_id"]
        if scene.get("narration_excerpt") != expected_by_id[scene_id]:
            raise ValueError(f"{scene_id}: narration_excerpt не совпадает дословно с исходной речью")
        if scene.get("visual_type") not in visual_types:
            raise ValueError(f"{scene_id}: неизвестный visual_type={scene.get('visual_type')!r}")
        if not str(scene.get("visual_goal", "")).strip():
            raise ValueError(f"{scene_id}: visual_goal пуст")
        composition = scene.get("composition")
        if not isinstance(composition, dict) or any(not str(composition.get(k, "")).strip() for k in ("layout", "background", "focal_point", "depth")):
            raise ValueError(f"{scene_id}: composition неполная")
        elements = scene.get("elements")
        if not isinstance(elements, list) or not 2 <= len(elements) <= 7:
            raise ValueError(f"{scene_id}: требуется от 2 до 7 элементов композиции")
        orders = []
        ids = []
        for element in elements:
            if element.get("kind") not in element_kinds:
                raise ValueError(f"{scene_id}: неизвестный kind элемента {element.get('kind')!r}")
            for field in ("element_id", "content", "purpose", "motion"):
                if not str(element.get(field, "")).strip():
                    raise ValueError(f"{scene_id}: у элемента пустое поле {field}")
            order = element.get("entrance_order")
            if not isinstance(order, int) or not 1 <= order <= 7:
                raise ValueError(f"{scene_id}: неверный entrance_order")
            orders.append(order)
            ids.append(element["element_id"])
        if len(ids) != len(set(ids)):
            raise ValueError(f"{scene_id}: повторяются element_id")
        if sorted(orders) != orders:
            raise ValueError(f"{scene_id}: элементы не упорядочены по entrance_order")
        for field in ("development_from_previous", "transition_to_next"):
            if not str(scene.get(field, "")).strip():
                raise ValueError(f"{scene_id}: пустое поле {field}")
    return data


def show_model(model: str) -> str:
    try:
        result = subprocess.run(
            ["ollama", "show", model], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        if result.returncode == 0:
            return (result.stdout or "").strip()
        return (result.stderr or result.stdout or f"ollama show exit={result.returncode}").strip()
    except Exception as exc:
        return f"Не удалось получить метаданные: {type(exc).__name__}: {exc}"


def unload_model(model: str) -> str:
    try:
        result = subprocess.run(
            ["ollama", "stop", model], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        return (result.stdout or result.stderr or f"ollama stop exit={result.returncode}").strip()
    except Exception as exc:  # unload is best-effort; benchmark result remains valid
        return f"Не удалось выполнить ollama stop: {type(exc).__name__}: {exc}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Сравнительный тест локальных LLM для режиссуры KadrFarm")
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS, help="Список установленных моделей Ollama")
    parser.add_argument("--timeout", type=int, default=2400, help="Тайм-аут одного запроса в секундах (по умолчанию 2400)")
    parser.add_argument("--keep-loaded", action="store_true", help="Не выгружать модель после теста")
    parser.add_argument("--output", type=Path, default=Path("output/model_benchmark_2026-11-18"))
    args = parser.parse_args()

    args.output.mkdir(parents=True, exist_ok=True)
    health = requests.get(f"{BASE_URL}/api/tags", timeout=10)
    health.raise_for_status()
    installed = {item.get("name") for item in health.json().get("models", [])}

    results: list[dict[str, Any]] = []
    total = len(args.models)
    for index, model in enumerate(args.models, 1):
        print(f"\n[{index}/{total}] Модель: {model}", flush=True)
        if model not in installed:
            alt = model + ":latest" if ":" not in model else None
            if not alt or alt not in installed:
                print("  Пропуск: точное имя модели не найдено в /api/tags", flush=True)
                results.append({"model": model, "status": "not_installed"})
                continue
            model = alt

        started = datetime.now(timezone.utc).isoformat()
        model_info = show_model(model)
        info_path = args.output / f"{safe_name(model)}.model-info.txt"
        info_path.write_text(model_info + "\n", encoding="utf-8")
        print("  Метаданные модели сохранены (семейство/параметры/квантизация, если указаны).", flush=True)
        try:
            result, mode = request_model(model, args.timeout)
            data = validate_result(result["content"])
            result["status"] = "passed"
            result["model_info_file"] = str(info_path)
            result["validation"] = {
                "json_valid": True,
                "exact_narration_coverage": True,
                "scene_order_valid": True,
                "element_structure_valid": True,
            }
            result["visual_summary"] = {
                "visual_story_arc": data["visual_story_arc"],
                "continuity_motif": data["continuity_motif"],
                "visual_types": [scene["visual_type"] for scene in data["scenes"]],
                "elements_per_scene": [len(scene["elements"]) for scene in data["scenes"]],
            }
            print(f"  Успех: {result['elapsed_seconds']} сек.; режим={mode}; JSON/речь/структура прошли проверки", flush=True)
        except Exception as exc:
            result = {
                "model": model,
                "status": "failed",
                "error": f"{type(exc).__name__}: {exc}",
                "started_at": started,
                "model_info_file": str(info_path),
            }
            print(f"  Ошибка: {result['error']}", flush=True)
        finally:
            if not args.keep_loaded:
                print("  Выгрузка модели из памяти...", flush=True)
                print("  " + unload_model(model), flush=True)

        # Raw output and metrics are saved after every model. Ctrl+C won't erase
        # completed model results.
        if "content" in result:
            raw_path = args.output / f"{safe_name(model)}.json"
            raw_path.write_text(result["content"], encoding="utf-8")
            result["raw_output_file"] = str(raw_path)
        results.append(result)
        summary_path = args.output / "summary.json"
        summary_path.write_text(
            json.dumps({"created_at": datetime.now(timezone.utc).isoformat(), "results": results}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    print("\n=== СВОДКА ===", flush=True)
    for result in results:
        print(
            f"{result['model']}: {result['status']}"
            + (f", {result.get('elapsed_seconds')} сек." if result.get("elapsed_seconds") else "")
            + (f", format={result.get('format_mode')}" if result.get("format_mode") else "")
            + (f", error={result.get('error')}" if result.get("error") else ""),
            flush=True,
        )
    print(f"\nПодробные ответы и сводка: {args.output.resolve()}", flush=True)
    return 0 if all(row.get("status") == "passed" for row in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
