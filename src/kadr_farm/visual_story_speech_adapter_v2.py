"""Deterministic Kokoro speech segmentation for Visual Story authoring V2.

Each speech anchor starts a separately synthesized WAV unit. Text between
anchors remains in the preceding unit, so there is no proportional character-
to-time guess and no external forced aligner is required. The unit boundaries
are authored speech anchors; actual unit durations are measured from PCM WAV.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .visual_story_contract_v2 import SceneCompositionPlan
from .visual_story_contract_v2.validation import validate_scene_plan_coverage
from .visual_story_execution_plan_compiler_v2 import sha256_model
from .visual_story_runtime_adapter_v2 import (
    AnchorAlignment,
    MeasuredSpeechUnit,
    ShotSpeechAllocation,
    SpeechAlignmentManifest,
    _canonical_storyboard_sha256,
)


class SpeechAdapterError(ValueError):
    """The authoring speech anchors cannot be converted into safe TTS units."""


@dataclass(frozen=True)
class SpeechSegmentSpec:
    scene_id: str
    shot_id: str
    unit_id: str
    char_start: int
    char_end: int
    text: str
    anchor_id: str | None
    segment_kind: str = "speech"


@dataclass(frozen=True)
class SpeechBlueprint:
    segments: tuple[SpeechSegmentSpec, ...]
    shot_allocations: tuple[ShotSpeechAllocation, ...]
    anchor_to_unit: Mapping[str, str]
    storyboard_sha256: str
    scene_plan_sha256: Mapping[str, str]


def _unit_id(scene_id: str, char_start: int, char_end: int, text: str, kind: str) -> str:
    raw = f"{scene_id}\0{char_start}\0{char_end}\0{kind}\0{text}".encode("utf-8")
    return "speech_" + hashlib.sha256(raw).hexdigest()[:20]


def _contains_spoken_word(value: str) -> bool:
    return bool(re.search(r"[0-9A-Za-zА-Яа-яЁё]", value))


def build_speech_blueprint(
    storyboard: Mapping[str, Any],
    scene_plans: Sequence[SceneCompositionPlan | Mapping[str, Any]],
) -> SpeechBlueprint:
    """Partition exact scene text at director-authored speech anchor starts.

    Anchors must be non-overlapping and move monotonically through shot order.
    A leading spoken prelude is synthesized as a separate unit assigned to the
    first shot. Whitespace-only prelude is kept at the beginning of that shot's
    first anchor unit; normalization strips only that leading whitespace.
    """
    try:
        plans = [p if isinstance(p, SceneCompositionPlan) else SceneCompositionPlan.model_validate(p) for p in scene_plans]
        scenes = storyboard.get("scenes")
        if not isinstance(scenes, list):
            raise SpeechAdapterError("storyboard must contain a scenes list")
        validate_scene_plan_coverage(plans, scenes)
    except SpeechAdapterError:
        raise
    except Exception as exc:
        raise SpeechAdapterError(f"speech blueprint input validation failed: {exc}") from exc

    all_segments: list[SpeechSegmentSpec] = []
    all_allocations: list[ShotSpeechAllocation] = []
    anchor_to_unit: dict[str, str] = {}

    for scene, plan in zip(scenes, plans):
        scene_id = str(scene.get("id", scene.get("scene_id", "")))
        source = str(scene.get("voice_text", ""))
        shot_order = {shot.shot_id: index for index, shot in enumerate(plan.shots)}
        anchor_rows: list[tuple[int, int, str, str]] = []
        for shot in plan.shots:
            for anchor in shot.speech_anchors:
                anchor_rows.append((anchor.char_start, anchor.char_end, shot.shot_id, anchor.anchor_id))
        anchor_rows.sort(key=lambda row: (row[0], row[1]))
        if not anchor_rows:
            raise SpeechAdapterError(f"{scene_id}: no speech anchors; cannot establish exact shot timing")

        previous_end = 0
        previous_shot_index = -1
        for start, end, shot_id, anchor_id in anchor_rows:
            if start < previous_end:
                raise SpeechAdapterError(f"{scene_id}/{anchor_id}: speech anchors overlap")
            if not _contains_spoken_word(source[start:end]):
                raise SpeechAdapterError(
                    f"{scene_id}/{anchor_id}: speech anchor excerpt contains no spoken word or number"
                )
            if shot_order[shot_id] < previous_shot_index:
                raise SpeechAdapterError(
                    f"{scene_id}/{anchor_id}: speech anchors return to an earlier shot; "
                    "the runtime renderer requires contiguous shot intervals"
                )
            previous_end = end
            previous_shot_index = shot_order[shot_id]

        shot_units: dict[str, list[str]] = {shot.shot_id: [] for shot in plan.shots}
        local_segments: list[SpeechSegmentSpec] = []

        first_start, _first_end, first_shot, _first_anchor = anchor_rows[0]
        if first_start > 0:
            prelude = source[:first_start]
            if _contains_spoken_word(prelude):
                unit_id = _unit_id(scene_id, 0, first_start, prelude, "prelude")
                local_segments.append(SpeechSegmentSpec(
                    scene_id, first_shot, unit_id, 0, first_start, prelude, None, "speech",
                ))
                shot_units[first_shot].append(unit_id)
            elif prelude.isspace():
                # Leading whitespace is folded into the first anchor unit below.
                pass
            else:
                # Punctuation-only prelude is kept as a measured pause unit. It
                # will be rendered as real PCM silence, not a guessed time offset.
                unit_id = _unit_id(scene_id, 0, first_start, prelude, "pause")
                local_segments.append(SpeechSegmentSpec(
                    scene_id, first_shot, unit_id, 0, first_start, prelude, None, "pause",
                ))
                shot_units[first_shot].append(unit_id)

        for index, (anchor_start, anchor_end, shot_id, anchor_id) in enumerate(anchor_rows):
            segment_start = anchor_start
            if index == 0 and first_start > 0 and source[:first_start].isspace():
                segment_start = 0
            segment_end = anchor_rows[index + 1][0] if index + 1 < len(anchor_rows) else len(source)
            if segment_end <= anchor_start:
                raise SpeechAdapterError(f"{scene_id}/{anchor_id}: anchor start has no following source characters")
            text = source[segment_start:segment_end]
            if not text.strip():
                raise SpeechAdapterError(f"{scene_id}/{anchor_id}: speech unit is empty after whitespace normalization")
            unit_id = _unit_id(scene_id, segment_start, segment_end, text, "anchor")
            local_segments.append(SpeechSegmentSpec(
                scene_id, shot_id, unit_id, segment_start, segment_end, text, anchor_id, "speech",
            ))
            shot_units[shot_id].append(unit_id)
            anchor_to_unit[anchor_id] = unit_id

        # All authored shots must receive a contiguous, non-empty audio interval.
        for shot in plan.shots:
            if not shot_units[shot.shot_id]:
                raise SpeechAdapterError(
                    f"{scene_id}/{shot.shot_id}: shot has no speech units after anchor segmentation"
                )
            all_allocations.append(ShotSpeechAllocation(
                scene_id=scene_id, shot_id=shot.shot_id, unit_ids=list(shot_units[shot.shot_id]),
            ))
        flattened = [unit for shot in plan.shots for unit in shot_units[shot.shot_id]]
        chronological = [segment.unit_id for segment in local_segments]
        if flattened != chronological:
            raise SpeechAdapterError(
                f"{scene_id}: speech anchors do not create contiguous speech ranges by shot order"
            )
        all_segments.extend(local_segments)

    return SpeechBlueprint(
        segments=tuple(all_segments),
        shot_allocations=tuple(all_allocations),
        anchor_to_unit=anchor_to_unit,
        storyboard_sha256=_canonical_storyboard_sha256(storyboard),
        scene_plan_sha256={plan.scene_id: sha256_model(plan) for plan in plans},
    )


def _pause_seconds(text: str) -> float:
    tail = text.rstrip()
    if not tail:
        return 0.08
    char = tail[-1]
    if char in ".!?…。！？":
        return 0.28
    if char in ",;:—–":
        return 0.16
    return 0.09


def _write_padded_wav(source: Path, destination: Path, pause_seconds: float) -> tuple[float, str]:
    from .visual_execution_v2 import sha256_file

    destination.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(source), "rb") as reader:
        params = reader.getparams()
        frames = reader.getnframes()
        audio = reader.readframes(frames)
    if (
        params.framerate != 24000
        or params.nchannels != 1
        or params.sampwidth != 2
        or params.comptype != "NONE"
        or frames <= 0
    ):
        raise SpeechAdapterError(
            f"Kokoro WAV must be non-empty 24 kHz mono PCM16; got "
            f"rate={params.framerate}, channels={params.nchannels}, "
            f"sample_width={params.sampwidth}, compression={params.comptype}"
        )
    pause_frames = max(0, round(float(params.framerate) * pause_seconds))
    silence = b"\x00" * pause_frames * params.nchannels * params.sampwidth
    with wave.open(str(destination), "wb") as writer:
        writer.setnchannels(params.nchannels)
        writer.setsampwidth(params.sampwidth)
        writer.setframerate(params.framerate)
        writer.setcomptype(params.comptype, params.compname)
        writer.writeframes(audio)
        if silence:
            writer.writeframes(silence)
    duration = (frames + pause_frames) / float(params.framerate)
    return duration, sha256_file(destination)


def _write_pause_wav(destination: Path, duration_seconds: float, *, sample_rate: int = 24000) -> tuple[float, str]:
    from .visual_execution_v2 import sha256_file

    destination.parent.mkdir(parents=True, exist_ok=True)
    frames = max(1, round(sample_rate * duration_seconds))
    with wave.open(str(destination), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(b"\x00\x00" * frames)
    return frames / sample_rate, sha256_file(destination)


def synthesize_speech_alignment_manifest(
    *,
    settings: Any,
    storyboard: Mapping[str, Any],
    scene_plans: Sequence[SceneCompositionPlan | Mapping[str, Any]],
    output_dir: str | Path,
    speed: float | None = None,
) -> tuple[SpeechAlignmentManifest, SpeechBlueprint]:
    """Synthesize blueprint segments using Kokoro and return measured WAV manifest.

    The TTS engine creates one WAV for each anchor-led segment. Punctuation
    pauses are appended as PCM silence, then the final WAV duration and SHA256
    are measured from the exact files consumed by the Professional Pipeline.
    """
    from .kokoro_engine import synthesize_kokoro
    from .text_normalization import normalize_for_speech
    from .visual_execution_v2 import sha256_file

    blueprint = build_speech_blueprint(storyboard, scene_plans)
    out_dir = Path(output_dir).resolve()
    engine_dir = out_dir / "kokoro_units"
    final_dir = out_dir / "measured_units"
    engine_dir.mkdir(parents=True, exist_ok=True)
    final_dir.mkdir(parents=True, exist_ok=True)

    prepared: list[tuple[str, dict[str, Any], str, str]] = []
    normalized_by_id: dict[str, str] = {}
    pause_segments: list[SpeechSegmentSpec] = []
    for segment in blueprint.segments:
        normalized = normalize_for_speech(segment.text)
        if not normalized:
            raise SpeechAdapterError(
                f"{segment.scene_id}/{segment.unit_id}: text becomes empty after Kokoro normalization"
            )
        if segment.segment_kind == "pause" or not _contains_spoken_word(normalized):
            pause_segments.append(segment)
            continue
        normalized_by_id[segment.unit_id] = normalized
        prepared.append((
            segment.unit_id,
            {"heading": f"{segment.scene_id}/{segment.shot_id}"},
            segment.text,
            normalized,
        ))

    tts_manifest: dict[str, Any] = {"status": "complete", "blocks": []}
    if prepared:
        tts_manifest = synthesize_kokoro(
            settings, prepared, engine_dir,
            speed=float(speed if speed is not None else settings.tts_speed),
        )
    if tts_manifest.get("status") != "complete":
        raise SpeechAdapterError("Kokoro synthesis did not complete every speech segment")
    tts_rows = {str(row.get("id")): row for row in tts_manifest.get("blocks", [])}

    final_units: list[MeasuredSpeechUnit] = []
    for segment in blueprint.segments:
        destination = final_dir / f"{segment.unit_id}.wav"
        if segment in pause_segments:
            duration, digest = _write_pause_wav(destination, _pause_seconds(segment.text))
        else:
            row = tts_rows.get(segment.unit_id)
            if not row:
                raise SpeechAdapterError(f"Kokoro manifest is missing segment {segment.unit_id}")
            source_path = (engine_dir / str(row.get("file", ""))).resolve()
            if engine_dir.resolve() not in source_path.parents or not source_path.is_file():
                raise SpeechAdapterError(f"Kokoro WAV path is missing or escapes its cache: {source_path}")
            duration, digest = _write_padded_wav(source_path, destination, _pause_seconds(segment.text))
        final_units.append(MeasuredSpeechUnit(
            scene_id=segment.scene_id,
            unit_id=segment.unit_id,
            char_start=segment.char_start,
            char_end=segment.char_end,
            text=segment.text,
            wav_path=str(destination),
            sha256=digest,
            duration_sec=duration,
        ))

    anchor_alignments = [
        AnchorAlignment(anchor_id=anchor_id, unit_id=unit_id, offset_sec=0.0, method="unit_start")
        for anchor_id, unit_id in blueprint.anchor_to_unit.items()
    ]
    manifest = SpeechAlignmentManifest(
        storyboard_sha256=blueprint.storyboard_sha256,
        units=final_units,
        anchor_alignments=anchor_alignments,
        shot_allocations=list(blueprint.shot_allocations),
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "speech_alignment_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest.model_dump(mode="json"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return manifest, blueprint
