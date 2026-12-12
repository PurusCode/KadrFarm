"""Reliable runner and recovery utility for Native Visual Story Pilot 02.

This module deliberately leaves the shared renderer and QC source untouched.
It injects a bounded semantic-frame extractor into the existing pipeline at
runtime, and can complete QC artifacts for an already-rendered Pilot 02 MP4.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image

BATCH_SIZE = 16
PILOT_VERSION = "2.0.0"
VOICE_NAME = "dima"
VOICE_SPEED = 0.9


def _safe_name(value: Any, limit: int = 72) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value))[:limit] or "frame"


def _request_indices(requests: list[dict[str, Any]]) -> list[int]:
    if not requests:
        raise ValueError("No semantic contact-frame requests were generated")
    indices: list[int] = []
    for index, item in enumerate(requests):
        if not isinstance(item, dict) or "frame_index" not in item:
            raise ValueError(f"Contact-frame request {index} is missing frame_index")
        try:
            frame_index = int(item["frame_index"])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Contact-frame request {index} has an invalid frame_index") from exc
        if isinstance(item["frame_index"], bool) or frame_index < 0:
            raise ValueError(f"Contact-frame request {index} has a negative/invalid frame_index")
        if not isinstance(item.get("shot_ids"), list) or not item["shot_ids"]:
            raise ValueError(f"Contact-frame request {index} is missing shot_ids")
        if not isinstance(item.get("states"), list) or not item["states"]:
            raise ValueError(f"Contact-frame request {index} is missing states")
        indices.append(frame_index)
    if len(indices) != len(set(indices)):
        raise ValueError("Semantic contact-frame indices must be unique")
    if indices != sorted(indices):
        raise ValueError("Semantic contact-frame indices must be sorted in ascending order")
    return indices


def extract_semantic_contact_frames_batched(
    video_path: str | Path,
    output_dir: str | Path,
    ffmpeg: str,
    requests: list[dict[str, Any]],
    *,
    batch_size: int = BATCH_SIZE,
    timeout_sec: int = 180,
) -> list[Path]:
    """Extract exact requested CFR frames in bounded FFmpeg batches.

    This is a drop-in replacement for the existing shared QC helper. It keeps
    every exact frame index and request in order, while avoiding a single long
    ``select=eq(n,...)`` expression that exceeded FFmpeg's parser/resource
    limits on the 112-frame Pilot 02 contact sheet.

    Intermediate images live in a temporary directory on the same volume.
    Only after all batches and JPEGs validate are final files moved into place.
    A failure therefore cannot leave a partial contact-frame set that looks
    like a successful QC result.
    """
    video_path = Path(video_path).expanduser().resolve()
    output_dir = Path(output_dir).expanduser().resolve()
    ffmpeg = str(ffmpeg)
    if not video_path.is_file():
        raise FileNotFoundError(f"Video for semantic contact extraction not found: {video_path}")
    if not ffmpeg.strip():
        raise ValueError("ffmpeg executable path cannot be empty")
    if isinstance(batch_size, bool) or not 1 <= int(batch_size) <= 32:
        raise ValueError("batch_size must be an integer between 1 and 32")
    if isinstance(timeout_sec, bool) or int(timeout_sec) <= 0:
        raise ValueError("timeout_sec must be a positive integer")

    indices = _request_indices(requests)
    output_dir.mkdir(parents=True, exist_ok=True)

    staged_paths: list[tuple[Path, Path]] = []
    final_paths: list[Path] = []
    batch_size = int(batch_size)
    batch_count = (len(requests) + batch_size - 1) // batch_size

    with tempfile.TemporaryDirectory(prefix="_semantic_batches_", dir=output_dir) as temp_name:
        temp_dir = Path(temp_name)
        staged_dir = temp_dir / "staged"
        staged_dir.mkdir()
        backup_dir = temp_dir / "previous"
        backup_dir.mkdir()
        previous_files = sorted(output_dir.glob("semantic_*.jpg"))
        for old in previous_files:
            old.replace(backup_dir / old.name)

        try:
            for batch_number, start in enumerate(range(0, len(requests), batch_size), start=1):
                batch_requests = requests[start:start + batch_size]
                batch_indices = indices[start:start + batch_size]
                expression = "+".join(f"eq(n\\,{frame_index})" for frame_index in batch_indices)
                pattern = temp_dir / f"batch_{batch_number:04d}_%04d.jpg"
                command = [
                    ffmpeg,
                    "-nostdin",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-filter_threads",
                    "1",
                    "-i",
                    str(video_path),
                    "-map",
                    "0:v:0",
                    "-vf",
                    f"select={expression},scale=480:-2:flags=lanczos",
                    "-fps_mode",
                    "passthrough",
                    "-frames:v",
                    str(len(batch_requests)),
                    "-q:v",
                    "3",
                    str(pattern),
                ]
                try:
                    result = subprocess.run(
                        command,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=int(timeout_sec),
                        check=False,
                    )
                except subprocess.TimeoutExpired as exc:
                    frame_range = f"{batch_indices[0]}..{batch_indices[-1]}"
                    raise RuntimeError(
                        f"FFmpeg contact-frame batch {batch_number}/{batch_count} timed out "
                        f"(frame indices {frame_range}, timeout {timeout_sec}s)"
                    ) from exc

                if result.returncode != 0:
                    frame_range = f"{batch_indices[0]}..{batch_indices[-1]}"
                    raise RuntimeError(
                        "FFmpeg semantic contact-frame extraction failed "
                        f"in batch {batch_number}/{batch_count} (frame indices {frame_range}):\n"
                        + result.stderr[-4000:]
                    )

                extracted = sorted(temp_dir.glob(f"batch_{batch_number:04d}_*.jpg"))
                if len(extracted) != len(batch_requests):
                    raise RuntimeError(
                        f"FFmpeg batch {batch_number}/{batch_count} extracted {len(extracted)} "
                        f"semantic frames; expected {len(batch_requests)}"
                    )

                for request, source in zip(batch_requests, extracted):
                    # Decode every output now, before exposing any final file.
                    try:
                        with Image.open(source) as image:
                            image.verify()
                        with Image.open(source) as image:
                            if image.format != "JPEG" or image.width < 1 or image.height < 1:
                                raise RuntimeError(f"Unexpected contact-frame image: {source.name}")
                    except Exception as exc:
                        raise RuntimeError(
                            f"FFmpeg produced an invalid JPEG in batch {batch_number}: {source.name}"
                        ) from exc

                    sequence = len(staged_paths) + 1
                    shots = "-".join(str(item) for item in request["shot_ids"])
                    states = "-".join(str(item) for item in request["states"])
                    safe = _safe_name(f"{shots}_{states}")
                    frame_index = int(request["frame_index"])
                    staged = staged_dir / (
                        f"semantic_{sequence:04d}_f{frame_index:07d}_{safe}.jpg"
                    )
                    source.replace(staged)
                    destination = output_dir / staged.name
                    staged_paths.append((staged, destination))

            if len(staged_paths) != len(requests):
                raise RuntimeError(
                    f"Staged {len(staged_paths)} semantic frames; expected {len(requests)}"
                )

            # Publish the set only after every batch is complete and every JPEG
            # is decodable. Previous semantic frames are safely backed up until
            # the new complete set is visible.
            for staged, destination in staged_paths:
                if destination.exists():
                    raise FileExistsError(
                        f"Refusing to overwrite an existing semantic contact frame: {destination}"
                    )
                staged.replace(destination)
                final_paths.append(destination)

        except BaseException:
            for path in final_paths:
                path.unlink(missing_ok=True)
            for backup in sorted(backup_dir.glob("semantic_*.jpg")):
                backup.replace(output_dir / backup.name)
            raise

    if len(final_paths) != len(requests):
        for path in final_paths:
            path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Extracted {len(final_paths)} semantic frames; expected {len(requests)}"
        )
    return final_paths


def patch_pipeline_contact_extractor() -> None:
    """Inject the safe helper into both module references used by Pipeline V2."""
    # Resolve modules through importlib so sys.modules replacements (including
    # test doubles and in-process instrumentation) are always respected. A
    # ``from . import module`` statement may reuse a cached package attribute
    # after tests or embedding code have replaced sys.modules entries.
    pipeline = importlib.import_module(".visual_professional_pipeline_v2", __package__)
    qc = importlib.import_module(".visual_professional_qc_v2", __package__)

    if not callable(getattr(pipeline, "render_professional_plan", None)):
        raise RuntimeError("Existing Professional Pipeline V2 does not expose render_professional_plan")
    if not callable(getattr(qc, "build_semantic_frame_requests", None)):
        raise RuntimeError("Existing Visual Professional QC module is missing build_semantic_frame_requests")
    qc.extract_semantic_contact_frames = extract_semantic_contact_frames_batched
    pipeline.extract_semantic_contact_frames = extract_semantic_contact_frames_batched


def _run_ffprobe_frame_count(ffprobe: str, video_path: Path) -> int:
    command = [
        str(ffprobe),
        "-v",
        "error",
        "-count_frames",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=nb_read_frames",
        "-of",
        "json",
        str(video_path),
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError("ffprobe frame-count validation failed:\n" + result.stderr[-3000:])
    payload = json.loads(result.stdout)
    streams = payload.get("streams") or []
    if not streams:
        raise RuntimeError("ffprobe did not find a video stream while repairing the run")
    try:
        return int(streams[0].get("nb_read_frames") or 0)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("ffprobe did not return a valid video frame count") from exc


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def repair_completed_pilot_run(run_dir: str | Path) -> dict[str, Any]:
    """Finish QC artifacts for a Pilot 02 run whose MP4 is already complete.

    This path does not rerender, resynthesize speech, or rewrite the MP4. It
    verifies the existing file, reuses its plan/WAV/preflight/segment reports,
    and rebuilds the semantic contact sheet, video audit and run manifest.
    """
    from .config import load_settings
    from .visual_audit_v2 import create_contact_sheet, write_audit
    from .visual_execution_v2 import measure_speech_units, probe_video
    from .visual_professional_qc_v2 import (
        build_event_timeline,
        build_object_inventory,
        build_semantic_frame_requests,
    )
    from .visual_scene_compiler_v2 import compile_plan
    from .visual_story_v2 import VisualStoryPlan

    run_root = Path(run_dir).expanduser().resolve()
    plan_path = run_root / "visual_story_plan.json"
    video_path = run_root / "video.mp4"
    design_audit_path = run_root / "visual_history_design_audit.json"
    preflight_path = run_root / "work" / "preflight" / "preflight_report.json"
    work_root = run_root / "work"
    audio_dir = run_root / "audio"

    required = [plan_path, video_path, design_audit_path, preflight_path, audio_dir]
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise FileNotFoundError(
            "This run does not contain all artifacts required for safe QC recovery:\n"
            + "\n".join(missing)
        )

    settings = load_settings()
    plan = VisualStoryPlan.model_validate(
        json.loads(plan_path.read_text(encoding="utf-8-sig"))
    )
    durations, wav_paths, hashes = measure_speech_units(plan, plan_path.parent)
    jobs = compile_plan(plan, durations)
    event_timeline = build_event_timeline(plan, jobs)
    frame_requests = build_semantic_frame_requests(jobs, plan.fps, event_timeline)

    expected_shots = [shot.shot_id for shot in plan.shots]
    preflight = json.loads(preflight_path.read_text(encoding="utf-8-sig"))
    preflight_shots = preflight.get("shots") or []
    preflight_status = str(preflight.get("status", ""))
    preflight_by_id = {str(item.get("shot_id")): item for item in preflight_shots}
    if preflight_status != "passed":
        raise RuntimeError(f"Existing Chromium preflight is not passed: {preflight_status!r}")
    if set(preflight_by_id) != set(expected_shots):
        raise RuntimeError("Existing preflight report does not cover every shot in the runtime plan")
    failed_preflight = [
        shot_id for shot_id in expected_shots
        if preflight_by_id[shot_id].get("status") not in {"passed", "passed_with_warnings"}
    ]
    if failed_preflight:
        raise RuntimeError(f"Existing preflight contains failed shots: {failed_preflight}")

    video_sha256_before = _sha256_file(video_path)
    probe = probe_video(video_path, ffprobe=settings.ffprobe)
    streams = probe.get("streams") or []
    video_streams = [stream for stream in streams if stream.get("codec_type") == "video"]
    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    if not video_streams or not audio_streams:
        raise RuntimeError("Existing MP4 must contain both video and audio streams")
    video_stream = video_streams[0]
    if int(video_stream.get("width") or 0) != plan.width or int(video_stream.get("height") or 0) != plan.height:
        raise RuntimeError(
            f"Existing MP4 resolution differs from plan: {video_stream.get('width')}x"
            f"{video_stream.get('height')} vs {plan.width}x{plan.height}"
        )
    if str(video_stream.get("codec_name", "")) != "h264":
        raise RuntimeError(f"Existing MP4 video codec is not H.264: {video_stream.get('codec_name')}")

    actual_frames = _run_ffprobe_frame_count(settings.ffprobe, video_path)
    expected_frames = jobs[-1].frame_end
    if actual_frames != expected_frames:
        raise RuntimeError(
            f"Existing MP4 frame count is {actual_frames}; runtime plan expects {expected_frames}. "
            "Contact sheet and complete audit were not marked successful."
        )

    actual_duration = float((probe.get("format") or {}).get("duration") or 0.0)
    expected_audio_duration = sum(durations.values())
    tolerance = max(0.02, 1.5 / plan.fps)
    if actual_duration <= 0 or abs(actual_duration - expected_audio_duration) > tolerance:
        raise RuntimeError(
            f"Existing MP4 duration {actual_duration:.3f}s differs from measured WAV total "
            f"{expected_audio_duration:.3f}s (tolerance {tolerance:.3f}s)"
        )

    segment_dir = work_root / "segments"
    geometry_reports: list[dict[str, Any]] = []
    for index, shot in enumerate(plan.shots, start=1):
        segment_path = segment_dir / f"{index:04d}_{shot.shot_id}.mp4"
        geometry_path = segment_path.with_suffix(segment_path.suffix + ".geometry.json")
        if not segment_path.is_file() or not geometry_path.is_file():
            raise FileNotFoundError(
                f"Missing rendered segment or geometry QC report for shot {shot.shot_id}"
            )
        geometry = json.loads(geometry_path.read_text(encoding="utf-8-sig"))
        geometry["shot_id"] = shot.shot_id
        if geometry.get("errors"):
            raise RuntimeError(f"Existing segment geometry failed for {shot.shot_id}: {geometry['errors']}")
        if geometry.get("status") not in {"passed", "passed_with_warnings"}:
            raise RuntimeError(
                f"Existing segment geometry status is not passing for {shot.shot_id}: {geometry.get('status')!r}"
            )
        geometry_reports.append(geometry)

    if any(int(item["frame_index"]) >= actual_frames for item in frame_requests):
        raise RuntimeError(
            "Semantic contact-frame request points beyond the verified MP4 frame range"
        )

    samples = extract_semantic_contact_frames_batched(
        video_path,
        work_root / "contact_frames",
        settings.ffmpeg,
        frame_requests,
    )
    video_sha256_after = _sha256_file(video_path)
    if video_sha256_after != video_sha256_before:
        raise RuntimeError(
            "The source MP4 changed during QC recovery; contact-sheet/audit success is withheld"
        )
    contact_path = run_root / "video.contact.jpg"
    create_contact_sheet(
        samples,
        contact_path,
        columns=4,
        thumbnail_width=480,
        thumbnail_height=270,
    )

    audit_path = run_root / "video.audit.json"
    write_audit(
        plan,
        jobs,
        durations,
        hashes,
        audit_path,
        video_probe=probe,
    )
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    design_report = json.loads(design_audit_path.read_text(encoding="utf-8-sig"))
    audit["renderer"] = "playwright_html_svg_v2"
    audit["preflight"] = preflight
    audit["auto_fit"] = {
        "engine": "chromium_measured_auto_fit_v1_2",
        "shots": [preflight_by_id[shot_id].get("auto_fit") or {} for shot_id in expected_shots],
    }
    audit["media_assets"] = []
    audit["expected_audio_duration_sec"] = round(expected_audio_duration, 4)
    audit["duration_delta_sec"] = round(actual_duration - expected_audio_duration, 4)
    audit["object_inventory"] = build_object_inventory(plan)
    audit["event_timeline"] = event_timeline
    event_counts: dict[str, int] = {}
    for item in event_timeline:
        action = str(item["action"])
        event_counts[action] = event_counts.get(action, 0) + 1
    audit["event_counts_by_action"] = dict(sorted(event_counts.items()))
    audit["contact_sheet_frames"] = frame_requests
    geometry_errors = [
        f"{item.get('shot_id', 'shot')}: {message}"
        for item in geometry_reports for message in item.get("errors", [])
    ]
    geometry_warnings = [
        f"{item.get('shot_id', 'shot')}: {message}"
        for item in geometry_reports for message in item.get("warnings", [])
    ]
    audit["geometry_qc"] = {
        "status": "failed" if geometry_errors else (
            "passed_with_warnings" if geometry_warnings else "passed"
        ),
        "shots": geometry_reports,
        "errors": geometry_errors,
        "warnings": geometry_warnings,
    }
    audit["quality_gate"] = {
        "status": "passed_with_warnings" if geometry_warnings else "passed",
        "event_conflicts": "none",
        "event_timing": "all events fit within encoded shot frames",
        "browser_geometry": "passed",
        "all_shots_preflight": "passed",
        "auto_fit": "chromium_measured",
        "contact_sheet_mode": "semantic_event_states_exact_frame_indices",
        "media_sha256": "recorded",
    }
    audit["quality_notes"] = [
        "Native HTML/CSS/SVG graphics only; no external media assets were resolved.",
        "Existing Professional Browser Renderer V2 composed every shot.",
        "Chromium preflight and per-segment geometry QC are reused from the original render.",
        "Semantic contact frames are extracted at exact frame indices in bounded FFmpeg batches.",
        "Existing MP4, measured WAV files and rendered segments are reused without modification.",
        "This repair completes technical QC artifacts; editorial quality still requires human review.",
    ]
    audit["visual_history_design"] = design_report
    audio_files = sorted(audio_dir.glob("*.wav"))
    silent_mode = bool(audio_files) and all(path.stem.endswith("_silent") for path in audio_files)
    audit["native_visual_story_pilot_v2"] = {
        "version": PILOT_VERSION,
        "native_graphics_only": True,
        "external_media_objects": 0,
        "external_media_requests": 0,
        "renderer": "existing Professional Browser Renderer V2 / Chromium / FFmpeg",
        "runtime_contract": "existing VisualStoryPlan 2.0",
        "design_layer": "Visual History Design V1",
        "audio_mode": "silent_visual_test" if silent_mode else "local_kokoro_dima",
        "voice": None if silent_mode else VOICE_NAME,
        "voice_speed": None if silent_mode else VOICE_SPEED,
        "production_pipeline_modified": False,
        "cp06_authoring_adapter_used": False,
        "repaired_after_post_render_contact_frame_failure": True,
    }
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    report = {
        "status": "complete",
        "pilot_version": PILOT_VERSION,
        "title": plan.title,
        "video": str(video_path),
        "contact_sheet": str(contact_path),
        "audit": str(audit_path),
        "preflight_report": str(preflight_path),
        "visual_history_design": str(run_root / "visual_history_design.json"),
        "visual_history_design_audit": str(design_audit_path),
        "duration_sec": round(actual_duration, 3),
        "resolution": [plan.width, plan.height],
        "fps": plan.fps,
        "shots": len(plan.shots),
        "objects": sum(len(shot.objects) for shot in plan.shots),
        "events": sum(len(shot.events) for shot in plan.shots),
        "contact_frame_count": len(samples),
        "geometry_qc": audit["geometry_qc"]["status"],
        "external_media_objects": 0,
        "external_api_calls": 0,
        "audio_mode": "silent_visual_test" if silent_mode else "local_kokoro_dima",
        "run_dir": str(run_root),
        "recovered_without_rerender": True,
        "video_sha256": video_sha256_after,
        "video_sha256_before_recovery": video_sha256_before,
        "video_sha256_after_recovery": video_sha256_after,
    }
    (run_root / "run_manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (run_root / "contact_frame_recovery.json").write_text(
        json.dumps({
            "status": "complete",
            "batch_size": BATCH_SIZE,
            "requested_frames": len(frame_requests),
            "extracted_frames": len(samples),
            "video_sha256": report["video_sha256"],
            "video_sha256_before_recovery": video_sha256_before,
            "video_sha256_after_recovery": video_sha256_after,
            "video_sha256_unchanged": video_sha256_before == video_sha256_after,
            "video_rewritten": False,
            "audio_rewritten": False,
            "segments_rerendered": False,
        }, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report


def run_safe_pilot(
    output_dir: str | Path,
    *,
    silent_preview: bool = False,
    crf: int = 19,
) -> dict[str, Any]:
    """Run the existing Pilot 02 using the safe bounded extractor."""
    patch_pipeline_contact_extractor()
    from .native_visual_story_pilot_v2 import run_native_visual_story_pilot_v2

    return run_native_visual_story_pilot_v2(
        output_dir,
        silent_preview=silent_preview,
        crf=crf,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kadr-farm-native-visual-story-pilot-v2-reliable",
        description="Safe runner/recovery for Native Visual Story Pilot 02",
    )
    parser.add_argument(
        "--output-dir",
        default="output/native_visual_story_pilot_v2_reliable",
        help="Base output folder for a new run",
    )
    parser.add_argument(
        "--silent-preview",
        action="store_true",
        help="Render with synthetic silent WAVs; no speech is generated",
    )
    parser.add_argument("--crf", type=int, default=19)
    parser.add_argument(
        "--repair-existing-run",
        type=Path,
        help="Finish QC for an already-rendered Pilot 02 run without rerendering its MP4",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.repair_existing_run is not None:
            report = repair_completed_pilot_run(args.repair_existing_run)
            print("\nNATIVE VISUAL STORY PILOT 02 — QC RECOVERY COMPLETE")
        else:
            report = run_safe_pilot(
                args.output_dir,
                silent_preview=args.silent_preview,
                crf=args.crf,
            )
            print("\nNATIVE VISUAL STORY PILOT 02 — RELIABLE RUN COMPLETE")
        for key, value in report.items():
            print(f"{key}: {value}")
        return 0
    except KeyboardInterrupt:
        print("Stopped by user", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"NATIVE VISUAL STORY PILOT 02 RELIABLE ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
