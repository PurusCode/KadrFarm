"""One-command full Visual Story V2 production workflow (CP-05/06/07 candidate).

The legacy production command is not modified or replaced. This isolated runner
uses the accepted authoring contracts, deterministic CP-03 compiler, measured
Kokoro WAV segmentation, strict CP-06 runtime adapter, and the existing
Professional Browser Renderer V2. Every stage is journaled and resumable.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from pydantic import ValidationError

from .config import load_settings
from .production_recovery import ProductionJournal, fingerprint
from .visual_capability_registry_v2 import PROFESSIONAL_RENDERER_ID
from .visual_professional_pipeline_v2 import render_professional_plan
from .visual_story_contract_v2 import ExecutionOutputSpec, SceneCompositionPlan, VisualStoryPlan as AuthoringGlobalPlan, validate_visual_story_bundle
from .visual_story_directors_v2 import VisualStoryDirectorsV2
from .visual_story_execution_plan_compiler_v2 import compile_visual_story_to_execution_plan
from .visual_story_runtime_adapter_v2 import adapt_authoring_bundle_to_runtime
from .visual_story_speech_adapter_v2 import synthesize_speech_alignment_manifest
from .kokoro_engine import MODEL_SHA256 as KOKORO_MODEL_SHA256, VOICE_SHA256 as KOKORO_VOICE_SHA256


CONFIRMATION_PHRASE = "RUN FULL KADRFARM VIDEO ENGINE"
WORKFLOW_VERSION = "0.1.0-candidate"


class UnifiedVideoEngineError(RuntimeError):
    """The end-to-end video workflow could not safely continue."""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise UnifiedVideoEngineError(f"Cannot read JSON file {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise UnifiedVideoEngineError(f"JSON root in {path} must be an object")
    return value


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    temporary.replace(path)


def _canonical_sha(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_storyboard(storyboard: Mapping[str, Any]) -> tuple[list[dict[str, Any]], str]:
    scenes = storyboard.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        raise UnifiedVideoEngineError("Storyboard must contain a non-empty 'scenes' array")
    seen: set[str] = set()
    clean: list[dict[str, Any]] = []
    for index, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict):
            raise UnifiedVideoEngineError(f"Storyboard scene #{index} must be an object")
        scene_id = str(scene.get("id", scene.get("scene_id", ""))).strip()
        voice_text = scene.get("voice_text")
        if not scene_id:
            raise UnifiedVideoEngineError(f"Storyboard scene #{index} has no id")
        if scene_id in seen:
            raise UnifiedVideoEngineError(f"Storyboard has duplicate scene id {scene_id!r}")
        if not isinstance(voice_text, str) or not voice_text.strip():
            raise UnifiedVideoEngineError(f"Storyboard scene {scene_id!r} has empty voice_text")
        seen.add(scene_id)
        clean.append(scene)
    return clean, _canonical_sha(storyboard)


def _load_reference_values(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    payload = _read_json(path)
    values = payload.get("reference_values", payload)
    if not isinstance(values, dict):
        raise UnifiedVideoEngineError("Reference values file must contain an object")
    return values


def _load_saved_authoring_bundle(
    bundle_path: Path,
    storyboard: Mapping[str, Any],
    storyboard_sha: str,
) -> tuple[AuthoringGlobalPlan, list[SceneCompositionPlan]] | None:
    if not bundle_path.is_file():
        return None
    payload = _read_json(bundle_path)
    if payload.get("storyboard_sha256") != storyboard_sha:
        raise UnifiedVideoEngineError(
            "Saved authoring_bundle.json belongs to a different storyboard. "
            "Use a new --run-dir; existing files were not overwritten."
        )
    try:
        global_plan = AuthoringGlobalPlan.model_validate(payload["global_plan"])
        scene_plans = [SceneCompositionPlan.model_validate(item) for item in payload["scene_plans"]]
        validate_visual_story_bundle(global_plan, scene_plans, dict(storyboard))
    except (KeyError, TypeError, ValidationError, ValueError) as exc:
        raise UnifiedVideoEngineError(f"Saved authoring bundle failed validation: {exc}") from exc
    return global_plan, scene_plans


def _load_or_run_authoring(
    settings: Any,
    journal: ProductionJournal,
    storyboard: Mapping[str, Any],
    storyboard_sha: str,
    run_dir: Path,
) -> tuple[AuthoringGlobalPlan, list[SceneCompositionPlan], str]:
    bundle_path = run_dir / "authoring_bundle.json"
    saved = _load_saved_authoring_bundle(bundle_path, storyboard, storyboard_sha)
    if saved is not None:
        global_plan, scene_plans = saved
        return global_plan, scene_plans, "reused_validated_bundle"

    runner = VisualStoryDirectorsV2(settings, journal)
    result = runner.run(dict(storyboard))
    global_plan = result.global_plan
    scene_plans = list(result.scene_plans)
    validate_visual_story_bundle(global_plan, scene_plans, dict(storyboard))
    _write_json(bundle_path, {
        "workflow_version": WORKFLOW_VERSION,
        "storyboard_sha256": result.storyboard_sha256,
        "storyboard": dict(storyboard),
        "global_plan": global_plan.model_dump(mode="json"),
        "scene_plans": [item.model_dump(mode="json") for item in scene_plans],
        "scene_count": len(scene_plans),
    })
    return global_plan, scene_plans, "generated_or_reused_fingerprinted_tasks"


def _release_gate_from_audit(audit_path: Path, output_path: Path) -> dict[str, Any]:
    audit = _read_json(audit_path) if audit_path.is_file() else {}
    assets = audit.get("media_assets") or []
    pending = []
    for asset in assets:
        status = str(asset.get("rights_status") or "unknown")
        if status not in {"approved", "verified", "public_domain", "licensed_approved"}:
            pending.append({
                "shot_id": asset.get("shot_id"),
                "object_id": asset.get("object_id"),
                "source": asset.get("source"),
                "source_url": asset.get("source_url"),
                "creator": asset.get("creator"),
                "rights_status": status,
                "sha256": asset.get("sha256"),
                "file_path": asset.get("path"),
            })
    status = "review_required" if pending else "no_pending_asset_rights_review"
    gate = {
        "schema_version": "1.0",
        "technical_render_status": "complete",
        "release_status": status,
        "automatic_publication": False,
        "final_video": str(output_path.resolve()),
        "assets_total": len(assets),
        "assets_pending_rights_review": len(pending),
        "pending_assets": pending,
        "policy": "KadrFarm does not publish automatically; all source rights must be reviewed before distribution.",
    }
    return gate


def run_full_workflow(
    *,
    storyboard_path: Path,
    run_dir: Path,
    settings: Any | None = None,
    reference_values_path: Path | None = None,
    width: int | None = None,
    height: int | None = None,
    fps: int | None = None,
    crf: int = 18,
    resume: bool = False,
) -> dict[str, Any]:
    settings = settings or load_settings()
    storyboard = _read_json(storyboard_path)
    scenes, storyboard_sha = _validate_storyboard(storyboard)
    run_dir = run_dir.resolve()
    if resume and not run_dir.is_dir():
        raise UnifiedVideoEngineError(f"Cannot resume: run directory does not exist: {run_dir}")
    if resume and not (run_dir / "run_manifest.json").is_file():
        raise UnifiedVideoEngineError(
            f"Cannot resume: run manifest is missing from {run_dir}; choose the original run directory."
        )
    if run_dir.exists() and any(run_dir.iterdir()) and not resume:
        raise UnifiedVideoEngineError(
            f"Run directory already contains files: {run_dir}. Use --resume to continue this run, "
            "or choose a new --run-dir."
        )
    run_dir.mkdir(parents=True, exist_ok=True)
    journal = ProductionJournal(run_dir)
    run_id = "kadr_" + hashlib.sha256(str(run_dir).encode("utf-8")).hexdigest()[:16]
    report_path = run_dir / "unified_video_engine_report.json"
    final_video = run_dir / "final.mp4"
    reference_values = _load_reference_values(reference_values_path)
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    run_manifest_path = run_dir / "run_manifest.json"
    if resume and run_manifest_path.is_file():
        previous_manifest = _read_json(run_manifest_path)
        if previous_manifest.get("storyboard_sha256") != storyboard_sha:
            raise UnifiedVideoEngineError(
                "Cannot resume this run with a different storyboard. Use a new --run-dir."
            )
        if previous_manifest.get("workflow_version") != WORKFLOW_VERSION:
            raise UnifiedVideoEngineError(
                "Cannot resume this run with a different workflow version. Use the original installed version."
            )
        started_at = str(previous_manifest.get("started_at") or started_at)
        if report_path.is_file() and final_video.is_file() and final_video.stat().st_size > 0:
            completed_report = _read_json(report_path)
            if completed_report.get("storyboard_sha256") != storyboard_sha:
                raise UnifiedVideoEngineError(
                    "Completed report does not match the current storyboard; refusing to reuse it."
                )
            if completed_report.get("status") == "rendered_pending_editor_review":
                return completed_report

    _write_json(run_dir / "source_storyboard.json", storyboard)
    _write_json(run_manifest_path, {
        "workflow_version": WORKFLOW_VERSION,
        "run_id": run_id,
        "storyboard_path": str(storyboard_path.resolve()),
        "storyboard_sha256": storyboard_sha,
        "scene_count": len(scenes),
        "started_at": started_at,
        "renderer": PROFESSIONAL_RENDERER_ID,
        "automatic_provider_fallback": False,
        "automatic_publication": False,
    })

    try:
        journal.start_stage(
            "unified_authoring_bundle",
            input_fingerprint=fingerprint({"storyboard_sha256": storyboard_sha, "workflow": WORKFLOW_VERSION}),
            details={"scene_count": len(scenes), "global_director_calls": 1, "scene_director_calls": len(scenes)},
        )
        global_plan, scene_plans, authoring_mode = _load_or_run_authoring(
            settings, journal, storyboard, storyboard_sha, run_dir,
        )
        bundle_path = run_dir / "authoring_bundle.json"
        journal.complete_stage(
            "unified_authoring_bundle", artifact=str(bundle_path.relative_to(run_dir)),
            details={"scene_count": len(scene_plans), "mode": authoring_mode},
        )

        output_spec = ExecutionOutputSpec(
            width=int(width or settings.width),
            height=int(height or settings.height),
            fps=int(fps or settings.fps),
            container="mp4", video_codec="h264", pixel_format="yuv420p",
        )
        journal.start_stage(
            "cp03_execution_plan",
            input_fingerprint=fingerprint({
                "storyboard_sha256": storyboard_sha,
                "global_sha256": global_plan.model_dump(mode="json"),
                "scene_sha256": [item.model_dump(mode="json") for item in scene_plans],
                "output_spec": output_spec.model_dump(mode="json"),
            }),
            details={"renderer_id": PROFESSIONAL_RENDERER_ID, "asset_provider_allowlist": ["pixabay"]},
        )
        compilation = compile_visual_story_to_execution_plan(
            storyboard=storyboard,
            global_plan=global_plan,
            scene_plans=scene_plans,
            run_id=run_id,
            renderer_id=PROFESSIONAL_RENDERER_ID,
            output_spec=output_spec,
            asset_provider_allowlist=["pixabay"],
        )
        execution_path = run_dir / "execution_plan.json"
        _write_json(execution_path, compilation.execution_plan.model_dump(mode="json"))
        _write_json(run_dir / "execution_checkpoint.json", compilation.checkpoint.model_dump(mode="json"))
        if compilation.execution_plan.status != "ready":
            errors = [item.model_dump(mode="json") for item in compilation.execution_plan.diagnostics if item.severity == "error"]
            raise UnifiedVideoEngineError(
                "CP-03 blocked the authoring bundle; no TTS or rendering was started. "
                + json.dumps(errors[:30], ensure_ascii=False)
            )
        pixabay_needed = _plans_require_pixabay(scene_plans)
        if pixabay_needed and not str(getattr(settings, "pixabay_api_key", "") or "").strip():
            raise UnifiedVideoEngineError(
                "The validated authoring plans require stock media search, but PIXABAY_API_KEY is empty. "
                "No TTS or rendering was started. Add the key to the local .env and resume the same run; "
                "the validated Global/Scene plans will be reused without new MWS calls."
            )
        journal.complete_stage(
            "cp03_execution_plan", artifact=str(execution_path.relative_to(run_dir)),
            details={"render_tasks": len(compilation.execution_plan.render_tasks), "asset_requests": len(compilation.execution_plan.asset_requests)},
        )

        journal.start_stage(
            "kokoro_measured_speech",
            input_fingerprint=fingerprint({"storyboard_sha256": storyboard_sha, "scene_sha256": compilation.execution_plan.scene_plan_sha256, "speed": settings.tts_speed}),
            details={"engine": settings.tts_engine, "method": "anchor_led_wav_units", "manual_forced_alignment": False},
        )
        speech_manifest, speech_blueprint = synthesize_speech_alignment_manifest(
            settings=settings,
            storyboard=storyboard,
            scene_plans=scene_plans,
            output_dir=run_dir / "audio_alignment",
            speed=settings.tts_speed,
        )
        speech_manifest_path = run_dir / "audio_alignment" / "speech_alignment_manifest.json"
        journal.complete_stage(
            "kokoro_measured_speech", artifact=str(speech_manifest_path.relative_to(run_dir)),
            details={"wav_units": len(speech_manifest.units), "speech_anchors": len(speech_manifest.anchor_alignments), "duration_sec": round(sum(item.duration_sec for item in speech_manifest.units), 3)},
        )

        journal.start_stage(
            "cp06_runtime_adapter",
            input_fingerprint=fingerprint({"execution_plan": compilation.checkpoint.execution_plan_sha256, "speech_alignment": speech_manifest_path.read_text(encoding="utf-8")}),
            details={"adapter": "visual_story_runtime_adapter_v2", "semantic_loss_policy": "fail_closed"},
        )
        adapted = adapt_authoring_bundle_to_runtime(
            storyboard=storyboard,
            global_plan=global_plan,
            scene_plans=scene_plans,
            execution_plan=compilation.execution_plan,
            speech_manifest=speech_manifest,
            reference_values=reference_values,
        )
        runtime_path = run_dir / "runtime_plan.json"
        _write_json(runtime_path, adapted.runtime_plan.model_dump(mode="json"))
        _write_json(run_dir / "runtime_adapter_report.json", {
            "status": adapted.status,
            "adapter_version": adapted.adapter_version,
            "runtime_plan_sha256": adapted.runtime_plan_sha256,
            "storyboard_sha256": adapted.storyboard_sha256,
            "global_plan_sha256": adapted.global_plan_sha256,
            "scene_plan_sha256": adapted.scene_plan_sha256,
            "alignment_manifest_sha256": adapted.alignment_manifest_sha256,
            "diagnostics": [item.model_dump(mode="json") for item in adapted.diagnostics],
            "speech_blueprint": {
                "segments": [item.__dict__ for item in speech_blueprint.segments],
                "anchor_to_unit": dict(speech_blueprint.anchor_to_unit),
            },
        })
        journal.complete_stage(
            "cp06_runtime_adapter", artifact=str(runtime_path.relative_to(run_dir)),
            details={"shots": len(adapted.runtime_plan.shots), "speech_units": len(adapted.runtime_plan.speech_units)},
        )

        journal.start_stage(
            "cp07_professional_render",
            input_fingerprint=fingerprint({"runtime_plan_sha256": adapted.runtime_plan_sha256, "crf": crf}),
            details={"renderer": "playwright_html_svg_v2", "all_shots_preflight": True},
        )
        render_result = render_professional_plan(
            adapted.runtime_plan,
            plan_path=runtime_path,
            output_path=final_video,
            settings=settings,
            work_dir=run_dir / "professional_work",
            asset_cache=settings.cache_dir / "visual_v2_professional",
            clean_work=False,
            crf=crf,
        )
        audit_path = Path(render_result["audit"])
        release_gate = _release_gate_from_audit(audit_path, final_video)
        release_gate_path = run_dir / "release_gate.json"
        _write_json(release_gate_path, release_gate)
        if render_result.get("geometry_qc") not in {"passed", "passed_with_warnings"}:
            raise UnifiedVideoEngineError(f"Professional renderer geometry QC did not pass: {render_result.get('geometry_qc')}")
        journal.complete_stage(
            "cp07_professional_render", artifact=str(final_video.relative_to(run_dir)),
            details={"duration_sec": render_result.get("duration_sec"), "shots": render_result.get("shot_count"), "geometry_qc": render_result.get("geometry_qc")},
        )

        report = {
            "workflow_version": WORKFLOW_VERSION,
            "status": "rendered_pending_editor_review",
            "run_id": run_id,
            "storyboard_sha256": storyboard_sha,
            "scene_count": len(scene_plans),
            "shot_count": len(adapted.runtime_plan.shots),
            "speech_unit_count": len(adapted.runtime_plan.speech_units),
            "video": str(final_video.resolve()),
            "duration_sec": render_result.get("duration_sec"),
            "contact_sheet": render_result.get("contact_sheet"),
            "audit": str(audit_path.resolve()),
            "preflight_report": render_result.get("preflight_report"),
            "release_gate": str(release_gate_path.resolve()),
            "release_status": release_gate["release_status"],
            "automatic_publication": False,
            "stages": {
                "cp05_authoring": "passed",
                "cp03_compiler": "passed",
                "kokoro_measured_speech": "passed",
                "cp06_runtime_adapter": "passed",
                "cp07_professional_render": "passed",
            },
        }
        _write_json(report_path, report)
        journal.finish_run(status="complete", report_path=str(report_path))
        return report
    except Exception as exc:
        try:
            current_stage = journal.state.get("current_stage") or {}
            if current_stage.get("status") == "running" and current_stage.get("stage"):
                journal.fail_stage(str(current_stage["stage"]), exc)
            journal.finish_run(status="paused", report_path=str(report_path))
        except Exception:
            pass
        if isinstance(exc, UnifiedVideoEngineError):
            raise
        raise UnifiedVideoEngineError(f"Workflow stopped safely: {type(exc).__name__}: {exc}") from exc


def _plans_require_pixabay(scene_plans: list[SceneCompositionPlan]) -> bool:
    """Return true if authored media needs a provider search.

    The frozen authoring ImageContent/VideoContent contracts expose search
    queries, not local paths or direct URLs. Therefore every image/video object
    currently resolves through the explicit Pixabay allowlist. Nested media
    are included here so their missing provider key is caught before TTS;
    CP-06 separately rejects unsupported nested-group media semantics.
    """
    return any(
        obj.kind in {"image", "video"}
        for plan in scene_plans
        for shot in plan.shots
        for obj in shot.composition.objects
    )


def _kokoro_readiness_issues(settings: Any) -> list[str]:
    """Check local Kokoro prerequisites without downloading models or importing ONNX."""
    issues: list[str] = []
    required_modules = {
        "numpy": "numpy",
        "onnxruntime": "onnxruntime",
        "huggingface_hub": "huggingface-hub",
        "soundfile": "soundfile",
        "ruaccent": "ruaccent",
    }
    for module_name, package_name in required_modules.items():
        try:
            present = importlib.util.find_spec(module_name) is not None
        except (ImportError, ValueError):
            present = False
        if not present:
            issues.append(
                f"Kokoro dependency '{package_name}' is not installed. Install the project with [tts] extras."
            )

    model_root = Path(settings.data_dir) / "models" / "kokoro-ru-v2-onnx"
    accent_root = Path(settings.data_dir) / "models" / "ruaccent-accentuator"
    required_files = [
        model_root / "onnx" / "model_dima_quantized.onnx",
        model_root / "voices" / "dima.bin",
        model_root / "config.json",
        model_root / "kokoro-config.json",
        model_root / "ru_g2p.py",
        model_root / "espeak-data" / "ru_dict",
        Path(settings.root) / "data" / "kokoro_stress_config.json",
    ]
    missing = [str(path) for path in required_files if not path.is_file()]
    if missing:
        issues.append("Local Kokoro model/config files are missing: " + ", ".join(missing))
    voice_path = model_root / "voices" / "dima.bin"
    if voice_path.is_file() and voice_path.stat().st_size != 510 * 256 * 4:
        issues.append(
            f"Kokoro voice pack has an unexpected size: {voice_path} "
            f"({voice_path.stat().st_size} bytes; expected {510 * 256 * 4})."
        )
    model_path = model_root / "onnx" / "model_dima_quantized.onnx"
    if model_path.is_file():
        try:
            actual = _file_sha256(model_path)
            if actual != KOKORO_MODEL_SHA256:
                issues.append(
                    f"Kokoro ONNX SHA-256 mismatch for pinned revision d649c57: "
                    f"{actual}; expected {KOKORO_MODEL_SHA256}."
                )
        except OSError as exc:
            issues.append(f"Cannot read Kokoro ONNX model for integrity check: {exc}")
    if voice_path.is_file():
        try:
            actual = _file_sha256(voice_path)
            if actual != KOKORO_VOICE_SHA256:
                issues.append(
                    f"Kokoro Dima voice SHA-256 mismatch for pinned revision d649c57: "
                    f"{actual}; expected {KOKORO_VOICE_SHA256}."
                )
        except OSError as exc:
            issues.append(f"Cannot read Kokoro voice pack for integrity check: {exc}")
    accent_dirs = [
        accent_root / "dictionary",
        accent_root / "nn" / "nn_accent",
        accent_root / "nn" / "nn_stress_usage_predictor",
        accent_root / "nn" / "nn_yo_homograph_resolver",
    ]
    missing_dirs = [str(path) for path in accent_dirs if not path.is_dir()]
    if missing_dirs:
        issues.append("Local RUAccent model directories are missing: " + ", ".join(missing_dirs))
    try:
        from .kokoro_stress import load_stress_config
        load_stress_config(Path(settings.root) / "data" / "kokoro_stress_config.json")
    except Exception as exc:
        issues.append(f"Kokoro stress configuration is invalid: {type(exc).__name__}: {exc}")
    if str(getattr(settings, "tts_speaker", "dima")).lower() != "dima":
        issues.append(
            f"TTS_SPEAKER={settings.tts_speaker!r} is not supported by the pinned Kokoro runtime; use 'dima'."
        )
    return issues


def _check_readiness(storyboard_path: Path, settings: Any) -> list[str]:
    issues: list[str] = []
    storyboard = _read_json(storyboard_path)
    scenes, _digest = _validate_storyboard(storyboard)
    primary = [item for item in settings.providers if item.name == "primary"]
    if len(primary) != 1:
        issues.append(
            "Configure exactly one LLM_PRIMARY provider (base URL, model and API key); "
            "automatic fallback is disabled."
        )
    elif not all((primary[0].base_url.strip(), primary[0].model.strip(), primary[0].api_key.strip())):
        issues.append("LLM_PRIMARY_BASE_URL, LLM_PRIMARY_MODEL and LLM_PRIMARY_API_KEY must be configured.")
    if settings.tts_engine != "kokoro":
        issues.append(f"TTS_ENGINE is {settings.tts_engine!r}; this integrated runner currently requires Kokoro.")
    if not settings.tts_language.lower().startswith("ru"):
        issues.append(f"TTS_LANGUAGE is {settings.tts_language!r}; this production profile expects Russian TTS.")
    issues.extend(_kokoro_readiness_issues(settings))
    for name, executable in (("FFmpeg", settings.ffmpeg), ("FFprobe", settings.ffprobe)):
        path = shutil.which(executable) or (str(Path(executable).resolve()) if Path(executable).is_file() else None)
        if not path:
            issues.append(f"{name} executable not found: {executable}")
            continue
        try:
            check = subprocess.run(
                [path, "-version"], capture_output=True, text=True, timeout=8, check=False,
            )
        except Exception as exc:
            issues.append(f"{name} could not be started: {type(exc).__name__}: {exc}")
        else:
            if check.returncode != 0:
                issues.append(f"{name} version check failed (exit {check.returncode}): {executable}")
    if not settings.pixabay_api_key:
        issues.append(
            "NOTICE: PIXABAY_API_KEY is empty. The frozen Scene Director contract currently represents "
            "image/video objects as Pixabay search requests; if any are authored, the run will pause after "
            "authoring and CP-03, before Kokoro TTS, until PIXABAY_API_KEY is configured."
        )
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser_executable = Path(playwright.chromium.executable_path)
            if not browser_executable.is_file():
                issues.append(
                    f"Playwright Chromium is not installed at {browser_executable}. "
                    "Install it with: python -m playwright install chromium"
                )
            else:
                browser = playwright.chromium.launch(headless=True)
                try:
                    page = browser.new_page()
                    page.set_content("<!doctype html><html><body>KadrFarm preflight</body></html>", wait_until="load")
                    if page.locator("body").inner_text() != "KadrFarm preflight":
                        issues.append("Playwright Chromium smoke check returned unexpected page content.")
                finally:
                    browser.close()
    except Exception as exc:
        issues.append(
            "Playwright Chromium runtime is unavailable or failed its local smoke check: "
            f"{type(exc).__name__}: {exc}. Install with: python -m playwright install chromium"
        )
    return [f"Storyboard scenes: {len(scenes)}"] + issues


def _blocking_readiness_issues(issues: list[str]) -> list[str]:
    """Separate hard prerequisites from explicit optional-provider notices."""
    return [
        item for item in issues
        if not item.startswith(("NOTICE:", "Storyboard scenes:"))
    ]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kadr-farm-unified-v2",
        description="End-to-end Visual Story authoring, measured speech, adapter and professional MP4 renderer",
    )
    parser.add_argument("--storyboard", required=True, help="Authoritative storyboard JSON with scenes[].id and scenes[].voice_text")
    parser.add_argument("--run-dir", default=None, help="Persistent run directory; pass --resume to reuse it")
    parser.add_argument("--resume", action="store_true", help="Resume checkpoints from an existing run directory")
    parser.add_argument("--reference-values", default=None, help="Optional JSON ledger for verified numeric/source references")
    parser.add_argument("--width", type=int, default=None)
    parser.add_argument("--height", type=int, default=None)
    parser.add_argument("--fps", type=int, default=None)
    parser.add_argument("--crf", type=int, default=18)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Local readiness check only; no provider/TTS/render work")
    mode.add_argument("--execute", action="store_true", help="Run all stages after explicit confirmation")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
        storyboard_path = Path(args.storyboard).resolve()
        if not storyboard_path.is_file():
            raise UnifiedVideoEngineError(f"Storyboard file does not exist: {storyboard_path}")
        if args.resume and not args.run_dir:
            raise UnifiedVideoEngineError("--resume requires an explicit --run-dir pointing to the original run folder.")
        if args.dry_run:
            print("KadrFarm Unified Video Engine V2 — DRY RUN")
            print(f"Storyboard: {storyboard_path}")
            issues = _check_readiness(storyboard_path, settings)
            for item in issues:
                print(item)
            blocking = _blocking_readiness_issues(issues)
            if blocking:
                print("READINESS: BLOCKED")
                return 2
            default_run = Path(args.run_dir).resolve() if args.run_dir else settings.output_dir / "unified_runs" / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            print(f"Run directory (will be created only on --execute): {default_run}")
            print("Stages: CP-05 Global+all Scenes -> CP-03 -> Kokoro measured WAV -> CP-06 -> CP-07 MP4+QC")
            primary = next((item for item in settings.providers if item.name == "primary"), None)
            print(f"Primary provider: {primary.base_url if primary else 'NOT CONFIGURED'}")
            print("Provider fallback: disabled")
            print("Automatic publication: disabled")
            print("DRY RUN PASS: no HTTP request, WAV synthesis, storyboard render or video output was started.")
            print("Note: Chromium was launched only for a local readiness smoke check and then closed.")
            return 0

        readiness = _check_readiness(storyboard_path, settings)
        blocked = _blocking_readiness_issues(readiness)
        if blocked:
            print("KadrFarm Unified Video Engine V2 — READINESS BLOCKED")
            for item in readiness:
                print(item)
            return 2
        run_dir = Path(args.run_dir).resolve() if args.run_dir else settings.output_dir / "unified_runs" / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        print("KadrFarm Unified Video Engine V2 — EXECUTE")
        print(f"Storyboard: {storyboard_path}")
        print(f"Run directory: {run_dir}")
        print("This runs Global Director plus one Scene Director call per storyboard scene, Kokoro WAV synthesis, CP-03, CP-06 and final MP4/QC.")
        print("MWS, Pixabay (if required), TTS model and local rendering may consume provider quota, bandwidth and local resources.")
        print(f"To continue, type exactly: {CONFIRMATION_PHRASE}")
        if input("> ").strip() != CONFIRMATION_PHRASE:
            print("Cancelled; no production request was started.")
            return 1
        report = run_full_workflow(
            storyboard_path=storyboard_path,
            run_dir=run_dir,
            settings=settings,
            reference_values_path=Path(args.reference_values).resolve() if args.reference_values else None,
            width=args.width, height=args.height, fps=args.fps,
            crf=args.crf,
            resume=args.resume,
        )
        print("\nKADRFARM FULL WORKFLOW COMPLETE")
        for key in ("video", "duration_sec", "scene_count", "shot_count", "speech_unit_count", "contact_sheet", "audit", "release_gate", "release_status"):
            print(f"{key}: {report.get(key)}")
        return 0
    except KeyboardInterrupt:
        print("Stopped. The run journal and successful checkpoints are preserved.")
        return 130
    except Exception as exc:
        print(f"UNIFIED ENGINE ERROR: {type(exc).__name__}: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
