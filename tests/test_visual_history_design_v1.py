from __future__ import annotations

import pytest
from pydantic import ValidationError

from kadr_farm.native_visual_story_pilot_v2 import build_visual_history_design
from kadr_farm.visual_professional_qc_v2 import validate_shot_event_contract
from kadr_farm.visual_history_design_v1 import (
    MotifDefinition,
    VisualHistoryDesign,
    compile_visual_history_design,
)


def _audio_rows(design=None, duration: float = 6.0):
    design = design or build_visual_history_design()
    return [
        {
            "file": f"{index:02d}_beat.wav",
            "duration_seconds": duration + index / 20,
            "file_sha256": f"{index:064x}"[-64:],
        }
        for index, _beat in enumerate(design.beats, start=1)
    ]


def test_native_story_pilot_builds_ten_beat_whole_video_design():
    design = build_visual_history_design()
    assert len(design.beats) == 10
    assert len(design.motifs) == 3
    assert design.title == "От догадки к проверенному решению"
    assert design.min_motion_events_per_beat == 1
    assert all(beat.motion_cues for beat in design.beats)


def test_compiler_produces_existing_visual_story_runtime_plan():
    design = build_visual_history_design()
    plan, report = compile_visual_history_design(design, _audio_rows(design))

    assert plan.title == design.title
    assert len(plan.shots) == 10
    assert len(plan.speech_units) == 10
    assert report["scope"]["runtime_contract"] == "existing VisualStoryPlan 2.0"
    assert report["scope"]["production_pipeline_modified"] is False
    assert report["scope"]["external_media_allowed"] is False
    assert report["status"] == "compiled"


def test_all_authored_continuity_motifs_are_reported_with_motion():
    design = build_visual_history_design()
    _plan, report = compile_visual_history_design(design, _audio_rows(design))

    dot = report["motifs"]["motif.signal_dot"]
    ring = report["motifs"]["motif.signal_ring"]
    path = report["motifs"]["motif.signal_path"]

    assert dot["occurrence_count"] == 10
    assert dot["spatial_travel"] >= 0.20
    assert ring["occurrence_count"] >= 7
    assert ring["spatial_travel"] >= 0.15
    assert path["occurrence_count"] >= 8
    assert path["spatial_travel"] >= 0.05
    assert report["motifs_are_brief_specific_not_global_quotas"] is True


def test_event_seconds_are_compiled_from_measured_wav_duration():
    design = build_visual_history_design()
    rows = _audio_rows(design, duration=7.0)
    plan, _report = compile_visual_history_design(design, rows)

    first_beat = design.beats[0]
    first_cue = first_beat.motion_cues[0]
    first_event = plan.shots[0].events[0]
    measured = rows[0]["duration_seconds"]

    assert first_event.anchor.offset_sec == pytest.approx(measured * first_cue.progress, abs=0.0001)
    assert first_event.duration_sec > 0
    assert first_event.anchor.offset_sec + first_event.duration_sec < measured
    assert plan.speech_units[0].wav_path == "audio/01_beat.wav"
    assert plan.speech_units[0].sha256 == rows[0]["file_sha256"]


def test_compiler_rejects_missing_or_incomplete_audio_rows():
    design = build_visual_history_design()
    with pytest.raises(ValueError, match="Expected 10 measured audio rows"):
        compile_visual_history_design(design, _audio_rows(design)[:-1])

    rows = _audio_rows(design)
    rows[3]["file_sha256"] = "not-a-hash"
    with pytest.raises(ValueError, match="SHA-256"):
        compile_visual_history_design(design, rows)


def test_compiler_rejects_zero_or_invalid_measured_duration():
    design = build_visual_history_design()
    rows = _audio_rows(design)
    rows[0]["duration_seconds"] = 0
    with pytest.raises(ValueError, match="duration must be positive"):
        compile_visual_history_design(design, rows)


def test_design_rejects_fewer_than_eight_story_beats():
    design = build_visual_history_design()
    payload = design.model_dump(mode="python")
    payload["beats"] = payload["beats"][:7]
    with pytest.raises(ValidationError, match="at least 8"):
        VisualHistoryDesign.model_validate(payload)


def test_design_rejects_undeclared_or_non_native_media_objects():
    design = build_visual_history_design()
    payload = design.model_dump(mode="python")
    payload["beats"][0]["objects"][0]["continuity_id"] = "motif.not_declared"
    with pytest.raises(ValidationError, match="undeclared continuity_id"):
        VisualHistoryDesign.model_validate(payload)

    payload = design.model_dump(mode="python")
    image_object = dict(payload["beats"][0]["objects"][0])
    image_object["kind"] = "image"
    image_object["content"] = {"path": "external.jpg"}
    image_object["continuity_id"] = None
    payload["beats"][0]["objects"][0] = image_object
    with pytest.raises(ValidationError, match="native-only visual history cannot contain image"):
        VisualHistoryDesign.model_validate(payload)


def test_design_rejects_beat_without_a_non_fade_motion_intent():
    design = build_visual_history_design()
    payload = design.model_dump(mode="python")
    payload["beats"][0]["motion_cues"] = [
        {"event_id": "only_fade", "target_id": "signal_title", "action": "fade_in", "progress": 0.1}
    ]
    with pytest.raises(ValidationError, match="non-fade motion event"):
        VisualHistoryDesign.model_validate(payload)


def test_design_rejects_a_motif_that_does_not_evolve_spatially():
    design = build_visual_history_design()
    payload = design.model_dump(mode="python")
    payload["motifs"][0]["min_spatial_delta"] = 0.90
    with pytest.raises(ValidationError, match="does not evolve spatially enough"):
        VisualHistoryDesign.model_validate(payload)


def test_compiled_shot_events_pass_existing_renderer_event_contract():
    design = build_visual_history_design()
    plan, _report = compile_visual_history_design(design, _audio_rows(design))
    for shot in plan.shots:
        validate_shot_event_contract(shot)
