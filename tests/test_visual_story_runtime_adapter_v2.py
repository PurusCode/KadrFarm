from __future__ import annotations

import hashlib
import json

import pytest
from pydantic import ValidationError

from kadr_farm.visual_capability_registry_v2 import PROFESSIONAL_RENDERER_ID
from kadr_farm.visual_story_contract_v2 import (
    ExecutionOutputSpec,
    SceneCompositionPlan,
    VisualStoryPlan,
)
from kadr_farm.visual_story_execution_plan_compiler_v2 import (
    compile_visual_story_to_execution_plan,
)
from kadr_farm.visual_story_runtime_adapter_v2 import (
    AnchorAlignment,
    MeasuredSpeechUnit,
    ResolvedReferenceValue,
    RuntimeAdapterError,
    SpeechAlignmentManifest,
    ShotSpeechAllocation,
    adapt_authoring_bundle_to_runtime,
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _bundle(text: str = "Нейросеть может ошибаться даже уверенно.", *, objects=None, events=None, asset_provider_allowlist=()):
    storyboard = {"title": "Проверяем уверенный ответ", "scenes": [{"id": "s_001", "voice_text": text}]}
    canonical = json.dumps(storyboard, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    global_plan = VisualStoryPlan.model_validate({
        "plan_id": "global_main",
        "title": "Проверяем уверенный ответ",
        "storyboard_sha256": _sha(canonical),
        "visual_thesis": "Уверенный тон не доказывает достоверность.",
        "arc_summary": "Сначала показываем впечатление уверенности, затем переходим к проверке.",
        "style": {
            "visual_language": "editorial minimalism",
            "palette": ["#5E7CE2", "#18A999", "#F1A35B"],
            "typography": "editorial_sans",
            "contrast": "high",
            "texture": "clean",
        },
        "scenes": [{
            "scene_id": "s_001",
            "narrative_role": "hook",
            "visual_purpose": "Показать уверенную подачу ответа.",
            "visual_strategy": "Сопоставить интерфейс и последующую проверку.",
            "relation_to_previous": {"kind": "introduces", "reason": "Начало визуальной истории."},
        }],
    })
    if objects is None:
        objects = [{
            "object_id": "headline",
            "kind": "text",
            "role": "typography",
            "layer": {"region": "center", "anchor": "center", "size": "large"},
            "content": {"text": "Уверенный ответ", "semantic_role": "headline", "hierarchy": "primary"},
        }]
    scene_plan = SceneCompositionPlan.model_validate({
        "scene_id": "s_001",
        "source_text_sha256": _sha(text),
        "scene_purpose": "Показать необходимость проверки уверенного ответа.",
        "shots": [{
            "shot_id": "shot_001",
            "editorial_purpose": "Открыть тему уверенной подачи.",
            "visual_summary": "Крупный заголовок интерфейса.",
            "speech_anchors": [{
                "anchor_id": "anchor_001",
                "source_scene_id": "s_001",
                "char_start": 0,
                "char_end": len(text),
                "text_excerpt": text,
                "role": "opening",
            }],
            "composition": {
                "layout_intent": "Крупный заголовок размещён по центру кадра.",
                "objects": objects,
            },
            "events": events or [],
        }],
    })
    output = ExecutionOutputSpec(width=1920, height=1080, fps=25)
    compiled = compile_visual_story_to_execution_plan(
        storyboard=storyboard,
        global_plan=global_plan,
        scene_plans=[scene_plan],
        run_id="run_001",
        renderer_id=PROFESSIONAL_RENDERER_ID,
        output_spec=output,
        asset_provider_allowlist=asset_provider_allowlist,
    )
    speech_manifest = SpeechAlignmentManifest(
        storyboard_sha256=_sha(canonical),
        units=[MeasuredSpeechUnit(
            scene_id="s_001",
            unit_id="u_001",
            char_start=0,
            char_end=len(text),
            text=text,
            wav_path="data/audio/test/u_001.wav",
            sha256="a" * 64,
            duration_sec=2.4,
        )],
        anchor_alignments=[AnchorAlignment(
            anchor_id="anchor_001",
            unit_id="u_001",
            offset_sec=0,
            method="unit_start",
        )],
        shot_allocations=[ShotSpeechAllocation(scene_id="s_001", shot_id="shot_001", unit_ids=["u_001"])],
    )
    return storyboard, global_plan, [scene_plan], compiled.execution_plan, speech_manifest


def _adapt(bundle, **kwargs):
    storyboard, global_plan, scene_plans, execution_plan, manifest = bundle
    options = {
        "storyboard": storyboard,
        "global_plan": global_plan,
        "scene_plans": scene_plans,
        "execution_plan": execution_plan,
        "speech_manifest": manifest,
    }
    options.update(kwargs)
    return adapt_authoring_bundle_to_runtime(**options)


def test_minimal_authoring_bundle_adapts_to_runtime_deterministically():
    bundle = _bundle()
    assert bundle[3].status == "ready", bundle[3].diagnostics
    first = _adapt(bundle)
    second = _adapt(bundle)

    assert first.status == "ready"
    assert first.runtime_plan.title == "Проверяем уверенный ответ"
    assert first.runtime_plan.width == 1920
    assert len(first.runtime_plan.speech_units) == 1
    assert len(first.runtime_plan.shots) == 1
    assert first.runtime_plan.shots[0].speech_unit_ids == ["u_001"]
    assert first.runtime_plan.shots[0].objects[0].content["text"] == "Уверенный ответ"
    assert first.runtime_plan.model_dump(mode="json") == second.runtime_plan.model_dump(mode="json")
    assert first.runtime_plan_sha256 == second.runtime_plan_sha256


def test_adapter_requires_exact_alignment_for_every_authoring_anchor():
    bundle = list(_bundle())
    bundle[4] = bundle[4].model_copy(update={"anchor_alignments": []})
    with pytest.raises(RuntimeAdapterError, match="anchor alignment coverage mismatch"):
        _adapt(tuple(bundle))


def test_adapter_rejects_speech_unit_gaps_instead_of_estimating_offsets():
    bundle = list(_bundle())
    manifest = bundle[4]
    broken = manifest.units[0].model_copy(update={"char_start": 1, "char_end": len(manifest.units[0].text) + 1})
    bundle[4] = manifest.model_copy(update={"units": [broken]})
    with pytest.raises(RuntimeAdapterError, match="does not match exact source text"):
        _adapt(tuple(bundle))


def test_unit_start_alignment_rejects_non_whitespace_prefix_before_anchor():
    text = "! Нейросеть может ошибаться даже уверенно."
    bundle = list(_bundle(text))
    anchor = bundle[2][0].shots[0].speech_anchors[0]
    # A punctuation prefix would be synthesized before the aligned anchor,
    # so offset=0 would be false. Unit-start alignment must reject it.
    changed_anchor = anchor.model_copy(update={"char_start": 2, "char_end": len(text), "text_excerpt": text[2:]})
    changed_shot = bundle[2][0].shots[0].model_copy(update={"speech_anchors": [changed_anchor]})
    changed_plan = bundle[2][0].model_copy(update={"shots": [changed_shot]})
    bundle[2] = [changed_plan]
    compiled = compile_visual_story_to_execution_plan(
        storyboard=bundle[0],
        global_plan=bundle[1],
        scene_plans=bundle[2],
        run_id="run_001",
        renderer_id=PROFESSIONAL_RENDERER_ID,
        output_spec=ExecutionOutputSpec(width=1920, height=1080, fps=25),
    )
    bundle[3] = compiled.execution_plan
    with pytest.raises(RuntimeAdapterError, match="unit_start alignment.*whitespace only"):
        _adapt(tuple(bundle))


def test_unit_start_alignment_allows_only_leading_whitespace_before_anchor():
    text = "   Нейросеть может ошибаться даже уверенно."
    bundle = list(_bundle(text))
    anchor = bundle[2][0].shots[0].speech_anchors[0]
    changed_anchor = anchor.model_copy(update={
        "char_start": 3,
        "char_end": len(text),
        "text_excerpt": text[3:],
    })
    changed_shot = bundle[2][0].shots[0].model_copy(update={"speech_anchors": [changed_anchor]})
    changed_plan = bundle[2][0].model_copy(update={"shots": [changed_shot]})
    bundle[2] = [changed_plan]
    compiled = compile_visual_story_to_execution_plan(
        storyboard=bundle[0],
        global_plan=bundle[1],
        scene_plans=bundle[2],
        run_id="run_001",
        renderer_id=PROFESSIONAL_RENDERER_ID,
        output_spec=ExecutionOutputSpec(width=1920, height=1080, fps=25),
    )
    bundle[3] = compiled.execution_plan
    result = _adapt(tuple(bundle))
    assert result.status == "ready"
    assert result.runtime_plan.shots[0].speech_unit_ids == ["u_001"]


def test_forced_alignment_requires_reviewed_high_confidence_evidence():
    with pytest.raises(ValidationError, match="confidence >= 0.85"):
        AnchorAlignment(anchor_id="anchor_001", unit_id="u_001", offset_sec=0.1, method="forced_aligner", confidence=0.7, reviewed=True)
    with pytest.raises(ValidationError, match="must be reviewed"):
        AnchorAlignment(anchor_id="anchor_001", unit_id="u_001", offset_sec=0.1, method="forced_aligner", confidence=0.95, reviewed=False)


def test_adapter_preserves_text_emphasis_for_professional_renderer():
    text = "Нейросеть может ошибаться даже уверенно."
    objects = [{
        "object_id": "headline",
        "kind": "text",
        "content": {
            "text": "Уверенный ответ",
            "semantic_role": "headline",
            "emphasis_spans": [{"char_start": 0, "char_end": len("Уверенный"), "text_excerpt": "Уверенный", "emphasis": "bold"}],
        },
    }]
    bundle = _bundle(text, objects=objects)
    result = _adapt(bundle)
    adapted = result.runtime_plan.shots[0].objects[0].content
    assert adapted["emphasis_spans"][0]["text_excerpt"] == "Уверенный"
    from kadr_farm.visual_professional_renderer_v2 import _text_with_emphasis
    rendered = _text_with_emphasis(adapted["text"], adapted["emphasis_spans"])
    assert '<span class="text-emphasis-bold">Уверенный</span>' in rendered
    assert "<script>" not in rendered


def test_adapter_rejects_blocked_compiler_plan():
    bundle = list(_bundle())
    blocked = bundle[3].model_copy(update={"status": "blocked", "render_tasks": []})
    bundle[3] = blocked
    with pytest.raises(RuntimeAdapterError, match="must have status=ready"):
        _adapt(tuple(bundle))


def test_adapter_requires_verified_numeric_reference_for_counter():
    text = "Нейросеть может ошибаться даже уверенно."
    objects = [{
        "object_id": "counter",
        "kind": "counter",
        "content": {"data_mode": "provided", "value_ref": "verified.total", "suffix": "%"},
    }]
    bundle = _bundle(text, objects=objects)
    with pytest.raises(RuntimeAdapterError, match="trusted reference value 'verified.total' is not supplied"):
        _adapt(bundle)
    result = _adapt(bundle, reference_values={"verified.total": {
        "display_value": "72",
        "numeric_value": 72,
        "source_ref": "source:report-1",
        "verified": True,
    }})
    assert result.runtime_plan.shots[0].objects[0].content["value"] == 72.0


def test_cp03_blocks_unsupported_action_before_runtime_adapter():
    text = "Нейросеть может ошибаться даже уверенно."
    objects = [{"object_id": "headline", "kind": "text", "content": {"text": "Уверенный ответ"}}]
    events = [{
        "event_id": "rotate_001",
        "action": "rotate",
        "target": {"object_id": "headline"},
        "trigger": {"kind": "speech_anchor", "anchor_id": "anchor_001"},
        "rotation_intent": "quarter_turn_clockwise",
    }]
    bundle = _bundle(text, objects=objects, events=events)
    assert bundle[3].status == "blocked"
    with pytest.raises(RuntimeAdapterError, match="must have status=ready"):
        _adapt(bundle)


def test_resolved_reference_values_must_be_verified():
    with pytest.raises(ValidationError, match="must be verified"):
        ResolvedReferenceValue(display_value="72", numeric_value=72, source_ref="source:report", verified=False)




def test_adapter_resolves_object_connectors_to_visual_bounds():
    objects = [
        {
            "object_id": "left_node", "kind": "text", "role": "typography",
            "layer": {"region": "left", "anchor": "center", "size": "medium"},
            "content": {"text": "Начало", "semantic_role": "label"},
        },
        {
            "object_id": "right_node", "kind": "text", "role": "typography",
            "layer": {"region": "right", "anchor": "center", "size": "medium"},
            "content": {"text": "Результат", "semantic_role": "label"},
        },
        {
            "object_id": "arrow_1", "kind": "shape", "role": "supporting",
            "layer": {"region": "center", "anchor": "center", "size": "small"},
            "content": {
                "shape_type": "arrow", "direction": "right",
                "start_object_id": "left_node", "end_object_id": "right_node",
                "fill_role": "none", "stroke_role": "accent",
            },
        },
    ]
    result = _adapt(_bundle(objects=objects))
    mapped = {item.object_id: item for item in result.runtime_plan.shots[0].objects}
    arrow = mapped["arrow_1"]
    start, end = arrow.content["start"], arrow.content["end"]
    assert 0.0 <= start[0] <= 1.0 and 0.0 <= start[1] <= 1.0
    assert 0.0 <= end[0] <= 1.0 and 0.0 <= end[1] <= 1.0
    assert start != end
    assert arrow.content["connector_start_object_id"] == "left_node"
    assert arrow.content["connector_end_object_id"] == "right_node"


def test_adapter_rejects_connector_with_group_endpoint():
    objects = [
        {
            "object_id": "group_1", "kind": "group", "role": "supporting",
            "layer": {"region": "full_frame", "anchor": "center", "size": "full"},
            "content": {"child_object_ids": ["child_1"]},
        },
        {
            "object_id": "child_1", "kind": "text", "role": "typography",
            "content": {"text": "Внутри", "semantic_role": "label"},
        },
        {
            "object_id": "right_node", "kind": "text", "role": "typography",
            "layer": {"region": "right", "anchor": "center", "size": "medium"},
            "content": {"text": "Снаружи", "semantic_role": "label"},
        },
        {
            "object_id": "arrow_1", "kind": "shape",
            "content": {"shape_type": "arrow", "direction": "right", "start_object_id": "child_1", "end_object_id": "right_node", "stroke_role": "accent"},
        },
    ]
    with pytest.raises(RuntimeAdapterError, match="connector endpoints inside groups"):
        _adapt(_bundle(objects=objects))


def test_adapter_preserves_measured_hold_across_wav_unit_boundary():
    bundle = list(_bundle())
    storyboard, global_plan, plans, execution_plan, manifest = bundle
    text = storyboard["scenes"][0]["voice_text"]
    split = len("Нейросеть")
    first_text, second_text = text[:split], text[split:]
    shot = plans[0].shots[0]
    anchor_1 = shot.speech_anchors[0].model_copy(update={
        "anchor_id": "anchor_001", "char_start": 0, "char_end": split,
        "text_excerpt": first_text,
    })
    anchor_2 = shot.speech_anchors[0].model_copy(update={
        "anchor_id": "anchor_002", "char_start": split, "char_end": len(text),
        "text_excerpt": second_text,
    })
    event = {
        "event_id": "fade_001", "action": "fade_in",
        "target": {"object_id": "headline"},
        "trigger": {"kind": "speech_anchor", "anchor_id": "anchor_001"},
        "timing": {"duration": "hold", "hold_until_anchor_id": "anchor_002"},
    }
    shot_data = shot.model_dump(mode="json")
    shot_data.update({"speech_anchors": [anchor_1.model_dump(mode="json"), anchor_2.model_dump(mode="json")], "events": [event]})
    from kadr_farm.visual_story_contract_v2 import ShotPlan
    new_shot = ShotPlan.model_validate(shot_data)
    plan_data = plans[0].model_dump(mode="json")
    plan_data["shots"] = [new_shot.model_dump(mode="json")]
    new_plan = SceneCompositionPlan.model_validate(plan_data)
    compiled = compile_visual_story_to_execution_plan(
        storyboard=storyboard, global_plan=global_plan, scene_plans=[new_plan],
        run_id="run_001", renderer_id=PROFESSIONAL_RENDERER_ID,
        output_spec=ExecutionOutputSpec(width=1920, height=1080, fps=25),
    )
    assert compiled.execution_plan.status == "ready", compiled.execution_plan.diagnostics
    new_manifest = SpeechAlignmentManifest(
        storyboard_sha256=_sha(json.dumps(storyboard, ensure_ascii=False, sort_keys=True, separators=(",", ":"))),
        units=[
            MeasuredSpeechUnit(scene_id="s_001", unit_id="u_001", char_start=0, char_end=split, text=first_text, wav_path="u1.wav", sha256="1"*64, duration_sec=1.0),
            MeasuredSpeechUnit(scene_id="s_001", unit_id="u_002", char_start=split, char_end=len(text), text=second_text, wav_path="u2.wav", sha256="2"*64, duration_sec=1.0),
        ],
        anchor_alignments=[
            AnchorAlignment(anchor_id="anchor_001", unit_id="u_001", offset_sec=0.8, method="human_review", reviewed=True),
            AnchorAlignment(anchor_id="anchor_002", unit_id="u_002", offset_sec=0.2, method="human_review", reviewed=True),
        ],
        shot_allocations=[ShotSpeechAllocation(scene_id="s_001", shot_id="shot_001", unit_ids=["u_001", "u_002"])],
    )
    result = adapt_authoring_bundle_to_runtime(
        storyboard=storyboard, global_plan=global_plan, scene_plans=[new_plan],
        execution_plan=compiled.execution_plan, speech_manifest=new_manifest,
    )
    mapped_event = result.runtime_plan.shots[0].events[0]
    assert mapped_event.anchor.unit_id == "u_001"
    assert mapped_event.anchor.offset_sec == pytest.approx(0.8)
    assert mapped_event.duration_sec == pytest.approx(0.4)


def test_adapter_requires_exact_pixabay_asset_request_coverage():
    image = {
        "object_id": "hero_image", "kind": "image", "role": "primary_media",
        "layer": {"region": "full_frame", "anchor": "center", "size": "large"},
        "content": {
            "subject": "A modern neural network interface", "scene": "minimal editorial workspace",
            "search_queries": ["abstract neural network interface"],
            "orientation": "landscape", "crop_intent": "Keep the central interface legible",
        },
    }
    bundle = _bundle(objects=[image], asset_provider_allowlist=["pixabay"])
    result = _adapt(bundle)
    assert len(bundle[3].asset_requests) == 1
    assert result.runtime_plan.shots[0].objects[0].content["editorial_crop_intent"] == "Keep the central interface legible"
    blocked_bundle = list(bundle)
    bad_plan = blocked_bundle[3].model_copy(update={"asset_requests": [blocked_bundle[3].asset_requests[0].model_copy(update={"provider_allowlist": ["pixabay", "pexels"]})]})
    blocked_bundle[3] = bad_plan
    with pytest.raises(RuntimeAdapterError, match="supports Pixabay only"):
        _adapt(tuple(blocked_bundle))
