"""Project-level KadrFarm workflow: topic/script -> storyboard -> video -> review package.

This orchestrator connects the existing editorial entry points to the unified
Visual Story V2 production engine. It does not publish automatically and it
never falls back from the configured primary provider.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .common import read_json, write_json
from .config import load_settings
from .content import generate_script, validate_script
from .production_recovery import ProductionJournal, fingerprint
from .storyboard import create_storyboard, validate_storyboard_coverage
from .publish_package import create_publish_package
from .unified_video_engine_v2 import (
    UnifiedVideoEngineError,
    _check_readiness,
    _blocking_readiness_issues,
    run_full_workflow,
)


PREPARE_CONFIRMATION = "PREPARE KADRFARM SCRIPT"
RUN_CONFIRMATION = "RUN FULL KADRFARM PROJECT"
PROJECT_WORKFLOW_VERSION = "0.1.0-candidate"


class ProjectOrchestratorError(RuntimeError):
    """The project-level workflow could not safely continue."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def _primary_only_settings(settings: Any) -> Any:
    """Return a shallow settings copy with only the explicitly configured primary provider."""
    primary = [provider for provider in settings.providers if provider.name == "primary"]
    if len(primary) != 1:
        raise ProjectOrchestratorError(
            "Exactly one LLM_PRIMARY provider must be configured. This project workflow never falls back to SECONDARY."
        )
    provider = primary[0]
    if not all((provider.base_url.strip(), provider.model.strip(), provider.api_key.strip())):
        raise ProjectOrchestratorError(
            "LLM_PRIMARY_BASE_URL, LLM_PRIMARY_MODEL and LLM_PRIMARY_API_KEY must be configured."
        )
    isolated = copy.copy(settings)
    isolated.providers = [provider]
    return isolated


def _ensure_run_dir(run_dir: Path, *, allow_existing: bool) -> None:
    run_dir = run_dir.resolve()
    if run_dir.exists() and any(run_dir.iterdir()) and not allow_existing:
        raise ProjectOrchestratorError(
            f"Run directory is not empty: {run_dir}. Use --resume with the same project run or choose a new directory."
        )
    run_dir.mkdir(parents=True, exist_ok=True)


def _prepare_fingerprint(topic: str, research_path: Path | None, min_words: int) -> str:
    research_sha = _sha256_file(research_path) if research_path and research_path.is_file() else None
    if research_path and not research_path.is_file():
        raise ProjectOrchestratorError(f"Research file does not exist: {research_path}")
    return fingerprint({
        "workflow": PROJECT_WORKFLOW_VERSION,
        "stage": "script_generation",
        "topic": topic.strip(),
        "research_sha256": research_sha,
        "min_words": int(min_words),
    })


def prepare_script(
    *,
    topic: str,
    run_dir: Path,
    research_path: Path | None = None,
    min_words: int = 1100,
    resume: bool = False,
    settings: Any | None = None,
) -> dict[str, Any]:
    """Generate and validate the script draft; it is not approved for production."""
    topic = str(topic or "").strip()
    if len(topic) < 4:
        raise ProjectOrchestratorError("Topic must contain at least four characters.")
    if min_words < 800 or min_words > 2500:
        raise ProjectOrchestratorError("min_words must be between 800 and 2500.")

    run_dir = run_dir.resolve()
    manifest_path = run_dir / "project_manifest.json"
    script_path = run_dir / "script.json"
    current_fp = _prepare_fingerprint(topic, research_path, min_words)

    if resume:
        if not manifest_path.is_file() or not script_path.is_file():
            raise ProjectOrchestratorError("Cannot resume script preparation: project manifest or script is missing.")
        manifest = read_json(manifest_path)
        if manifest.get("script_generation_fingerprint") != current_fp:
            raise ProjectOrchestratorError(
                "Topic/research/min_words differ from the saved project run. Use a new --run-dir; existing files were not overwritten."
            )
        return {
            "status": "script_reused",
            "script": str(script_path),
            "script_sha256": _sha256_file(script_path),
            "review": str(run_dir / "script_review.json"),
            "quality_warnings": (read_json(run_dir / "script_review.json").get("quality_warnings", [])
                                 if (run_dir / "script_review.json").is_file() else []),
        }

    _ensure_run_dir(run_dir, allow_existing=False)
    settings = settings or load_settings()
    settings = _primary_only_settings(settings)
    if not settings.providers:
        raise ProjectOrchestratorError("LLM_PRIMARY is not configured.")

    temp_script = run_dir / "script.generated.tmp.json"
    if temp_script.exists():
        temp_script.unlink()
    generated = generate_script(
        settings, topic, temp_script, research_path=research_path, min_words=min_words,
    )
    if not temp_script.is_file():
        raise ProjectOrchestratorError("Script generator returned without writing its JSON artifact.")
    validation_warnings = validate_script(generated, min_words=min_words)
    script_sha = _sha256_file(temp_script)
    temp_script.replace(script_path)

    review = {
        "status": "editorial_review_required",
        "script_sha256": script_sha,
        "topic": topic,
        "quality_validation": "passed" if not validation_warnings else "warnings",
        "quality_warnings": validation_warnings,
        "fact_checks": generated.get("fact_checks", []),
        "fact_check_policy": "LLM-generated claims and source URLs are candidates only; every claim requires human verification.",
        "editorial_approval_required": True,
        "production_started": False,
    }
    _atomic_json(run_dir / "script_review.json", review)
    _atomic_json(manifest_path, {
        "workflow_version": PROJECT_WORKFLOW_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "topic": topic,
        "script_generation_fingerprint": current_fp,
        "script_sha256": script_sha,
        "script_path": str(script_path),
        "status": "script_ready_for_editorial_review",
        "primary_provider_only": True,
        "automatic_publication": False,
    })
    return {
        "status": "script_ready_for_editorial_review",
        "script": str(script_path),
        "script_sha256": script_sha,
        "review": str(run_dir / "script_review.json"),
        "quality_warnings": validation_warnings,
    }


def _script_for_run(script_path: Path, min_words: int) -> dict[str, Any]:
    if not script_path.is_file():
        raise ProjectOrchestratorError(f"Script file does not exist: {script_path}")
    payload = read_json(script_path)
    warnings = validate_script(payload, min_words=min_words)
    if warnings:
        message = "\n".join(f"- {item}" for item in warnings[:40])
        raise ProjectOrchestratorError(
            "Script quality gate failed. Fix the listed issues before production:\n" + message
        )
    if not isinstance(payload.get("fact_checks", []), list):
        raise ProjectOrchestratorError("script.fact_checks must be a list.")
    return payload


def _preflight_script(script_path: Path, settings: Any) -> list[str]:
    """Run local readiness checks using a disposable one-scene storyboard; no provider calls."""
    title = "KadrFarm readiness check"
    with tempfile.TemporaryDirectory(prefix="kadrfarm_project_preflight_") as tmp:
        path = Path(tmp) / "storyboard.json"
        _atomic_json(path, {"title": title, "scenes": [{
            "id": "preflight_scene", "voice_text": "Локальная проверка готовности проекта."
        }]})
        return _check_readiness(path, settings)


def _write_publication_review(
    *,
    script_path: Path,
    storyboard_path: Path,
    run_dir: Path,
    engine_report: dict[str, Any],
) -> dict[str, Any]:
    publish_dir = run_dir / "publication_review"
    package = create_publish_package(script_path, storyboard_path, publish_dir)
    release_gate_path = Path(str(engine_report.get("release_gate") or ""))
    release_gate = read_json(release_gate_path) if release_gate_path.is_file() else {}
    audit_path = Path(str(engine_report.get("audit") or ""))
    audit = read_json(audit_path) if audit_path.is_file() else {}
    renderer_assets = audit.get("media_assets") or []
    pending_rights = [
        item for item in renderer_assets
        if str(item.get("rights_status") or "unknown") not in {
            "approved", "verified", "public_domain", "licensed_approved"
        }
    ]
    review = {
        "workflow_version": PROJECT_WORKFLOW_VERSION,
        "status": "human_review_required",
        "title": package.get("title"),
        "description_summary": package.get("description_summary"),
        "hashtags": package.get("hashtags", []),
        "video": engine_report.get("video"),
        "duration_sec": engine_report.get("duration_sec"),
        "contact_sheet": engine_report.get("contact_sheet"),
        "technical_qc": "passed",
        "release_gate": engine_report.get("release_gate"),
        "fact_review_status": package.get("fact_review_status", "human_review_required"),
        "claims_requiring_review": package.get("claims_requiring_review", []),
        "renderer_media_assets": renderer_assets,
        "renderer_assets_requiring_rights_review": pending_rights,
        "asset_release_status": release_gate.get("release_status", "review_required"),
        "automatic_publication": False,
        "publication_status": "not_published",
        "approval_required": [
            "Verify every script-level and scene-level factual claim against reliable sources.",
            "Review each external media asset, creator attribution and license for distribution rights.",
            "Watch the full MP4 and inspect the contact sheet, narration, pronunciation, pacing and visual continuity.",
            "Approve the final title, description and hashtags before manual upload.",
        ],
    }
    _atomic_json(publish_dir / "project_release_review.json", review)
    lines = [
        str(review.get("title") or "KadrFarm video"),
        "",
        str(review.get("description_summary") or ""),
        "",
        "FINAL EDITORIAL / RIGHTS REVIEW REQUIRED",
        f"Video: {review.get('video')}",
        f"Technical QC: {review.get('technical_qc')}",
        f"Fact review: {review.get('fact_review_status')}",
        f"Media rights: {review.get('asset_release_status')}",
        "Automatic publication: disabled",
        "",
    ]
    for item in review["approval_required"]:
        lines.append(f"- {item}")
    (publish_dir / "project_release_review.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return review


def run_project(
    *,
    script_path: Path,
    run_dir: Path,
    dry_run: bool,
    execute: bool,
    resume: bool = False,
    approve_editorial: bool = False,
    reference_values_path: Path | None = None,
    min_words: int = 1100,
    settings: Any | None = None,
) -> dict[str, Any]:
    if dry_run == execute:
        raise ProjectOrchestratorError("Choose exactly one of --dry-run or --execute.")
    settings = settings or load_settings()
    settings = _primary_only_settings(settings)
    script_path = script_path.resolve()
    run_dir = run_dir.resolve()
    if resume and not run_dir.is_dir():
        raise ProjectOrchestratorError(f"Cannot resume: project run directory does not exist: {run_dir}")
    script = _script_for_run(script_path, min_words)

    project_manifest_path = run_dir / "project_manifest.json"
    actual_script_sha = _sha256_file(script_path)
    if dry_run:
        if project_manifest_path.is_file():
            manifest = read_json(project_manifest_path)
            if manifest.get("script_sha256") not in (None, actual_script_sha):
                print("NOTICE: script differs from the prepared draft; --approve-editorial will bind this reviewed version before execution.")
        issues = _preflight_script(script_path, settings)
        blocking = _blocking_readiness_issues(issues)
        for item in issues:
            print(item)
        estimated_blocks = len(script.get("blocks", []))
        print(f"Script blocks: {estimated_blocks}")
        print("Next paid stages: semantic storyboard (one request per script block, repairs possible), "
              "one Global Director request, then one Scene Director request per generated scene.")
        print("Provider fallback: disabled; publication: disabled; no network request or TTS was started.")
        if blocking:
            return {"status": "readiness_blocked", "issues": blocking}
        return {"status": "dry_run_pass", "issues": issues}

    if not approve_editorial:
        raise ProjectOrchestratorError(
            "Production is blocked until the human-reviewed script is explicitly approved. "
            "After reviewing script.json and script_review.json, pass --approve-editorial."
        )

    if not project_manifest_path.is_file():
        if run_dir.exists() and any(run_dir.iterdir()) and not resume:
            raise ProjectOrchestratorError(
                f"Run directory exists but is not a prepared KadrFarm project: {run_dir}. Choose a new directory."
            )
        run_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "workflow_version": PROJECT_WORKFLOW_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "topic": str(script.get("topic") or script.get("title") or ""),
            "script_sha256": actual_script_sha,
            "script_path": str(script_path),
            "status": "script_ready_for_production",
            "primary_provider_only": True,
            "automatic_publication": False,
        }
        _atomic_json(project_manifest_path, manifest)
    else:
        manifest = read_json(project_manifest_path)
        previous_sha = manifest.get("script_sha256")
        engine_manifest_exists = (run_dir / "engine" / "run_manifest.json").is_file()
        if previous_sha not in (None, actual_script_sha):
            if resume or engine_manifest_exists:
                raise ProjectOrchestratorError(
                    "The script changed after production had started. Use a new run directory; existing checkpoints were not reused."
                )
            manifest.setdefault("script_revision_history", []).append({
                "previous_sha256": previous_sha,
                "approved_at": datetime.now(timezone.utc).isoformat(),
            })
            manifest["script_sha256"] = actual_script_sha
            manifest["script_path"] = str(script_path)
        if approve_editorial:
            manifest["human_editorial_approved_at"] = datetime.now(timezone.utc).isoformat()
            manifest["human_editorial_approved_sha256"] = actual_script_sha
        _atomic_json(project_manifest_path, manifest)

    if not resume and (run_dir / "storyboard.json").exists():
        raise ProjectOrchestratorError("A storyboard already exists in this run. Use --resume or choose a new run directory.")

    engine_dir = run_dir / "engine"
    if engine_dir.exists() and any(engine_dir.iterdir()) and not resume:
        raise ProjectOrchestratorError(f"Engine run already exists: {engine_dir}. Use --resume.")

    journal = ProductionJournal(run_dir / "storyboard_recovery")
    storyboard_path = run_dir / "storyboard.json"
    journal.start_stage(
        "project_storyboard",
        input_fingerprint=fingerprint({"script_sha256": _sha256_file(script_path), "stage": "semantic_segmentation"}),
        details={"blocks": len(script.get("blocks", [])), "provider": "primary_only"},
    )
    try:
        storyboard = create_storyboard(settings, script_path, storyboard_path, journal=journal)
        validate_storyboard_coverage(script, storyboard)
        journal.complete_stage(
            "project_storyboard", artifact=str(storyboard_path.relative_to(run_dir)),
            details={"scene_count": len(storyboard.get("scenes", []))},
        )
    except Exception as exc:
        journal.fail_stage("project_storyboard", exc)
        raise

    engine_manifest = engine_dir / "run_manifest.json"
    engine_resume = bool(engine_manifest.is_file())
    engine_report = run_full_workflow(
        storyboard_path=storyboard_path,
        run_dir=engine_dir,
        settings=settings,
        reference_values_path=reference_values_path,
        resume=engine_resume,
    )
    if engine_report.get("status") != "rendered_pending_editor_review":
        raise ProjectOrchestratorError(
            f"Unified engine did not reach the editor-review gate: {engine_report.get('status')}"
        )
    review = _write_publication_review(
        script_path=script_path,
        storyboard_path=storyboard_path,
        run_dir=run_dir,
        engine_report=engine_report,
    )
    manifest = read_json(project_manifest_path)
    manifest.update({
        "status": "rendered_pending_editor_review",
        "storyboard": str(storyboard_path),
        "storyboard_sha256": _sha256_file(storyboard_path),
        "engine_run_dir": str(engine_dir),
        "video": engine_report.get("video"),
        "publication_review": str(run_dir / "publication_review" / "project_release_review.json"),
        "automatic_publication": False,
    })
    _atomic_json(project_manifest_path, manifest)
    return {"status": "rendered_pending_editor_review", "engine": engine_report, "publication_review": review}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kadr-farm-project-v2",
        description="Full KadrFarm project orchestration: topic -> script review -> storyboard -> Visual Story directors -> MP4/QC",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    prepare = sub.add_parser("prepare", help="Generate a script draft from a selected topic; review it before production")
    prepare.add_argument("--topic", required=True)
    prepare.add_argument("--run-dir", required=True)
    prepare.add_argument("--research", default=None, help="Optional UTF-8 research notes file")
    prepare.add_argument("--min-words", type=int, default=1100)
    prepare.add_argument("--resume", action="store_true")

    run = sub.add_parser("run", help="Run storyboard, authoring, TTS, rendering and publication-review package")
    run.add_argument("--script", required=True)
    run.add_argument("--run-dir", required=True)
    run.add_argument("--reference-values", default=None)
    run.add_argument("--min-words", type=int, default=1100)
    run.add_argument("--resume", action="store_true")
    run.add_argument("--approve-editorial", action="store_true")
    mode = run.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--execute", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "prepare":
            run_dir = Path(args.run_dir).resolve()
            research = Path(args.research).resolve() if args.research else None
            settings = _primary_only_settings(load_settings())
            current_fp = _prepare_fingerprint(args.topic, research, args.min_words)
            if not args.resume:
                _ensure_run_dir(run_dir, allow_existing=False)
            else:
                if not (run_dir / "project_manifest.json").is_file():
                    raise ProjectOrchestratorError("--resume requested, but project_manifest.json is missing.")
                result = prepare_script(
                    topic=args.topic, run_dir=run_dir, research_path=research,
                    min_words=args.min_words, resume=True, settings=settings,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
            print("KadrFarm script preparation uses only LLM_PRIMARY; script claims remain unverified until human review.")
            print(f"To send script-generation request(s), type exactly: {PREPARE_CONFIRMATION}")
            if input("> ").strip() != PREPARE_CONFIRMATION:
                print("Cancelled; no provider request was started.")
                return 1
            result = prepare_script(
                topic=args.topic, run_dir=run_dir, research_path=research,
                min_words=args.min_words, resume=False, settings=settings,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        settings = _primary_only_settings(load_settings())
        script_path = Path(args.script).resolve()
        run_dir = Path(args.run_dir).resolve()
        reference_values = Path(args.reference_values).resolve() if args.reference_values else None
        if args.dry_run:
            result = run_project(
                script_path=script_path, run_dir=run_dir, dry_run=True, execute=False,
                resume=args.resume, approve_editorial=args.approve_editorial,
                reference_values_path=reference_values, min_words=args.min_words, settings=settings,
            )
            return 0 if result.get("status") == "dry_run_pass" else 2
        print("KadrFarm full project execution includes paid LLM requests and local Kokoro/media/rendering work.")
        if not args.approve_editorial:
            raise ProjectOrchestratorError("Review the script and rerun with --approve-editorial before production.")
        print(f"To start the full project run, type exactly: {RUN_CONFIRMATION}")
        if input("> ").strip() != RUN_CONFIRMATION:
            print("Cancelled; no storyboard or production work was started.")
            return 1
        result = run_project(
            script_path=script_path, run_dir=run_dir, dry_run=False, execute=True,
            resume=args.resume, approve_editorial=True,
            reference_values_path=reference_values, min_words=args.min_words, settings=settings,
        )
        print("\nKADRFARM PROJECT RUN COMPLETE — EDITORIAL REVIEW REQUIRED")
        print(f"Video: {result['engine'].get('video')}")
        print(f"Contact sheet: {result['engine'].get('contact_sheet')}")
        print(f"Release gate: {result['engine'].get('release_gate')}")
        print(f"Publication review: {run_dir / 'publication_review' / 'project_release_review.json'}")
        return 0
    except KeyboardInterrupt:
        print("Stopped. Existing checkpoints are preserved; resume with the same run directory.")
        return 130
    except Exception as exc:
        print(f"KADRFARM PROJECT ERROR: {type(exc).__name__}: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
