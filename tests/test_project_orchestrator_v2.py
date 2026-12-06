from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kadr_farm import project_orchestrator_v2 as orchestrator


def _valid_script() -> dict:
    title = "Как проверить ответ нейросети и не поверить выдуманным фактам"
    blocks = []
    kinds = ["hook", "section", "section", "section", "section", "section", "cta"]
    for index, kind in enumerate(kinds, 1):
        words = [f"term{n}" for n in range(160)]
        blocks.append({
            "id": f"block_{index:02d}",
            "kind": kind,
            "heading": f"Раздел {index}",
            "voice_text": " ".join(words),
            "slides": [
                {
                    "type": "text",
                    "title": "Проверяем источник",
                    "body": "Сверяем факты и контекст",
                    "metric": "",
                    "photo_keyword": "",
                    "items": [],
                    "source": "",
                }
                for _ in range(3)
            ],
            "broll_keywords": ["computer desk", "research notes"],
        })
    return {
        "title": title,
        "topic": "Проверка ответов ИИ",
        "description_summary": "Практический разбор проверки ответов.",
        "hashtags": ["#ИИ", "#проверка"],
        "target_duration_minutes": 8,
        "fact_checks": [{"claim": "Тестовое утверждение", "source_url": "https://example.com", "status": "verify_before_publish"}],
        "music_policy": "No unlicensed music.",
        "blocks": blocks,
    }


def _settings():
    primary = SimpleNamespace(
        name="primary", base_url="https://mws.invalid/v1", model="test-model", api_key="secret-placeholder"
    )
    secondary = SimpleNamespace(
        name="secondary", base_url="http://localhost:11434/v1", model="local-model", api_key="local-placeholder"
    )
    return SimpleNamespace(providers=[primary, secondary], root=Path("."))


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def test_primary_only_settings_never_exposes_secondary():
    original = _settings()
    result = orchestrator._primary_only_settings(original)
    assert len(result.providers) == 1
    assert result.providers[0].name == "primary"
    assert len(original.providers) == 2


def test_prepare_script_generates_valid_reviewable_artifact_and_resume_reuses_it(tmp_path, monkeypatch):
    settings = _settings()
    payload = _valid_script()
    calls = []

    def fake_generate(received_settings, topic, out_path, research_path=None, min_words=1100):
        calls.append((topic, [p.name for p in received_settings.providers]))
        _write_json(out_path, payload)
        return payload

    monkeypatch.setattr(orchestrator, "generate_script", fake_generate)
    run_dir = tmp_path / "run"
    result = orchestrator.prepare_script(
        topic="Проверка ответов ИИ",
        run_dir=run_dir,
        min_words=1100,
        settings=settings,
    )
    assert result["status"] == "script_ready_for_editorial_review"
    assert result["quality_warnings"] == []
    assert Path(result["script"]).is_file()
    review = json.loads((run_dir / "script_review.json").read_text(encoding="utf-8"))
    assert review["editorial_approval_required"] is True
    assert review["fact_checks"][0]["status"] == "verify_before_publish"

    reused = orchestrator.prepare_script(
        topic="Проверка ответов ИИ",
        run_dir=run_dir,
        min_words=1100,
        resume=True,
        settings=settings,
    )
    assert reused["status"] == "script_reused"
    assert len(calls) == 1
    assert calls[0] == ("Проверка ответов ИИ", ["primary"])


def test_prepare_resume_rejects_changed_topic_without_overwriting(tmp_path, monkeypatch):
    payload = _valid_script()
    monkeypatch.setattr(
        orchestrator,
        "generate_script",
        lambda received_settings, topic, out_path, research_path=None, min_words=1100: (
            _write_json(out_path, payload) or payload
        ),
    )
    run_dir = tmp_path / "run"
    orchestrator.prepare_script(
        topic="Первая тема для проекта", run_dir=run_dir, settings=_settings()
    )
    original = (run_dir / "script.json").read_bytes()
    with pytest.raises(orchestrator.ProjectOrchestratorError, match="differ from the saved project run"):
        orchestrator.prepare_script(
            topic="Другая тема для проекта", run_dir=run_dir, resume=True, settings=_settings()
        )
    assert (run_dir / "script.json").read_bytes() == original


def test_dry_run_does_not_create_or_modify_project_run(tmp_path, monkeypatch):
    script_path = tmp_path / "script.json"
    _write_json(script_path, _valid_script())
    run_dir = tmp_path / "not-created"
    monkeypatch.setattr(orchestrator, "_preflight_script", lambda _script, _settings: ["Storyboard scenes: 1"])
    result = orchestrator.run_project(
        script_path=script_path,
        run_dir=run_dir,
        dry_run=True,
        execute=False,
        settings=_settings(),
    )
    assert result["status"] == "dry_run_pass"
    assert not run_dir.exists()


def test_execute_requires_human_editorial_approval_before_mutating_manifest(tmp_path, monkeypatch):
    script = _valid_script()
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    script_path = run_dir / "script.json"
    _write_json(script_path, script)
    _write_json(run_dir / "project_manifest.json", {
        "workflow_version": orchestrator.PROJECT_WORKFLOW_VERSION,
        "script_sha256": orchestrator._sha256_file(script_path),
        "status": "script_ready_for_editorial_review",
    })
    before = (run_dir / "project_manifest.json").read_bytes()
    monkeypatch.setattr(
        orchestrator,
        "run_full_workflow",
        lambda **_kwargs: pytest.fail("engine must not run before editorial approval"),
    )
    with pytest.raises(orchestrator.ProjectOrchestratorError, match="human-reviewed script"):
        orchestrator.run_project(
            script_path=script_path,
            run_dir=run_dir,
            dry_run=False,
            execute=True,
            approve_editorial=False,
            settings=_settings(),
        )
    assert (run_dir / "project_manifest.json").read_bytes() == before


def test_project_run_creates_video_and_manual_publication_review(tmp_path, monkeypatch):
    script = _valid_script()
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    script_path = run_dir / "script.json"
    _write_json(script_path, script)
    _write_json(run_dir / "project_manifest.json", {
        "workflow_version": orchestrator.PROJECT_WORKFLOW_VERSION,
        "script_sha256": orchestrator._sha256_file(script_path),
        "status": "script_ready_for_editorial_review",
    })
    storyboard = {
        "title": script["title"],
        "scenes": [{"id": "s_001", "block_id": "block_01", "voice_text": script["blocks"][0]["voice_text"]}],
    }
    storyboard_path = run_dir / "storyboard.json"

    def fake_create_storyboard(_settings, _script_path, out_path, journal=None):
        _write_json(out_path, storyboard)
        return storyboard

    engine_dir = run_dir / "engine"
    audit_path = engine_dir / "renderer_audit.json"
    release_path = engine_dir / "release_gate.json"
    video_path = engine_dir / "final.mp4"

    def fake_engine(**_kwargs):
        engine_dir.mkdir(parents=True, exist_ok=True)
        video_path.write_bytes(b"mock-mp4")
        _write_json(audit_path, {"media_assets": [{"shot_id": "shot_1", "rights_status": "review_required", "source": "pixabay"}]})
        _write_json(release_path, {"release_status": "review_required"})
        return {
            "status": "rendered_pending_editor_review",
            "video": str(video_path),
            "duration_sec": 12.5,
            "contact_sheet": str(engine_dir / "contact.jpg"),
            "audit": str(audit_path),
            "release_gate": str(release_path),
        }

    monkeypatch.setattr(orchestrator, "create_storyboard", fake_create_storyboard)
    monkeypatch.setattr(orchestrator, "validate_storyboard_coverage", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(orchestrator, "run_full_workflow", fake_engine)

    result = orchestrator.run_project(
        script_path=script_path,
        run_dir=run_dir,
        dry_run=False,
        execute=True,
        approve_editorial=True,
        settings=_settings(),
    )
    assert result["status"] == "rendered_pending_editor_review"
    review_path = run_dir / "publication_review" / "project_release_review.json"
    review = json.loads(review_path.read_text(encoding="utf-8"))
    assert review["automatic_publication"] is False
    assert review["renderer_assets_requiring_rights_review"]
    assert review["fact_review_status"] == "human_review_required"
    manifest = json.loads((run_dir / "project_manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "rendered_pending_editor_review"
    assert manifest["human_editorial_approved_sha256"] == orchestrator._sha256_file(script_path)
