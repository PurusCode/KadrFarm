"""Whole-video visual-history design layer for the native graphics pilot.

This is an isolated design/compiler layer. It does not replace the frozen
Visual Story authoring contract, runtime VisualStoryPlan, CP-06 adapter, or any
renderer. It compiles an explicitly authored visual-history brief into the
existing runtime VisualStoryPlan after measured local WAV durations are known.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .visual_story_v2 import (
    Layer,
    Shot,
    SpeechAnchor,
    SpeechUnit,
    VisualEvent,
    VisualObject,
    VisualStoryPlan,
)


class StrictDesignModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class MotifDefinition(StrictDesignModel):
    """An explicitly authored recurring visual identity.

    Occurrence and motion thresholds are requirements of this particular
    design brief only. They are not global KadrFarm quotas or runtime rules.
    """

    continuity_id: str = Field(min_length=3, max_length=100)
    meaning: str = Field(min_length=5, max_length=400)
    min_occurrences: int = Field(default=1, ge=1, le=12)
    min_spatial_delta: float = Field(default=0.0, ge=0.0, le=1.0)


class MotionCue(StrictDesignModel):
    """A semantic event whose time is relative until measured WAV is supplied."""

    event_id: str = Field(min_length=2, max_length=100)
    target_id: str = Field(min_length=1, max_length=100)
    action: Literal["fade_in", "appear", "highlight", "move", "scale", "draw", "count_up", "update_text"]
    progress: float = Field(ge=0.0, le=0.90)
    duration_ratio: float = Field(default=0.18, gt=0.0, le=0.50)
    params: dict[str, Any] = Field(default_factory=dict)


class VisualBeat(StrictDesignModel):
    """One story beat: its exact narration, composition and semantic events."""

    beat_id: str = Field(min_length=2, max_length=80)
    speech_text: str = Field(min_length=12, max_length=1500)
    editorial_purpose: str = Field(min_length=5, max_length=500)
    visual_summary: str = Field(min_length=10, max_length=1500)
    relation_to_previous: Literal["introduces", "extends", "contrasts", "resolves", "callbacks"] = "introduces"
    objects: list[VisualObject] = Field(min_length=2, max_length=40)
    motion_cues: list[MotionCue] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_beat_references(self):
        ids = [obj.object_id for obj in self.objects]
        if len(ids) != len(set(ids)):
            raise ValueError(f"{self.beat_id}: duplicate visual object IDs")
        known = set(ids)
        for cue in self.motion_cues:
            if cue.target_id not in known:
                raise ValueError(
                    f"{self.beat_id}/{cue.event_id}: target {cue.target_id!r} is not in this beat"
                )
        return self


class VisualHistoryDesign(StrictDesignModel):
    """Whole-video visual arc, motif policy and scene-level compositions."""

    design_version: Literal["1.0"] = "1.0"
    title: str = Field(min_length=1, max_length=300)
    visual_thesis: str = Field(min_length=10, max_length=1000)
    arc_summary: str = Field(min_length=10, max_length=2000)
    width: int = Field(default=1920, ge=320, le=3840)
    height: int = Field(default=1080, ge=240, le=2160)
    fps: int = Field(default=25, ge=1, le=60)
    background: str = "#0B1422"
    safe_area_margin: float = Field(default=0.055, ge=0.03, le=0.12)
    style: dict[str, Any] = Field(default_factory=dict)
    motifs: list[MotifDefinition] = Field(default_factory=list, max_length=20)
    beats: list[VisualBeat] = Field(min_length=8, max_length=12)
    min_motion_events_per_beat: int = Field(default=0, ge=0, le=10)

    @model_validator(mode="after")
    def validate_whole_design(self):
        beat_ids = [beat.beat_id for beat in self.beats]
        if len(beat_ids) != len(set(beat_ids)):
            raise ValueError("Visual history contains duplicate beat_id values")

        declared = {item.continuity_id: item for item in self.motifs}
        if len(declared) != len(self.motifs):
            raise ValueError("Visual history contains duplicate continuity_id values")

        occurrences: dict[str, list[tuple[str, VisualObject]]] = defaultdict(list)
        for beat in self.beats:
            animated = sum(
                cue.action in {"move", "scale", "draw", "highlight", "count_up", "update_text"}
                for cue in beat.motion_cues
            )
            if animated < self.min_motion_events_per_beat:
                raise ValueError(
                    f"{beat.beat_id}: requires {self.min_motion_events_per_beat} non-fade motion event(s); got {animated}"
                )
            for obj in beat.objects:
                if obj.kind in {"image", "video"}:
                    raise ValueError(
                        f"{beat.beat_id}/{obj.object_id}: native-only visual history cannot contain {obj.kind}"
                    )
                if obj.continuity_id:
                    if obj.continuity_id not in declared:
                        raise ValueError(
                            f"{beat.beat_id}/{obj.object_id}: undeclared continuity_id {obj.continuity_id!r}"
                        )
                    occurrences[obj.continuity_id].append((beat.beat_id, obj))

        for continuity_id, definition in declared.items():
            states = occurrences.get(continuity_id, [])
            if len(states) < definition.min_occurrences:
                raise ValueError(
                    f"Motif {continuity_id!r} occurs {len(states)} time(s); "
                    f"this design brief requires {definition.min_occurrences}"
                )
            kinds = {obj.kind for _beat_id, obj in states}
            if len(kinds) > 1:
                raise ValueError(
                    f"Motif {continuity_id!r} changes runtime kind across beats: {sorted(kinds)}"
                )
            if definition.min_spatial_delta > 0 and len(states) > 1:
                xs = [float(obj.layer.x) for _beat_id, obj in states]
                ys = [float(obj.layer.y) for _beat_id, obj in states]
                travel = max(max(xs) - min(xs), max(ys) - min(ys))
                if travel + 1e-9 < definition.min_spatial_delta:
                    raise ValueError(
                        f"Motif {continuity_id!r} does not evolve spatially enough: "
                        f"{travel:.3f} < {definition.min_spatial_delta:.3f}"
                    )
        return self


def _duration_for_cue(
    speech_duration_sec: float,
    cue: MotionCue,
    fps: int,
) -> tuple[float, float]:
    """Resolve relative motion intent against measured WAV duration.

    The compiler reserves at least one frame plus a small guard before the
    speech-unit boundary. It never estimates speech duration from text length.
    """
    if speech_duration_sec <= 0:
        raise ValueError("Measured speech duration must be positive")
    start = speech_duration_sec * float(cue.progress)
    available = speech_duration_sec - start - (1.0 / fps) - 0.04
    requested = speech_duration_sec * float(cue.duration_ratio)
    duration = min(max(0.16, requested), available)
    if duration < 0.12:
        raise ValueError(
            f"{cue.event_id}: insufficient measured speech time for authored event "
            f"(duration={speech_duration_sec:.3f}s, progress={cue.progress:.3f})"
        )
    return round(start, 4), round(duration, 4)


def compile_visual_history_design(
    design: VisualHistoryDesign,
    audio_rows: list[dict[str, Any]],
    *,
    audio_dir_name: str = "audio",
) -> tuple[VisualStoryPlan, dict[str, Any]]:
    """Compile an authored whole-video design into the existing runtime V2 plan.

    ``audio_rows`` must contain measured, SHA-256-verified local WAV metadata in
    beat order. The returned plan is still the existing VisualStoryPlan 2.0;
    no renderer or authoring contract is changed here.
    """
    if len(audio_rows) != len(design.beats):
        raise ValueError(
            f"Expected {len(design.beats)} measured audio rows, got {len(audio_rows)}"
        )

    speech_units: list[SpeechUnit] = []
    shots: list[Shot] = []
    cursor = 0
    action_counts: Counter[str] = Counter()
    global_event_count = 0
    for index, (beat, row) in enumerate(zip(design.beats, audio_rows), start=1):
        filename = str(row.get("file") or "").strip()
        digest = str(row.get("file_sha256") or row.get("sha256") or "").strip()
        try:
            speech_duration = float(row.get("duration_seconds") or row.get("duration_sec") or 0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{beat.beat_id}: invalid measured WAV duration") from exc
        if not filename or "/" in filename or "\\" in filename or filename in {".", ".."}:
            raise ValueError(f"{beat.beat_id}: audio row must contain a safe local filename")
        if len(digest) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in digest):
            raise ValueError(f"{beat.beat_id}: audio row must contain a SHA-256 hash")
        if speech_duration <= 0:
            raise ValueError(f"{beat.beat_id}: audio duration must be positive")

        unit_id = f"history_v1_u{index:02d}"
        text = beat.speech_text + (" " if index < len(design.beats) else "")
        speech_units.append(SpeechUnit(
            unit_id=unit_id,
            text=text,
            char_start=cursor,
            char_end=cursor + len(text),
            wav_path=f"{audio_dir_name}/{filename}",
            sha256=digest.lower(),
        ))
        cursor += len(text)

        events: list[VisualEvent] = []
        for cue in beat.motion_cues:
            offset_sec, duration_sec = _duration_for_cue(speech_duration, cue, design.fps)
            events.append(VisualEvent(
                event_id=cue.event_id,
                target_id=cue.target_id,
                action=cue.action,
                anchor=SpeechAnchor(unit_id=unit_id, offset_sec=offset_sec),
                duration_sec=duration_sec,
                params=dict(cue.params),
            ))
            action_counts[cue.action] += 1
            global_event_count += 1

        shots.append(Shot(
            shot_id=f"history_{beat.beat_id}",
            editorial_purpose=beat.editorial_purpose,
            visual_summary=beat.visual_summary,
            speech_unit_ids=[unit_id],
            objects=beat.objects,
            events=events,
            relation_to_previous=beat.relation_to_previous,
            fallback_policy=[
                "render authored native HTML/SVG graphics only",
                "block rather than substitute external media",
            ],
        ))

    plan = VisualStoryPlan(
        title=design.title,
        width=design.width,
        height=design.height,
        fps=design.fps,
        background=design.background,
        style={
            **dict(design.style),
            "background": design.background,
            "safe_area_margin": design.safe_area_margin,
        },
        speech_units=speech_units,
        shots=shots,
    )

    motif_report: dict[str, Any] = {}
    for motif in design.motifs:
        states = [
            (beat.beat_id, obj)
            for beat in design.beats
            for obj in beat.objects
            if obj.continuity_id == motif.continuity_id
        ]
        xs = [float(obj.layer.x) for _beat_id, obj in states]
        ys = [float(obj.layer.y) for _beat_id, obj in states]
        motif_report[motif.continuity_id] = {
            "meaning": motif.meaning,
            "occurrences": [beat_id for beat_id, _obj in states],
            "occurrence_count": len(states),
            "kind": str(states[0][1].kind) if states else None,
            "position_range": {
                "x": [round(min(xs), 4), round(max(xs), 4)] if xs else None,
                "y": [round(min(ys), 4), round(max(ys), 4)] if ys else None,
            },
            "spatial_travel": round(max(max(xs) - min(xs), max(ys) - min(ys)), 4) if xs else 0.0,
            "brief_requirement": {
                "min_occurrences": motif.min_occurrences,
                "min_spatial_delta": motif.min_spatial_delta,
            },
            "status": "passed",
        }

    report = {
        "schema_version": "1.0",
        "design_version": design.design_version,
        "title": design.title,
        "visual_thesis": design.visual_thesis,
        "arc_summary": design.arc_summary,
        "scope": {
            "native_graphics_only": True,
            "external_media_allowed": False,
            "renderer": "existing Professional Browser Renderer V2",
            "runtime_contract": "existing VisualStoryPlan 2.0",
            "timing_source": "measured local WAV durations",
            "production_pipeline_modified": False,
            "cp06_authoring_adapter_used": False,
        },
        "beat_count": len(design.beats),
        "speech_unit_count": len(speech_units),
        "object_count": sum(len(beat.objects) for beat in design.beats),
        "event_count": global_event_count,
        "event_counts_by_action": dict(sorted(action_counts.items())),
        "motifs_are_brief_specific_not_global_quotas": True,
        "motifs": motif_report,
        "beats": [
            {
                "beat_id": beat.beat_id,
                "shot_id": f"history_{beat.beat_id}",
                "relation_to_previous": beat.relation_to_previous,
                "editorial_purpose": beat.editorial_purpose,
                "visual_summary": beat.visual_summary,
                "continuity_ids": sorted({obj.continuity_id for obj in beat.objects if obj.continuity_id}),
                "motion_intents": [
                    {"event_id": cue.event_id, "target_id": cue.target_id,
                     "action": cue.action, "relative_progress": cue.progress}
                    for cue in beat.motion_cues
                ],
            }
            for beat in design.beats
        ],
        "status": "compiled",
    }
    return plan, report


__all__ = [
    "MotifDefinition",
    "MotionCue",
    "VisualBeat",
    "VisualHistoryDesign",
    "compile_visual_history_design",
]
