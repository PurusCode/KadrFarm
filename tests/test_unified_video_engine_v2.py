from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kadr_farm.visual_story_directors_v2 import DirectorRunResult
from kadr_farm.visual_story_speech_adapter_v2 import build_speech_blueprint
from kadr_farm.unified_video_engine_v2 import (
    UnifiedVideoEngineError,
    _blocking_readiness_issues,
    _plans_require_pixabay,
    _release_gate_from_audit,
    _validate_storyboard,
    run_full_workflow,
)
from test_visual_story_runtime_adapter_v2 import _bundle


def test_storyboard_validation_preserves_scene_order_and_returns_hash():
    storyboard = {
        "title": "Проверяем уверенный ответ",
        "scenes": [
            {"id": "s_001", "voice_text": "Первый смысловой фрагмент."},
            {"id": "s_002", "voice_text": "Второй смысловой фрагмент."},
        ],
    }
    scenes, digest = _validate_storyboard(storyboard)
    assert [item["id"] for item in scenes] == ["s_001", "s_002"]
    assert len(digest) == 64


def test_storyboard_validation_rejects_duplicate_scene_ids():
    storyboard = {
        "scenes": [
            {"id": "s_001", "voice_text": "Первый фрагмент."},
            {"id": "s_001", "voice_text": "Второй фрагмент."},
        ]
    }
    try:
        _validate_storyboard(storyboard)
    except UnifiedVideoEngineError as exc:
        assert "duplicate scene id" in str(exc)
    else:
        raise AssertionError("duplicate scene IDs must be rejected")


def test_release_gate_requires_human_review_for_pixabay_assets(tmp_path):
    audit = tmp_path / "video.audit.json"
    audit.write_text(json.dumps({
        "media_assets": [{
            "shot_id": "shot_001",
            "object_id": "asset_001",
            "source": "Pixabay",
            "source_url": "https://pixabay.com/photos/example-123/",
            "creator": "creator",
            "rights_status": "review_required",
            "sha256": "a" * 64,
            "path": "media/example.jpg",
        }]
    }), encoding="utf-8")
    gate = _release_gate_from_audit(audit, tmp_path / "final.mp4")
    assert gate["release_status"] == "review_required"
    assert gate["automatic_publication"] is False
    assert gate["assets_pending_rights_review"] == 1


def test_full_workflow_runs_all_stages_and_resumes_without_new_director_calls(tmp_path, monkeypatch):
    import kadr_farm.unified_video_engine_v2 as engine

    bundle = _bundle()
    storyboard, global_plan, scene_plans, _execution, speech_manifest = bundle
    storyboard_path = tmp_path / "storyboard.json"
    storyboard_path.write_text(json.dumps(storyboard, ensure_ascii=False), encoding="utf-8")

    director_calls = {"count": 0}
    render_calls = {"count": 0}

    class FakeDirector:
        def __init__(self, _settings, _journal):
            pass

        def run(self, _storyboard):
            director_calls["count"] += 1
            from kadr_farm.visual_story_directors_v2 import canonical_storyboard_sha256
            return DirectorRunResult(
                storyboard_sha256=canonical_storyboard_sha256(storyboard),
                global_plan=global_plan,
                scene_plans=tuple(scene_plans),
            )

    monkeypatch.setattr(engine, "VisualStoryDirectorsV2", FakeDirector)

    def fake_speech(**kwargs):
        blueprint = build_speech_blueprint(kwargs["storyboard"], kwargs["scene_plans"])
        out = Path(kwargs["output_dir"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "speech_alignment_manifest.json").write_text(
            json.dumps(speech_manifest.model_dump(mode="json"), ensure_ascii=False), encoding="utf-8"
        )
        return speech_manifest, blueprint

    monkeypatch.setattr(engine, "synthesize_speech_alignment_manifest", fake_speech)

    def fake_render(plan, *, plan_path, output_path, settings, work_dir, asset_cache, clean_work, crf):
        render_calls["count"] += 1
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"mock-mp4-container")
        audit_path = output_path.with_suffix(".audit.json")
        audit_path.write_text(json.dumps({"media_assets": []}), encoding="utf-8")
        return {
            "status": "complete",
            "video": str(output_path),
            "duration_sec": 2.4,
            "expected_narration_sec": 2.4,
            "shot_count": len(plan.shots),
            "object_count": 1,
            "event_count": 0,
            "contact_sheet": None,
            "audit": str(audit_path),
            "work_dir": str(work_dir),
            "geometry_qc": "passed",
            "preflight_report": str(Path(work_dir) / "preflight" / "preflight_report.json"),
        }

    monkeypatch.setattr(engine, "render_professional_plan", fake_render)
    settings = SimpleNamespace(
        root=tmp_path,
        output_dir=tmp_path / "output",
        cache_dir=tmp_path / "data" / "cache",
        width=1920,
        height=1080,
        fps=25,
        tts_speed=0.9,
        tts_engine="kokoro",
    )
    run_dir = tmp_path / "run_full"
    first = run_full_workflow(
        storyboard_path=storyboard_path,
        run_dir=run_dir,
        settings=settings,
    )
    assert first["status"] == "rendered_pending_editor_review"
    assert first["stages"]["cp05_authoring"] == "passed"
    assert first["stages"]["cp06_runtime_adapter"] == "passed"
    assert Path(first["video"]).is_file()
    assert director_calls["count"] == 1

    second = run_full_workflow(
        storyboard_path=storyboard_path,
        run_dir=run_dir,
        settings=settings,
        resume=True,
    )
    assert second["status"] == "rendered_pending_editor_review"
    assert director_calls["count"] == 1
    assert render_calls["count"] == 1, "a completed run must not be rendered a second time on resume"
    assert json.loads((run_dir / "unified_video_engine_report.json").read_text(encoding="utf-8"))["shot_count"] == 1


def test_readiness_notices_are_not_blocking_but_missing_chromium_is():
    issues = [
        "Storyboard scenes: 3",
        "NOTICE: PIXABAY_API_KEY is empty. Optional until a plan requests stock media.",
        "Playwright Chromium runtime is unavailable: launch failed",
    ]
    assert _blocking_readiness_issues(issues) == [
        "Playwright Chromium runtime is unavailable: launch failed",
    ]


def test_authored_media_objects_require_pixabay_and_text_only_plans_do_not():
    from kadr_farm.visual_story_contract_v2 import SceneCompositionPlan

    base = _bundle()[2][0]
    assert _plans_require_pixabay([base]) is False

    media_data = base.model_dump(mode="json")
    media_data["shots"][0]["composition"]["objects"] = [{
        "object_id": "searched_image",
        "kind": "image",
        "role": "supporting",
        "layer": {"region": "center", "anchor": "center", "size": "medium"},
        "content": {
            "subject": "Editorial AI interface",
            "search_queries": ["editorial AI interface"],
            "orientation": "landscape",
            "crop_intent": "Preserve the visible interface subject",
            "visual_constraints": [],
        },
    }]
    media_plan = SceneCompositionPlan.model_validate(media_data)
    assert _plans_require_pixabay([media_plan]) is True


def test_resume_requires_original_run_manifest(tmp_path):
    storyboard = {"scenes": [{"id": "s_001", "voice_text": "Проверяем ответ."}]}
    storyboard_path = tmp_path / "storyboard.json"
    storyboard_path.write_text(json.dumps(storyboard, ensure_ascii=False), encoding="utf-8")
    run_dir = tmp_path / "run_without_manifest"
    run_dir.mkdir()
    (run_dir / "random.txt").write_text("not a KadrFarm run", encoding="utf-8")
    with pytest.raises(UnifiedVideoEngineError, match="run manifest is missing"):
        run_full_workflow(
            storyboard_path=storyboard_path,
            run_dir=run_dir,
            settings=SimpleNamespace(),
            resume=True,
        )
