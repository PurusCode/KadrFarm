from __future__ import annotations

import hashlib
import json
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from kadr_farm.visual_story_contract_v2 import SceneCompositionPlan
from kadr_farm.visual_story_speech_adapter_v2 import (
    SpeechAdapterError,
    build_speech_blueprint,
    synthesize_speech_alignment_manifest,
)


def _scene_plan(text: str, phrases: list[str]) -> SceneCompositionPlan:
    shots = []
    for index, phrase in enumerate(phrases, start=1):
        start = text.index(phrase)
        end = start + len(phrase)
        shots.append({
            "shot_id": f"shot_{index:03d}",
            "editorial_purpose": f"Показать смысловой фрагмент номер {index}",
            "visual_summary": f"Композиция раскрывает визуальный смысл фрагмента {index} последовательно",
            "speech_anchors": [{
                "anchor_id": f"anchor_{index:03d}",
                "source_scene_id": "s_001",
                "char_start": start,
                "char_end": end,
                "text_excerpt": text[start:end],
                "role": "opening" if index == 1 else "illustration",
            }],
            "composition": {
                "layout_intent": "Минималистичная композиция с одним крупным заголовком",
                "objects": [{
                    "object_id": f"headline_{index:03d}",
                    "kind": "text",
                    "role": "typography",
                    "layer": {"region": "center", "anchor": "center", "size": "large"},
                    "content": {
                        "text": "Проверяем ответ",
                        "semantic_role": "headline",
                        "hierarchy": "primary",
                    },
                }],
            },
        })
    return SceneCompositionPlan.model_validate({
        "scene_id": "s_001",
        "source_text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "scene_purpose": "Сцена последовательно раскрывает тезис и его пояснение.",
        "shots": shots,
    })


def _storyboard(text: str) -> dict:
    return {"title": "Проверка", "scenes": [{"id": "s_001", "voice_text": text}]}


def test_blueprint_partitions_text_at_anchor_starts_and_allocates_shots_in_order():
    text = "Первое предложение.  Второе предложение, которое завершает мысль."
    plans = [_scene_plan(text, ["Первое предложение.", "Второе предложение"])]
    blueprint = build_speech_blueprint(_storyboard(text), plans)

    assert len(blueprint.segments) == 2
    assert blueprint.segments[0].text == text[:text.index("Второе предложение")]
    assert blueprint.segments[1].text == text[text.index("Второе предложение"):]
    assert [item.shot_id for item in blueprint.shot_allocations] == ["shot_001", "shot_002"]
    assert [item.unit_ids[0] for item in blueprint.shot_allocations] == [
        blueprint.segments[0].unit_id,
        blueprint.segments[1].unit_id,
    ]
    assert blueprint.anchor_to_unit["anchor_001"] == blueprint.segments[0].unit_id
    assert blueprint.anchor_to_unit["anchor_002"] == blueprint.segments[1].unit_id


def test_blueprint_preserves_leading_spoken_prelude_as_separate_measured_unit():
    text = "Сначала короткое вступление. Затем главный тезис."
    plans = [_scene_plan(text, ["Затем главный тезис."])]
    blueprint = build_speech_blueprint(_storyboard(text), plans)

    assert len(blueprint.segments) == 2
    assert blueprint.segments[0].segment_kind == "speech"
    assert blueprint.segments[0].anchor_id is None
    assert blueprint.segments[0].text == "Сначала короткое вступление. "
    assert blueprint.segments[1].anchor_id == "anchor_001"


def test_blueprint_folds_only_leading_whitespace_into_first_anchor_unit():
    text = "   Первый тезис. Второй тезис."
    plans = [_scene_plan(text, ["Первый тезис.", "Второй тезис."])]
    blueprint = build_speech_blueprint(_storyboard(text), plans)
    first = blueprint.segments[0]

    assert first.char_start == 0
    assert first.text.startswith("   ")
    assert first.text[3:].startswith("Первый тезис.")
    assert first.anchor_id == "anchor_001"


def test_blueprint_rejects_non_monotonic_shot_anchor_order():
    text = "Первый тезис. Второй тезис. Третий тезис."
    plan = _scene_plan(text, ["Первый тезис.", "Второй тезис."])
    first, second = plan.shots
    # Put the later source anchor in the first shot and the earlier source
    # anchor in the second shot. Source order now returns to an earlier shot.
    first_anchor = first.speech_anchors[0].model_copy(update={
        "char_start": text.index("Второй тезис."),
        "char_end": text.index("Второй тезис.") + len("Второй тезис."),
        "text_excerpt": "Второй тезис.",
    })
    second_anchor = second.speech_anchors[0].model_copy(update={
        "char_start": text.index("Первый тезис."),
        "char_end": text.index("Первый тезис.") + len("Первый тезис."),
        "text_excerpt": "Первый тезис.",
    })
    first = first.model_copy(update={"speech_anchors": [first_anchor]})
    second = second.model_copy(update={"speech_anchors": [second_anchor]})
    changed_plan = plan.model_copy(update={"shots": [first, second]})
    with pytest.raises(SpeechAdapterError, match="return to an earlier shot"):
        build_speech_blueprint(_storyboard(text), [changed_plan])


def test_synthesize_speech_alignment_manifest_writes_measured_wavs_and_hashes(tmp_path, monkeypatch):
    import kadr_farm.kokoro_engine as kokoro_engine

    text = "   Первый тезис. Второй тезис завершает мысль."
    plans = [_scene_plan(text, ["Первый тезис.", "Второй тезис"])]

    def fake_synthesize(_settings, prepared, out_dir: Path, speed: float):
        rows = []
        out_dir.mkdir(parents=True, exist_ok=True)
        for block_id, _meta, _source, _normalized in prepared:
            path = out_dir / f"{block_id}.wav"
            with wave.open(str(path), "wb") as writer:
                writer.setnchannels(1)
                writer.setsampwidth(2)
                writer.setframerate(24000)
                writer.writeframes(b"\x01\x00" * 2400)
            rows.append({"id": block_id, "file": path.name})
        return {"status": "complete", "blocks": rows}

    monkeypatch.setattr(kokoro_engine, "synthesize_kokoro", fake_synthesize)
    settings = SimpleNamespace(tts_speed=0.9)
    manifest, blueprint = synthesize_speech_alignment_manifest(
        settings=settings,
        storyboard=_storyboard(text),
        scene_plans=plans,
        output_dir=tmp_path / "audio",
    )

    assert len(manifest.units) == len(blueprint.segments)
    assert len(manifest.anchor_alignments) == 2
    assert all(item.method == "unit_start" and item.offset_sec == 0 for item in manifest.anchor_alignments)
    for unit in manifest.units:
        wav_path = Path(unit.wav_path)
        assert wav_path.is_file()
        assert hashlib.sha256(wav_path.read_bytes()).hexdigest() == unit.sha256
        with wave.open(str(wav_path), "rb") as reader:
            assert reader.getframerate() == 24000
            assert reader.getnframes() > 2400
    saved = json.loads((tmp_path / "audio" / "speech_alignment_manifest.json").read_text(encoding="utf-8"))
    assert saved["storyboard_sha256"] == manifest.storyboard_sha256
