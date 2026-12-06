"""CP-06 candidate: strict adapter from Visual Story authoring V2 to runtime V2.

This module is deliberately side-effect free. It never synthesizes speech,
reads audio files, downloads assets, or starts a renderer. The caller must pass
an explicit manifest produced by a measured TTS/alignment stage. Unsupported
editorial semantics are rejected rather than silently discarded.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import Field, ValidationError, model_validator

from .visual_capability_registry_v2 import (
    PROFESSIONAL_RENDERER_ID,
    REGISTRY_VERSION,
    get_renderer_capability,
    validate_shot_capabilities,
)
from .visual_story_contract_v2 import (
    ExecutionPlan,
    SceneCompositionPlan,
    VisualStoryPlan as AuthoringGlobalPlan,
    validate_visual_story_bundle,
)
from .visual_story_contract_v2.common import StrictModel, validate_exact_text_span
from .visual_story_execution_plan_compiler_v2 import sha256_model
from .visual_story_v2 import (
    Layer,
    Shot,
    SpeechAnchor as RuntimeSpeechAnchor,
    SpeechUnit as RuntimeSpeechUnit,
    VisualEvent as RuntimeVisualEvent,
    VisualObject as RuntimeVisualObject,
    VisualStoryPlan as RuntimeVisualStoryPlan,
)

ADAPTER_VERSION = "0.1.0-candidate"


class RuntimeAdapterError(ValueError):
    """The authoring bundle cannot be represented without semantic loss."""


class MeasuredSpeechUnit(StrictModel):
    """One independently synthesized WAV with exact source-text coverage."""

    scene_id: str
    unit_id: str
    char_start: int = Field(ge=0)
    char_end: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=5000)
    wav_path: str = Field(min_length=1, max_length=2000)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    duration_sec: float = Field(gt=0, le=3600)

    @model_validator(mode="after")
    def validate_span(self):
        if self.char_end <= self.char_start:
            raise ValueError("measured speech unit char_end must exceed char_start")
        if self.char_end - self.char_start != len(self.text):
            raise ValueError("measured speech unit range length must match text")
        if not math.isfinite(self.duration_sec):
            raise ValueError("measured speech unit duration must be finite")
        return self


class AnchorAlignment(StrictModel):
    """Measured position of one authoring speech anchor inside a WAV unit."""

    anchor_id: str
    unit_id: str
    offset_sec: float = Field(ge=0)
    method: Literal["unit_start", "forced_aligner", "human_review"]
    confidence: float | None = Field(default=None, ge=0, le=1)
    reviewed: bool = False

    @model_validator(mode="after")
    def validate_evidence(self):
        if not math.isfinite(self.offset_sec):
            raise ValueError("anchor offset must be finite")
        if self.method == "unit_start":
            if self.offset_sec != 0:
                raise ValueError("unit_start alignment must have offset_sec=0")
        elif self.method == "forced_aligner":
            if self.confidence is None or self.confidence < 0.85:
                raise ValueError("forced_aligner alignment requires confidence >= 0.85")
            if not self.reviewed:
                raise ValueError("forced_aligner alignment must be reviewed")
        elif self.method == "human_review" and not self.reviewed:
            raise ValueError("human_review alignment must set reviewed=true")
        return self


class ShotSpeechAllocation(StrictModel):
    """Exact ordered allocation of complete WAV units to one rendered shot."""

    scene_id: str
    shot_id: str
    unit_ids: list[str] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_unique_units(self):
        if len(self.unit_ids) != len(set(self.unit_ids)):
            raise ValueError("shot speech allocation contains duplicate unit_ids")
        return self


class SpeechAlignmentManifest(StrictModel):
    """Required evidence bridge between character spans and measured audio."""

    manifest_version: Literal["1.0"] = "1.0"
    storyboard_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    units: list[MeasuredSpeechUnit] = Field(min_length=1, max_length=5000)
    anchor_alignments: list[AnchorAlignment] = Field(min_length=1, max_length=10000)
    shot_allocations: list[ShotSpeechAllocation] = Field(min_length=1, max_length=5000)


class ResolvedReferenceValue(StrictModel):
    """Verified display/numeric value resolved from a trusted source ledger."""

    display_value: str = Field(min_length=1, max_length=500)
    label: str = Field(default="", max_length=500)
    numeric_value: float | None = None
    source_ref: str = Field(min_length=1, max_length=500)
    verified: bool = False

    @model_validator(mode="after")
    def validate_value(self):
        if not self.verified:
            raise ValueError("resolved reference values must be verified")
        if self.numeric_value is not None and not math.isfinite(self.numeric_value):
            raise ValueError("numeric_value must be finite")
        return self


class AdapterDiagnostic(StrictModel):
    code: str
    message: str
    scene_id: str | None = None
    shot_id: str | None = None
    object_id: str | None = None
    event_id: str | None = None


class RuntimeAdapterResult(StrictModel):
    adapter_version: str = ADAPTER_VERSION
    status: Literal["ready"] = "ready"
    runtime_plan: RuntimeVisualStoryPlan
    storyboard_sha256: str
    global_plan_sha256: str
    scene_plan_sha256: dict[str, str]
    alignment_manifest_sha256: str
    diagnostics: list[AdapterDiagnostic] = Field(default_factory=list)

    @property
    def runtime_plan_sha256(self) -> str:
        raw = json.dumps(
            self.runtime_plan.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()


def _canonical_storyboard_sha256(storyboard: Mapping[str, Any]) -> str:
    raw = json.dumps(
        storyboard,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _fail(message: str, *, scene_id: str | None = None, shot_id: str | None = None,
          object_id: str | None = None, event_id: str | None = None) -> None:
    context = "/".join(item for item in (scene_id, shot_id, object_id, event_id) if item)
    raise RuntimeAdapterError(f"{context}: {message}" if context else message)


# Deterministic normalized composition profiles. The authoring contract has no
# pixel coordinates; this profile is versioned here instead of inventing them
# inside an LLM prompt or distributing geometry heuristics across renderers.
_REGION_RECTS: dict[str, tuple[float, float, float, float]] = {
    "background": (0.02, 0.02, 0.96, 0.96),
    "full_frame": (0.02, 0.02, 0.96, 0.96),
    "left": (0.04, 0.10, 0.42, 0.80),
    "center": (0.16, 0.10, 0.68, 0.80),
    "right": (0.54, 0.10, 0.42, 0.80),
    "top": (0.05, 0.04, 0.90, 0.30),
    "bottom": (0.05, 0.66, 0.90, 0.30),
    "foreground": (0.12, 0.58, 0.76, 0.36),
    "picture_in_picture": (0.68, 0.56, 0.28, 0.38),
}
_SIZE_FACTORS: dict[str, tuple[float, float]] = {
    "tiny": (0.18, 0.13),
    "small": (0.32, 0.24),
    "medium": (0.52, 0.40),
    "large": (0.72, 0.62),
    "hero": (0.90, 0.82),
    "full": (0.98, 0.98),
}


def _effective_size(size: str, kind: str, role: str) -> str:
    if size != "auto":
        return size
    if role in {"background", "environment"}:
        return "full"
    if kind in {"image", "video", "node_graph", "chart", "table"}:
        return "large"
    if kind in {"text", "callout", "formula", "counter"}:
        return "medium"
    return "small"


def _runtime_layer(obj: Any) -> Layer:
    region = str(obj.layer.region)
    anchor = str(obj.layer.anchor)
    if region == "auto":
        region = "center"
    if anchor == "auto":
        anchor = "center"
    if region not in _REGION_RECTS:
        _fail(f"unsupported semantic region {region!r}", object_id=obj.object_id)
    size_key = _effective_size(str(obj.layer.size), str(obj.kind), str(obj.role))
    fw, fh = _SIZE_FACTORS[size_key]
    rx, ry, rw, rh = _REGION_RECTS[region]
    width = max(0.02, min(1.0, rw * fw))
    height = max(0.02, min(1.0, rh * fh))
    positions = {
        "center": (rx + rw / 2, ry + rh / 2),
        "top_left": (rx + width / 2, ry + height / 2),
        "top_center": (rx + rw / 2, ry + height / 2),
        "top_right": (rx + rw - width / 2, ry + height / 2),
        "center_left": (rx + width / 2, ry + rh / 2),
        "center_right": (rx + rw - width / 2, ry + rh / 2),
        "bottom_left": (rx + width / 2, ry + rh - height / 2),
        "bottom_center": (rx + rw / 2, ry + rh - height / 2),
        "bottom_right": (rx + rw - width / 2, ry + rh - height / 2),
    }
    x, y = positions[anchor]
    if x - width / 2 < 0 or x + width / 2 > 1 or y - height / 2 < 0 or y + height / 2 > 1:
        _fail("semantic layout profile placed object outside normalized canvas", object_id=obj.object_id)
    if obj.layer.overlap_policy != "transparent":
        _fail(
            f"overlap_policy={obj.layer.overlap_policy!r} has no faithful runtime implementation yet",
            object_id=obj.object_id,
        )
    if obj.appearance.style_ref is not None:
        _fail("appearance.style_ref requires a style registry resolver", object_id=obj.object_id)
    if obj.entry_state is not None or obj.exit_state is not None:
        _fail("entry_state/exit_state continuity transitions are not implemented by runtime V2", object_id=obj.object_id)
    if obj.initial_state not in {"visible", "hidden"}:
        _fail(f"initial_state={obj.initial_state!r} is not supported by runtime V2", object_id=obj.object_id)
    return Layer(
        z_index=int(obj.layer.z_index or 0),
        region=region,
        x=x,
        y=y,
        width=width,
        height=height,
        opacity=1.0,
        fit="cover",
    )


def _tone_color(tone: str, palette: Sequence[str]) -> str:
    defaults = {
        "neutral": "#F5F7FA",
        "accent": palette[0] if palette else "#5E7CE2",
        "positive": "#18A999",
        "warning": "#F1A35B",
        "negative": "#E45B67",
    }
    return defaults[tone]


def _base_appearance(obj: Any, palette: Sequence[str]) -> dict[str, Any]:
    emphasis = str(obj.appearance.emphasis)
    result: dict[str, Any] = {"color": _tone_color(str(obj.appearance.tone), palette)}
    if emphasis in {"strong", "hero"}:
        result["shadow"] = "soft"
    if emphasis == "hero":
        result["border_radius"] = 18
    return result


def _map_object(obj: Any, objects: Mapping[str, Any], palette: Sequence[str], stack: tuple[str, ...] = ()) -> RuntimeVisualObject:
    if obj.object_id in stack:
        _fail("group containment cycle encountered during runtime adaptation", object_id=obj.object_id)
    content = obj.content.model_dump(mode="json")
    appearance = _base_appearance(obj, palette)
    layer = _runtime_layer(obj)
    initial_state = "hidden" if obj.initial_state == "hidden" else "visible"

    if obj.kind in {"image", "video"}:
        if obj.kind == "video":
            content["loop_allowed"] = bool(obj.content.loop_allowed)
            content["editorial_desired_action"] = obj.content.desired_action
            content["editorial_desired_duration"] = obj.content.desired_duration
            content["motion_intensity"] = obj.content.motion_intensity
        content["alt"] = ". ".join(part for part in (obj.content.subject, obj.content.scene, obj.content.action) if part)
        content["editorial_crop_intent"] = obj.content.crop_intent
        content["orientation"] = obj.content.orientation
        content["search_queries"] = list(obj.content.search_queries)
        content.setdefault("focal_point", [0.5, 0.5])
        if obj.kind == "video":
            content.setdefault("controls", False)
    elif obj.kind == "text":
        content = {
            "text": obj.content.text,
            "alignment": "center" if obj.content.alignment == "auto" and obj.content.semantic_role in {"headline", "section_title", "quote"} else ("left" if obj.content.alignment == "auto" else obj.content.alignment),
            "font_size": {"primary": 88, "secondary": 58, "tertiary": 40, "micro": 26}[obj.content.hierarchy],
            "font_weight": 800 if obj.content.hierarchy == "primary" else 650,
            "semantic_role": obj.content.semantic_role,
            "source_refs": list(obj.content.source_refs),
            "text_source_ref": obj.content.text_source_ref,
            "emphasis_spans": [span.model_dump(mode="json") for span in obj.content.emphasis_spans],
            "max_lines": obj.content.max_lines,
        }
        if obj.appearance.tone != "neutral":
            appearance["color"] = _tone_color(str(obj.appearance.tone), palette)
    elif obj.kind == "shape":
        supported_shapes = {"rectangle", "rounded_rectangle", "circle", "ellipse", "line", "arrow"}
        if obj.content.shape_type not in supported_shapes:
            _fail(
                f"shape_type={obj.content.shape_type!r} has no complete geometry mapping in Professional Renderer V2",
                object_id=obj.object_id,
            )
        has_connector = bool(obj.content.start_object_id or obj.content.end_object_id)
        if has_connector and obj.content.shape_type not in {"line", "arrow"}:
            _fail("object-to-object connectors require a line or arrow shape", object_id=obj.object_id)
        if obj.content.stroke_role == "none":
            _fail("Professional Renderer V2 shape primitive always draws a stroke; stroke_role='none' cannot be represented", object_id=obj.object_id)
        if obj.content.fill_role == "none" and obj.content.shape_type not in {"line", "arrow"}:
            _fail("renderer shape primitive cannot express a transparent fill for this shape", object_id=obj.object_id)
        if obj.content.direction == "bidirectional":
            _fail("bidirectional shape arrows are not rendered by the current SVG primitive", object_id=obj.object_id)
        if obj.content.shape_type == "arrow" and not has_connector and obj.content.direction == "none":
            _fail("a non-connector arrow requires an explicit direction", object_id=obj.object_id)
        content = {"shape_type": obj.content.shape_type}
        if has_connector:
            content["connector_start_object_id"] = obj.content.start_object_id
            content["connector_end_object_id"] = obj.content.end_object_id
        elif obj.content.shape_type in {"line", "arrow"}:
            vectors = {
                "none": ([0.04, 0.5], [0.96, 0.5]),
                "right": ([0.04, 0.5], [0.96, 0.5]),
                "left": ([0.96, 0.5], [0.04, 0.5]),
                "up": ([0.5, 0.96], [0.5, 0.04]),
                "down": ([0.5, 0.04], [0.5, 0.96]),
            }
            start, end = vectors[str(obj.content.direction)]
            content.update({"start": start, "end": end})
        fill_roles = {"none": None, "surface": "#1C2736", "surface_alt": "#263548", "accent": _tone_color("accent", palette), "positive": "#18A999", "warning": "#F1A35B", "negative": "#E45B67"}
        stroke_roles = {"subtle": "#65748B", "primary": _tone_color("neutral", palette), "accent": _tone_color("accent", palette), "positive": "#18A999", "warning": "#F1A35B", "negative": "#E45B67"}
        if fill_roles[obj.content.fill_role] is not None:
            appearance["fill"] = fill_roles[obj.content.fill_role]
        appearance["stroke"] = stroke_roles[obj.content.stroke_role]
        appearance["stroke_width"] = {"thin": 2, "normal": 4, "thick": 7, "heavy": 11}[obj.content.stroke_weight]
    elif obj.kind == "icon":
        supported = {"check", "cross", "warning", "play"}
        if obj.content.icon_id not in supported:
            _fail(f"icon_id={obj.content.icon_id!r} is not in renderer icon registry", object_id=obj.object_id)
        if obj.content.stroke_style != "outline":
            _fail(f"icon stroke_style={obj.content.stroke_style!r} is not rendered by the current icon primitive", object_id=obj.object_id)
        content = {"icon_id": obj.content.icon_id, "semantic_label": obj.content.semantic_label}
        appearance["color"] = _tone_color(str(obj.content.color_role), palette)
    elif obj.kind == "callout":
        if obj.content.pointer_target_object_id or obj.content.icon_ref:
            _fail("callout pointer/icon references are not rendered by the current callout primitive", object_id=obj.object_id)
        if obj.content.shape != "box":
            _fail(f"callout shape={obj.content.shape!r} is not rendered by current callout primitive", object_id=obj.object_id)
        content = {"text": obj.content.text, "eyebrow": obj.content.tone, "source_refs": list(obj.content.source_refs)}
    elif obj.kind == "group":
        if obj.content.local_layout != "freeform_intent" or obj.content.clip_policy != "none" or obj.content.transform_origin != "center":
            _fail("group local layout/clip/transform settings require a dedicated group layout executor", object_id=obj.object_id)
        if layer.width < 0.90 or layer.height < 0.90 or abs(layer.x - 0.5) > 0.04 or abs(layer.y - 0.5) > 0.04:
            _fail("group wrappers must use a full-canvas semantic layer so child coordinates remain canvas-relative", object_id=obj.object_id)
        child_values = []
        for child_id in obj.content.child_object_ids:
            if child_id not in objects:
                _fail(f"group references missing child {child_id!r}", object_id=obj.object_id)
            child_values.append(_map_object(objects[child_id], objects, palette, (*stack, obj.object_id)).model_dump(mode="json"))
        content = {"children": child_values}
    elif obj.kind == "node_graph":
        if obj.content.layout not in {"auto", "left_to_right", "top_to_bottom"}:
            _fail(f"node graph layout={obj.content.layout!r} is not supported by Professional Renderer V2", object_id=obj.object_id)
        content = {
            "layout": "left_to_right" if obj.content.layout == "auto" else obj.content.layout,
            "nodes": [{"node_id": node.node_id, "label": node.label, "subtitle": node.node_type, "source_ref": node.source_ref} for node in obj.content.nodes],
            "edges": [{"edge_id": edge.edge_id, "from": edge.from_node_id, "to": edge.to_node_id, "label": edge.label or "", "relation": edge.relation, "source_ref": edge.source_ref} for edge in obj.content.edges],
            "legend": list(obj.content.legend),
        }
    else:  # pragma: no cover - reference-bearing kinds use _map_object_with_values
        _fail(f"object kind {obj.kind!r} requires the reference-aware conversion path", object_id=obj.object_id)

    if obj.tags:
        content["editorial_tags"] = list(obj.tags)
    return RuntimeVisualObject(
        object_id=obj.object_id,
        continuity_id=obj.continuity_id,
        kind=obj.kind,
        role=obj.role,
        layer=layer,
        content=content,
        appearance=appearance,
        initial_state=initial_state,
    )


def _resolve_reference(ref: str | None, values: Mapping[str, ResolvedReferenceValue],
                       *, object_id: str) -> ResolvedReferenceValue:
    if not ref or ref not in values:
        _fail(f"trusted reference value {ref!r} is not supplied", object_id=object_id)
    return values[ref]


def _runtime_relation(kind: str) -> str:
    return {
        "introduces": "introduces",
        "continues": "extends",
        "develops": "extends",
        "contrasts": "contrasts",
        "resolves": "resolves",
        "callbacks": "callbacks",
        "transitions": "extends",
    }[kind]


def _target_region_center(region: str, anchor: str | None, width: float, height: float) -> tuple[float, float]:
    """Place the current object size so its requested anchor meets the region anchor."""
    if region == "auto":
        region = "center"
    if region not in _REGION_RECTS:
        _fail(f"unsupported transform destination region {region!r}")
    rx, ry, rw, rh = _REGION_RECTS[region]
    positions = {
        None: (rx + rw / 2, ry + rh / 2),
        "auto": (rx + rw / 2, ry + rh / 2),
        "center": (rx + rw / 2, ry + rh / 2),
        "top_left": (rx + width / 2, ry + height / 2),
        "top_center": (rx + rw / 2, ry + height / 2),
        "top_right": (rx + rw - width / 2, ry + height / 2),
        "center_left": (rx + width / 2, ry + rh / 2),
        "center_right": (rx + rw - width / 2, ry + rh / 2),
        "bottom_left": (rx + width / 2, ry + rh - height / 2),
        "bottom_center": (rx + rw / 2, ry + rh - height / 2),
        "bottom_right": (rx + rw - width / 2, ry + rh - height / 2),
    }
    if anchor not in positions:
        _fail(f"unsupported transform destination anchor {anchor!r}")
    x, y = positions[anchor]
    if x - width / 2 < 0 or x + width / 2 > 1 or y - height / 2 < 0 or y + height / 2 > 1:
        _fail("transform destination would place the object outside the normalized canvas")
    return x, y


def _map_events(
    scene_id: str,
    shot: Any,
    speech: Mapping[str, AnchorAlignment],
    units: Mapping[str, MeasuredSpeechUnit],
    runtime_objects: Mapping[str, RuntimeVisualObject],
    source_objects: Mapping[str, Any],
    reference_values: Mapping[str, ResolvedReferenceValue],
    palette: Sequence[str],
    allocated_unit_ids: Sequence[str],
) -> list[RuntimeVisualEvent]:
    result: list[RuntimeVisualEvent] = []
    nested_ids = {
        child_id
        for obj in source_objects.values() if obj.kind == "group"
        for child_id in obj.content.child_object_ids
    }
    unit_starts: dict[str, float] = {}
    cursor = 0.0
    for unit_id in allocated_unit_ids:
        unit_starts[unit_id] = cursor
        cursor += units[unit_id].duration_sec

    anchor_positions: dict[str, float] = {}
    for anchor in shot.speech_anchors:
        alignment = speech[anchor.anchor_id]
        if alignment.unit_id not in unit_starts:
            _fail("speech anchor unit is not allocated to this shot", scene_id=scene_id, shot_id=shot.shot_id)
        anchor_positions[anchor.anchor_id] = unit_starts[alignment.unit_id] + alignment.offset_sec

    events_by_anchor: dict[str, list[Any]] = {}
    for item in shot.events:
        events_by_anchor.setdefault(item.trigger.anchor_id, []).append(item)

    sequential_offsets: dict[str, float] = {}
    for anchor_id, anchor_events in events_by_anchor.items():
        if len(anchor_events) > 1:
            sequential = all(item.timing.stagger == "sequential" and not item.timing.allow_overlap for item in anchor_events)
            overlapping = all(item.timing.allow_overlap for item in anchor_events)
            if not sequential and not overlapping:
                _fail(
                    "multiple events at one anchor must explicitly allow overlap or all declare sequential stagger",
                    scene_id=scene_id, shot_id=shot.shot_id,
                )
        cumulative = 0.0
        for item in anchor_events:
            sequential_offsets[item.event_id] = cumulative
            if len(anchor_events) > 1 and item.timing.stagger == "sequential" and not item.timing.allow_overlap:
                duration = {"instant": 0.001, "brief": 0.25, "medium": 0.55, "long": 1.1}.get(item.timing.duration)
                if duration is None:
                    _fail("sequential events cannot use duration='hold'; use hold_until_anchor_id instead", scene_id=scene_id, shot_id=shot.shot_id, event_id=item.event_id)
                cumulative += duration

    for event in shot.events:
        target_id = event.target.object_id
        if target_id in nested_ids:
            _fail("runtime events can address only top-level objects; target is nested in a group", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)
        if target_id not in runtime_objects:
            _fail("event target is missing from converted top-level objects", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)
        alignment = speech.get(event.trigger.anchor_id)
        if alignment is None:
            _fail("event trigger has no measured speech alignment", scene_id=scene_id, shot_id=shot.shot_id, event_id=event.event_id)
        unit = units[alignment.unit_id]
        if alignment.unit_id not in unit_starts:
            _fail("event trigger alignment refers to a WAV unit outside this shot", scene_id=scene_id, shot_id=shot.shot_id, event_id=event.event_id)

        start_offset = alignment.offset_sec + sequential_offsets.get(event.event_id, 0.0)
        duration_sec = {"instant": 0.001, "brief": 0.25, "medium": 0.55, "long": 1.1}.get(event.timing.duration)
        hold_until = event.timing.hold_until_anchor_id
        if hold_until:
            if hold_until not in anchor_positions:
                _fail("hold_until_anchor_id must refer to a speech anchor in the same shot", scene_id=scene_id, shot_id=shot.shot_id, event_id=event.event_id)
            end_offset = anchor_positions[hold_until] - unit_starts[alignment.unit_id]
            duration_sec = end_offset - start_offset
            if duration_sec <= 0:
                _fail("hold_until_anchor_id must resolve to a later measured speech position", scene_id=scene_id, shot_id=shot.shot_id, event_id=event.event_id)
        elif duration_sec is None:
            _fail("duration='hold' requires hold_until_anchor_id", scene_id=scene_id, shot_id=shot.shot_id, event_id=event.event_id)
        if start_offset < 0 or start_offset >= unit.duration_sec:
            _fail("scheduled event start lies outside measured speech unit duration", scene_id=scene_id, shot_id=shot.shot_id, event_id=event.event_id)

        action: str | None = None
        params: dict[str, Any] = {"easing": {
            "linear": "linear", "ease_in": "ease-in", "ease_out": "ease-out", "ease_in_out": "ease-in-out",
        }[event.timing.easing]}
        target_obj = source_objects[target_id]
        runtime_target = runtime_objects[target_id]

        if event.action in {"appear", "reveal", "fade_in", "fade_out"}:
            action = "appear" if event.action in {"appear", "reveal"} else event.action
        elif event.action == "highlight":
            if event.tone != "accent" or event.intensity != "normal":
                _fail("runtime highlight supports only accent/normal treatment", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)
            action = "highlight"
            params["color"] = _tone_color("accent", palette)
        elif event.action == "move":
            x, y = _target_region_center(
                str(event.destination_region), event.destination_anchor,
                runtime_target.layer.width, runtime_target.layer.height,
            )
            action = "move"
            params.update({"x": x, "y": y})
        elif event.action == "scale":
            destination = _SIZE_FACTORS[str(event.target_size)]
            current_key = _effective_size(str(target_obj.layer.size), str(target_obj.kind), str(target_obj.role))
            current = _SIZE_FACTORS[current_key]
            scale_x = destination[0] / current[0]
            scale_y = destination[1] / current[1]
            if not (0.1 <= scale_x <= 4.0 and 0.1 <= scale_y <= 4.0):
                _fail("requested semantic scale falls outside runtime scale range", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)
            action = "scale"
            params.update({"scale_x": scale_x, "scale_y": scale_y, "semantic_target_size": str(event.target_size)})
        elif event.action == "draw_path":
            if target_obj.kind != "shape" or target_obj.content.shape_type not in {"line", "arrow"}:
                _fail("draw_path requires a line/arrow shape for the current renderer", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)
            action = "draw"
        elif event.action == "draw_edge":
            if target_obj.kind != "node_graph":
                _fail("draw_edge requires a node_graph target", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)
            edge_ids = [edge.edge_id for edge in target_obj.content.edges]
            if len(edge_ids) != 1 or event.target.subtarget_id != edge_ids[0]:
                _fail("Professional Renderer V2 can animate node-graph edges only when the graph contains exactly the targeted single edge", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)
            action = "draw"
        elif event.action == "reveal_row":
            if target_obj.kind != "table":
                _fail("reveal_row target must be a table", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)
            row_ids = [row.row_id for row in target_obj.content.rows]
            if event.target.subtarget_id not in row_ids:
                _fail("reveal_row row id is not declared", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)
            action = "reveal_row"
            params["row_index"] = row_ids.index(event.target.subtarget_id)
        elif event.action == "count_up":
            if target_obj.kind != "counter":
                _fail("count_up target must be a counter", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)
            start = _resolve_reference(event.from_value_ref, reference_values, object_id=target_id)
            end = _resolve_reference(event.to_value_ref, reference_values, object_id=target_id)
            if start.numeric_value is None or end.numeric_value is None:
                _fail("count_up references must resolve to verified numeric values", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)
            action = "count_up"
            params.update({"from": float(start.numeric_value), "to": float(end.numeric_value)})
        elif event.action == "update_text":
            if target_obj.kind != "text":
                _fail("update_text target must be a text object", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)
            resolved = _resolve_reference(event.content_ref, reference_values, object_id=target_id)
            action = "update_text"
            params["text"] = resolved.display_value
        else:
            _fail(f"authoring action {event.action!r} has no faithful Professional Renderer V2 mapping", scene_id=scene_id, shot_id=shot.shot_id, object_id=target_id, event_id=event.event_id)

        shot_duration = cursor
        absolute_start = unit_starts[alignment.unit_id] + start_offset
        if absolute_start + float(duration_sec) > shot_duration + 1e-6:
            _fail("scheduled event exceeds measured shot audio duration", scene_id=scene_id, shot_id=shot.shot_id, event_id=event.event_id)
        result.append(RuntimeVisualEvent(
            event_id=event.event_id,
            target_id=target_id,
            action=action,
            anchor=RuntimeSpeechAnchor(unit_id=alignment.unit_id, offset_sec=start_offset),
            duration_sec=float(duration_sec),
            params=params,
        ))
    return result


def _asset_description(obj: Any) -> str:
    content = obj.content
    parts = [content.subject]
    for value in (content.scene, content.action, content.shot_type, content.camera_angle, content.mood):
        if value:
            parts.append(value)
    if obj.kind == "video":
        parts.append(f"Desired video action: {content.desired_action}")
    if content.visual_constraints:
        parts.append("Visual constraints: " + "; ".join(content.visual_constraints))
    return " | ".join(parts)


def _validate_asset_requests(scene_models: Sequence[SceneCompositionPlan], execution_plan: ExecutionPlan) -> None:
    expected: dict[tuple[str, str, str], Any] = {}
    nested_media: list[tuple[str, str, str]] = []
    for plan in scene_models:
        for shot in plan.shots:
            objects = {obj.object_id: obj for obj in shot.composition.objects}
            child_ids = {
                child_id for obj in objects.values() if obj.kind == "group"
                for child_id in obj.content.child_object_ids
            }
            for object_id, obj in objects.items():
                if obj.kind not in {"image", "video"}:
                    continue
                if object_id in child_ids:
                    nested_media.append((plan.scene_id, shot.shot_id, object_id))
                expected[(plan.scene_id, shot.shot_id, object_id)] = obj
    if nested_media:
        _fail(f"CP-03 currently does not emit AssetRequest records for nested group media: {nested_media}")

    actual: dict[tuple[str, str, str], Any] = {}
    for request in execution_plan.asset_requests:
        key = (request.scene_id, request.shot_id, request.object_id)
        if key in actual:
            _fail(f"ExecutionPlan contains duplicate asset requests for {key}")
        actual[key] = request
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    if missing or extra:
        _fail(f"ExecutionPlan asset request coverage mismatch; missing={missing}, extra={extra}")

    for key, obj in expected.items():
        request = actual[key]
        if request.media_kind != obj.kind:
            _fail(f"asset request media_kind does not match authoring object {key}")
        if request.description != _asset_description(obj):
            _fail(f"asset request description does not match authoring object {key}")
        if request.search_queries != list(obj.content.search_queries):
            _fail(f"asset request search_queries do not match authoring object {key}")
        if request.orientation != obj.content.orientation or request.crop_intent != obj.content.crop_intent:
            _fail(f"asset request crop/orientation intent does not match authoring object {key}")
        if request.provider_allowlist != ["pixabay"]:
            _fail(f"ProfessionalAssetResolver currently supports Pixabay only; explicit provider_allowlist must be ['pixabay'] for {key}")
        if obj.kind == "video" and request.desired_duration != obj.content.desired_duration:
            _fail(f"asset request desired_duration does not match video object {key}")


def _validate_alignment_manifest(storyboard: Mapping[str, Any], global_plan: AuthoringGlobalPlan,
                                 scene_plans: Sequence[SceneCompositionPlan], manifest: SpeechAlignmentManifest) -> tuple[list[RuntimeSpeechUnit], dict[str, AnchorAlignment], dict[tuple[str, str], list[str]]]:
    storyboard_sha = _canonical_storyboard_sha256(storyboard)
    if manifest.storyboard_sha256 != storyboard_sha:
        _fail("speech alignment manifest storyboard_sha256 does not match the authoritative storyboard")
    scenes = storyboard.get("scenes")
    if not isinstance(scenes, list):
        _fail("storyboard must contain a scenes list")
    scene_texts: dict[str, str] = {}
    scene_offsets: dict[str, int] = {}
    cursor = 0
    for scene in scenes:
        scene_id = str(scene.get("id", scene.get("scene_id", "")))
        voice_text = scene.get("voice_text")
        if not scene_id or not isinstance(voice_text, str):
            _fail("each storyboard scene requires id and voice_text")
        scene_texts[scene_id] = voice_text
        scene_offsets[scene_id] = cursor
        cursor += len(voice_text)

    unit_by_id: dict[str, MeasuredSpeechUnit] = {}
    runtime_units: list[RuntimeSpeechUnit] = []
    units_by_scene: dict[str, list[MeasuredSpeechUnit]] = {scene_id: [] for scene_id in scene_texts}
    for unit in manifest.units:
        if unit.unit_id in unit_by_id:
            _fail(f"duplicate measured speech unit id {unit.unit_id!r}")
        if unit.scene_id not in scene_texts:
            _fail(f"speech unit references unknown scene {unit.scene_id!r}")
        source = scene_texts[unit.scene_id]
        if unit.char_end > len(source) or source[unit.char_start:unit.char_end] != unit.text:
            _fail(f"measured speech unit {unit.unit_id} does not match exact source text", scene_id=unit.scene_id)
        unit_by_id[unit.unit_id] = unit
        units_by_scene[unit.scene_id].append(unit)

    for scene_id, source in scene_texts.items():
        rows = sorted(units_by_scene[scene_id], key=lambda item: item.char_start)
        local_cursor = 0
        for unit in rows:
            if unit.char_start != local_cursor:
                _fail(f"measured WAV units have a gap or overlap at character {local_cursor}", scene_id=scene_id)
            local_cursor = unit.char_end
        if local_cursor != len(source):
            _fail(f"measured WAV units cover {local_cursor}/{len(source)} source characters", scene_id=scene_id)

    ordered_units = [unit for scene in scenes for unit in sorted(units_by_scene[str(scene.get("id", scene.get("scene_id")))], key=lambda item: item.char_start)]
    if [unit.unit_id for unit in manifest.units] != [unit.unit_id for unit in ordered_units]:
        _fail("manifest.units must follow exact storyboard scene/text order")
    for unit in ordered_units:
        absolute_start = scene_offsets[unit.scene_id] + unit.char_start
        absolute_end = scene_offsets[unit.scene_id] + unit.char_end
        runtime_units.append(RuntimeSpeechUnit(
            unit_id=unit.unit_id,
            text=unit.text,
            char_start=absolute_start,
            char_end=absolute_end,
            wav_path=unit.wav_path,
            sha256=unit.sha256,
        ))

    anchor_registry: dict[str, Any] = {}
    for plan in scene_plans:
        for shot in plan.shots:
            for anchor in shot.speech_anchors:
                if anchor.anchor_id in anchor_registry:
                    _fail(f"duplicate authoring speech anchor id {anchor.anchor_id!r}")
                anchor_registry[anchor.anchor_id] = anchor
                source = scene_texts.get(anchor.source_scene_id)
                if source is None:
                    _fail(f"anchor references unknown scene {anchor.source_scene_id!r}")
                validate_exact_text_span(
                    source_text=source,
                    char_start=anchor.char_start,
                    char_end=anchor.char_end,
                    text_excerpt=anchor.text_excerpt,
                    label=anchor.anchor_id,
                )
    alignments: dict[str, AnchorAlignment] = {}
    unit_registry = unit_by_id
    for alignment in manifest.anchor_alignments:
        if alignment.anchor_id in alignments:
            _fail(f"duplicate anchor alignment {alignment.anchor_id!r}")
        anchor = anchor_registry.get(alignment.anchor_id)
        unit = unit_registry.get(alignment.unit_id)
        if anchor is None or unit is None:
            _fail(f"alignment {alignment.anchor_id!r} references an unknown anchor or WAV unit")
        if anchor.source_scene_id != unit.scene_id:
            _fail(f"anchor {anchor.anchor_id} and WAV unit belong to different scenes", scene_id=anchor.source_scene_id)
        if not (unit.char_start <= anchor.char_start < anchor.char_end <= unit.char_end):
            _fail(f"anchor {anchor.anchor_id} is not fully contained in aligned WAV unit {unit.unit_id}", scene_id=anchor.source_scene_id)
        if alignment.offset_sec >= unit.duration_sec:
            _fail(f"anchor {anchor.anchor_id} offset lies outside measured WAV duration", scene_id=anchor.source_scene_id)
        if alignment.method == "unit_start":
            # Speech is synthesized in anchor-led WAV chunks. The first chunk
            # may retain only leading whitespace before the anchor because the
            # Kokoro normalizer strips that whitespace without emitting audio.
            # Any visible/punctuated/spoken prefix would shift the anchor and is
            # therefore rejected; an exact full-unit text identity is not needed.
            prefix_length = anchor.char_start - unit.char_start
            prefix = unit.text[:prefix_length]
            anchor_text_start = prefix_length
            anchor_text_end = anchor_text_start + len(anchor.text_excerpt)
            if (
                prefix_length < 0
                or not prefix.isspace() and prefix_length != 0
                or unit.text[anchor_text_start:anchor_text_end] != anchor.text_excerpt
            ):
                _fail(
                    f"unit_start alignment for {anchor.anchor_id} requires the anchor "
                    "to begin the WAV unit after whitespace only",
                    scene_id=anchor.source_scene_id,
                )
        alignments[alignment.anchor_id] = alignment
    missing_alignments = sorted(set(anchor_registry) - set(alignments))
    extra_alignments = sorted(set(alignments) - set(anchor_registry))
    if missing_alignments or extra_alignments:
        _fail(f"anchor alignment coverage mismatch; missing={missing_alignments}, extra={extra_alignments}")

    allocations_by_shot: dict[tuple[str, str], list[str]] = {}
    allocation_keys: list[tuple[str, str]] = []
    seen_units: list[str] = []
    unit_scene = {unit.unit_id: unit.scene_id for unit in manifest.units}
    for allocation in manifest.shot_allocations:
        key = (allocation.scene_id, allocation.shot_id)
        if key in allocations_by_shot:
            _fail(f"duplicate shot speech allocation for {key}")
        allocations_by_shot[key] = list(allocation.unit_ids)
        allocation_keys.append(key)
        for unit_id in allocation.unit_ids:
            if unit_id not in unit_scene:
                _fail(f"shot allocation references unknown WAV unit {unit_id!r}", scene_id=allocation.scene_id, shot_id=allocation.shot_id)
            if unit_scene[unit_id] != allocation.scene_id:
                _fail(f"WAV unit {unit_id!r} allocated to a different scene", scene_id=allocation.scene_id, shot_id=allocation.shot_id)
            seen_units.append(unit_id)

    expected_shot_keys = [(plan.scene_id, shot.shot_id) for plan in scene_plans for shot in plan.shots]
    if allocation_keys != expected_shot_keys:
        _fail("shot_allocations must exactly follow scene/shot plan order")
    if seen_units != [unit.unit_id for unit in ordered_units]:
        _fail("shot allocations must assign every measured WAV unit exactly once and in source order")
    for plan in scene_plans:
        for shot in plan.shots:
            assigned = set(allocations_by_shot[(plan.scene_id, shot.shot_id)])
            for anchor in shot.speech_anchors:
                alignment = alignments[anchor.anchor_id]
                if alignment.unit_id not in assigned:
                    _fail(f"speech anchor {anchor.anchor_id} aligns to a unit not assigned to its shot", scene_id=plan.scene_id, shot_id=shot.shot_id)
    return runtime_units, alignments, allocations_by_shot


def adapt_authoring_bundle_to_runtime(
    *,
    storyboard: Mapping[str, Any],
    global_plan: AuthoringGlobalPlan | Mapping[str, Any],
    scene_plans: Sequence[SceneCompositionPlan | Mapping[str, Any]],
    execution_plan: ExecutionPlan,
    speech_manifest: SpeechAlignmentManifest | Mapping[str, Any],
    reference_values: Mapping[str, ResolvedReferenceValue | Mapping[str, Any]] | None = None,
) -> RuntimeAdapterResult:
    """Convert a fully validated authoring bundle into runtime VisualStory V2.

    The function fails closed. It requires a ready CP-03 ExecutionPlan, one
    measured WAV per contiguous text unit, exact complete text coverage,
    explicit shot allocation, and verified time alignment for every anchor.
    """
    try:
        global_model = global_plan if isinstance(global_plan, AuthoringGlobalPlan) else AuthoringGlobalPlan.model_validate(global_plan)
        scene_models = [item if isinstance(item, SceneCompositionPlan) else SceneCompositionPlan.model_validate(item) for item in scene_plans]
        manifest = speech_manifest if isinstance(speech_manifest, SpeechAlignmentManifest) else SpeechAlignmentManifest.model_validate(speech_manifest)
    except ValidationError as exc:
        raise RuntimeAdapterError(f"adapter input schema validation failed: {exc}") from exc

    validate_visual_story_bundle(global_model, scene_models, dict(storyboard))
    if execution_plan.status != "ready":
        _fail("CP-03 ExecutionPlan must have status=ready")
    storyboard_sha = _canonical_storyboard_sha256(storyboard)
    if execution_plan.storyboard_sha256 != storyboard_sha:
        _fail("ExecutionPlan storyboard_sha256 does not match authoritative storyboard")
    global_sha = sha256_model(global_model)
    if execution_plan.global_plan_sha256 != global_sha:
        _fail("ExecutionPlan global_plan_sha256 does not match Global Director plan")
    scene_hashes = {plan.scene_id: sha256_model(plan) for plan in scene_models}
    if execution_plan.scene_plan_sha256 != scene_hashes:
        _fail("ExecutionPlan scene_plan_sha256 does not match supplied Scene Director plans")
    expected_tasks = [(plan.scene_id, shot.shot_id) for plan in scene_models for shot in plan.shots]
    actual_tasks = [(task.scene_id, task.shot_id) for task in execution_plan.render_tasks]
    if actual_tasks != expected_tasks:
        _fail("ExecutionPlan render task order/coverage does not match Scene Director plans")
    if execution_plan.capability_registry_version != REGISTRY_VERSION:
        _fail(
            f"ExecutionPlan capability registry version {execution_plan.capability_registry_version!r} "
            f"does not match runtime registry {REGISTRY_VERSION!r}; recompile with current CP-03"
        )
    if execution_plan.output_spec.container != "mp4" or execution_plan.output_spec.video_codec != "h264" or execution_plan.output_spec.pixel_format != "yuv420p":
        _fail("current Professional Pipeline requires MP4/H.264/yuv420p output specification")
    capability = get_renderer_capability(PROFESSIONAL_RENDERER_ID)
    for task in execution_plan.render_tasks:
        if task.target.renderer_id != PROFESSIONAL_RENDERER_ID:
            _fail("CP-06 candidate supports only the explicitly selected Professional Browser Renderer V2")
        if task.target.renderer_version != capability.renderer_version:
            _fail("ExecutionPlan renderer version is stale; recompile with the current capability registry")
        if task.expected_media_type != "video/mp4":
            _fail("Professional Browser Renderer V2 tasks must target video/mp4")
    _validate_asset_requests(scene_models, execution_plan)

    runtime_units, alignments, allocations = _validate_alignment_manifest(
        storyboard, global_model, scene_models, manifest,
    )
    units_by_id = {unit.unit_id: unit for unit in manifest.units}
    values: dict[str, ResolvedReferenceValue] = {}
    for ref, raw in (reference_values or {}).items():
        try:
            values[ref] = raw if isinstance(raw, ResolvedReferenceValue) else ResolvedReferenceValue.model_validate(raw)
        except ValidationError as exc:
            raise RuntimeAdapterError(f"reference_values[{ref!r}] failed validation: {exc}") from exc

    palette = list(global_model.style.palette)
    object_maps: dict[tuple[str, str], dict[str, Any]] = {}
    runtime_shots: list[Shot] = []
    global_direction = {scene.scene_id: scene for scene in global_model.scenes}
    for plan in scene_models:
        for shot_index, shot in enumerate(plan.shots):
            objects = {obj.object_id: obj for obj in shot.composition.objects}
            object_maps[(plan.scene_id, shot.shot_id)] = objects
            child_ids = {child_id for obj in objects.values() if obj.kind == "group" for child_id in obj.content.child_object_ids}
            for event in shot.events:
                if event.action in {"count_up", "update_text"}:
                    refs = [getattr(event, "from_value_ref", None), getattr(event, "to_value_ref", None), getattr(event, "content_ref", None)]
                    for ref in (item for item in refs if item):
                        if ref not in values:
                            _fail(f"trusted event reference {ref!r} is not supplied", scene_id=plan.scene_id, shot_id=shot.shot_id, event_id=event.event_id)
            # Rebuild reference-backed objects with the exact caller-provided
            # values. This avoids module globals and keeps concurrent calls safe.
            runtime_objects = {
                obj.object_id: _map_object_with_values(obj, objects, palette, values)
                for obj in shot.composition.objects if obj.object_id not in child_ids
            }
            _resolve_connector_geometry(
                runtime_objects, objects,
                scene_id=plan.scene_id, shot_id=shot.shot_id, nested_ids=child_ids,
            )
            runtime_events = _map_events(
                plan.scene_id, shot, alignments, units_by_id, runtime_objects,
                objects, values, palette, allocations[(plan.scene_id, shot.shot_id)],
            )
            for obj in shot.composition.objects:
                if obj.kind == "table" and obj.content.reveal_mode == "row_by_row" and obj.object_id not in child_ids:
                    revealed = {
                        event.target.subtarget_id for event in shot.events
                        if event.action == "reveal_row" and event.target.object_id == obj.object_id
                    }
                    expected_rows = {row.row_id for row in obj.content.rows}
                    if revealed != expected_rows:
                        _fail(
                            f"row_by_row table must have exactly one reveal_row event for every row; missing={sorted(expected_rows-revealed)}, extra={sorted(revealed-expected_rows)}",
                            scene_id=plan.scene_id, shot_id=shot.shot_id, object_id=obj.object_id,
                        )
            # Preserve authored spatial constraints only when the deterministic
            # profile already satisfies them. Do not silently optimize around them.
            _validate_spatial_relationships(shot, runtime_objects, plan.scene_id)
            relation = global_direction[plan.scene_id].relation_to_previous.kind if shot_index == 0 else "continues"
            if shot.fallback_policy.approved_visual_substitution:
                _fail("approved visual substitution is not executed by the current asset resolver; CP-06 refuses silent substitution", scene_id=plan.scene_id, shot_id=shot.shot_id)
            if shot.fallback_policy.asset_miss in {"retry_search", "alternative_asset"}:
                _fail(f"asset_miss={shot.fallback_policy.asset_miss!r} requires an explicit retry/revision executor not yet present", scene_id=plan.scene_id, shot_id=shot.shot_id)
            fallback = [
                f"asset_miss={shot.fallback_policy.asset_miss}",
                f"unsupported_renderer_action={shot.fallback_policy.unsupported_renderer_action}",
                f"approved_visual_substitution={str(shot.fallback_policy.approved_visual_substitution).lower()}",
            ]
            runtime_shots.append(Shot(
                shot_id=shot.shot_id,
                editorial_purpose=shot.editorial_purpose,
                visual_summary=shot.visual_summary,
                speech_unit_ids=list(allocations[(plan.scene_id, shot.shot_id)]),
                objects=list(runtime_objects.values()),
                events=runtime_events,
                relation_to_previous=_runtime_relation(relation),
                fallback_policy=fallback,
            ))
            report = validate_shot_capabilities(runtime_shots[-1], PROFESSIONAL_RENDERER_ID)
            if not report.supported:
                details = "; ".join(item.message for item in report.diagnostics)
                _fail(f"runtime capability validation failed: {details}", scene_id=plan.scene_id, shot_id=shot.shot_id)

    style_payload = {
        "palette": palette,
        "visual_language": global_model.style.visual_language,
        "typography_strategy": global_model.style.typography,
        "contrast_strategy": global_model.style.contrast,
        "texture_strategy": global_model.style.texture,
        "camera_language": list(global_model.style.camera_language),
        "motion_language": list(global_model.style.motion_language),
        "visual_thesis": global_model.visual_thesis,
        "arc_summary": global_model.arc_summary,
        "visual_arcs": [item.model_dump(mode="json") for item in global_model.arc],
        "visual_motifs": [item.model_dump(mode="json") for item in global_model.motifs],
        "authoring_scene_directives": [item.model_dump(mode="json") for item in global_model.scenes],
        "adapter_version": ADAPTER_VERSION,
    }
    runtime_plan = RuntimeVisualStoryPlan(
        title=global_model.title,
        width=execution_plan.output_spec.width,
        height=execution_plan.output_spec.height,
        fps=execution_plan.output_spec.fps,
        background="#101827",
        style=style_payload,
        speech_units=runtime_units,
        shots=runtime_shots,
    )
    return RuntimeAdapterResult(
        runtime_plan=runtime_plan,
        storyboard_sha256=storyboard_sha,
        global_plan_sha256=global_sha,
        scene_plan_sha256=scene_hashes,
        alignment_manifest_sha256=sha256_model(manifest),
    )


def _map_object_with_values(obj: Any, objects: Mapping[str, Any], palette: Sequence[str],
                             reference_values: Mapping[str, ResolvedReferenceValue],
                             stack: tuple[str, ...] = ()) -> RuntimeVisualObject:
    """Reference-aware wrapper used by the public adapter path."""
    # Most object kinds are handled by the pure base mapper. Data-bearing kinds
    # are rebuilt here with verified values. Groups recurse through the same map.
    if obj.kind not in {"chart", "table", "formula", "counter", "group"}:
        return _map_object(obj, objects, palette, stack)
    content = obj.content.model_dump(mode="json")
    appearance = _base_appearance(obj, palette)
    layer = _runtime_layer(obj)
    if obj.object_id in stack:
        _fail("group containment cycle encountered during reference-aware runtime adaptation", object_id=obj.object_id)
    if obj.kind == "group":
        if obj.content.local_layout != "freeform_intent" or obj.content.clip_policy != "none" or obj.content.transform_origin != "center":
            _fail("group local layout/clip/transform settings require a dedicated group layout executor", object_id=obj.object_id)
        if layer.width < 0.90 or layer.height < 0.90 or abs(layer.x - 0.5) > 0.04 or abs(layer.y - 0.5) > 0.04:
            _fail("group wrappers must use a full-canvas semantic layer so child coordinates remain canvas-relative", object_id=obj.object_id)
        child_values = []
        for child_id in obj.content.child_object_ids:
            if child_id not in objects:
                _fail(f"group references missing child {child_id!r}", object_id=obj.object_id)
            child_values.append(_map_object_with_values(objects[child_id], objects, palette, reference_values, (*stack, obj.object_id)).model_dump(mode="json"))
        content = {"children": child_values}
    elif obj.kind == "chart":
        if obj.content.show_values:
            _fail("chart value labels are not rendered by Professional Renderer V2", object_id=obj.object_id)
        if obj.content.animation_mode not in {"none", "auto"}:
            _fail("chart animation_mode requires explicit compatible runtime events; automatic mode is not available", object_id=obj.object_id)
        series = []
        for item in obj.content.series:
            if obj.content.data_mode == "illustrative":
                vals = list(item.illustrative_values)
            else:
                vals = []
                for ref in item.value_refs:
                    value = _resolve_reference(ref, reference_values, object_id=obj.object_id)
                    if value.numeric_value is None:
                        _fail(f"chart reference {ref!r} has no numeric value", object_id=obj.object_id)
                    vals.append(float(value.numeric_value))
            series.append({"name": item.name, "values": vals})
        if obj.content.chart_type in {"pie", "donut"} and len(series) != 1:
            _fail("pie/donut renderer consumes exactly one series", object_id=obj.object_id)
        provenance = [
            {"series_id": source.series_id, "value_refs": list(source.value_refs)}
            for source in obj.content.series
        ]
        content = {"chart_type": obj.content.chart_type, "data_mode": obj.content.data_mode,
                   "title": obj.content.title or "", "categories": list(obj.content.categories),
                   "series": series, "unit": obj.content.unit or "", "show_legend": obj.content.show_legend,
                   "illustrative_label": obj.content.illustrative_label, "provenance": provenance}
    elif obj.kind == "table":
        if obj.content.reveal_mode == "column_by_column":
            _fail("column_by_column table reveal is not supported by Professional Renderer V2", object_id=obj.object_id)
        rows = []
        for row in obj.content.rows:
            cells = []
            for cell in row.cells:
                if cell.text is not None:
                    cells.append(cell.text)
                elif cell.illustrative_value is not None:
                    cells.append(cell.illustrative_value)
                else:
                    cells.append(_resolve_reference(cell.value_ref, reference_values, object_id=obj.object_id).display_value)
            rows.append({
                "row_id": row.row_id,
                "cells": cells,
                "source_refs": [cell.source_ref or cell.value_ref for cell in row.cells],
                "highlighted": row.row_id in set(obj.content.highlighted_row_ids),
            })
        content = {
            "columns": [{"column_id": col.column_id, "title": col.title} for col in obj.content.columns],
            "rows": rows,
            "header_visible": obj.content.header_visible,
            "disclosure": obj.content.illustrative_label if obj.content.data_mode == "illustrative" else "",
            "data_mode": obj.content.data_mode,
        }
    elif obj.kind == "formula":
        expression = obj.content.expression
        import re
        for ref in sorted(obj.content.value_refs, key=len, reverse=True):
            val = _resolve_reference(ref, reference_values, object_id=obj.object_id)
            if val.numeric_value is None:
                _fail(f"formula reference {ref!r} has no numeric value", object_id=obj.object_id)
            expression = re.sub(rf"\b{re.escape(ref)}\b", f"{val.numeric_value:g}", expression)
        caption_parts = [part for part in (obj.content.explanation, obj.content.unit) if part]
        content = {"expression": expression, "caption": " · ".join(caption_parts),
                   "source_refs": list(obj.content.value_refs)}
    elif obj.kind == "counter":
        if obj.content.data_mode == "illustrative":
            value = float(obj.content.illustrative_value)
            label = obj.content.illustrative_label or ""
        else:
            resolved = _resolve_reference(obj.content.value_ref, reference_values, object_id=obj.object_id)
            if resolved.numeric_value is None:
                _fail(f"counter reference {obj.content.value_ref!r} has no numeric value", object_id=obj.object_id)
            value = float(resolved.numeric_value)
            label = resolved.label
        content = {"value": value, "label": label, "suffix": obj.content.suffix, "prefix": obj.content.prefix,
                   "font_size": {"tiny": 32, "small": 48, "medium": 72, "large": 104, "hero": 144, "full": 144, "auto": 72}[str(obj.layer.size)]}
    if obj.tags:
        content["editorial_tags"] = list(obj.tags)
    return RuntimeVisualObject(
        object_id=obj.object_id, continuity_id=obj.continuity_id, kind=obj.kind,
        role=obj.role, layer=layer, content=content, appearance=appearance,
        initial_state="hidden" if obj.initial_state == "hidden" else "visible",
    )


def _resolve_connector_geometry(
    runtime_objects: dict[str, RuntimeVisualObject],
    source_objects: Mapping[str, Any],
    *,
    scene_id: str,
    shot_id: str,
    nested_ids: set[str],
) -> None:
    """Resolve object-to-object lines against measured normalized object bounds.

    Endpoints attach to the first axis-aligned box boundary on the center-to-center
    ray. We deliberately reject nested/group endpoints and overlapping boxes rather
    than emit an arbitrary default horizontal line.
    """
    for connector_id, source in source_objects.items():
        if source.kind != "shape" or not source.content.start_object_id:
            continue
        if connector_id in nested_ids:
            _fail("connectors nested inside groups are not yet supported", scene_id=scene_id, shot_id=shot_id, object_id=connector_id)
        start_id = str(source.content.start_object_id)
        end_id = str(source.content.end_object_id)
        if start_id == end_id:
            _fail("connector endpoints must reference two different objects", scene_id=scene_id, shot_id=shot_id, object_id=connector_id)
        if start_id in nested_ids or end_id in nested_ids:
            _fail("connector endpoints inside groups cannot be resolved by the top-level geometry solver", scene_id=scene_id, shot_id=shot_id, object_id=connector_id)
        if start_id not in runtime_objects or end_id not in runtime_objects:
            _fail("connector endpoint is missing from top-level runtime objects", scene_id=scene_id, shot_id=shot_id, object_id=connector_id)
        a = runtime_objects[start_id]
        b = runtime_objects[end_id]
        if a.kind == "group" or b.kind == "group":
            _fail("connectors cannot attach to group wrapper bounds", scene_id=scene_id, shot_id=shot_id, object_id=connector_id)
        ax, ay = float(a.layer.x), float(a.layer.y)
        bx, by = float(b.layer.x), float(b.layer.y)
        dx, dy = bx - ax, by - ay
        if abs(dx) < 1e-9 and abs(dy) < 1e-9:
            _fail("connector endpoints have coincident object centers", scene_id=scene_id, shot_id=shot_id, object_id=connector_id)

        def exit_t(layer: Layer, vx: float, vy: float) -> float:
            half_w = float(layer.width) / 2
            half_h = float(layer.height) / 2
            tx = half_w / abs(vx) if abs(vx) > 1e-9 else math.inf
            ty = half_h / abs(vy) if abs(vy) > 1e-9 else math.inf
            return min(tx, ty)

        ta = exit_t(a.layer, dx, dy)
        tb = exit_t(b.layer, dx, dy)
        if ta + tb >= 1.0:
            _fail("connector endpoints overlap or leave no visible line segment", scene_id=scene_id, shot_id=shot_id, object_id=connector_id)
        p1 = (ax + dx * ta, ay + dy * ta)
        p2 = (bx - dx * tb, by - dy * tb)
        pad = 0.008
        left = max(0.0, min(p1[0], p2[0]) - pad)
        right = min(1.0, max(p1[0], p2[0]) + pad)
        top = max(0.0, min(p1[1], p2[1]) - pad)
        bottom = min(1.0, max(p1[1], p2[1]) + pad)
        cx, cy = (left + right) / 2, (top + bottom) / 2
        width, height = right - left, bottom - top
        if width < 0.02:
            width = 0.02
            left, right = cx - width / 2, cx + width / 2
        if height < 0.02:
            height = 0.02
            top, bottom = cy - height / 2, cy + height / 2
        if left < 0 or top < 0 or right > 1 or bottom > 1:
            _fail("connector local bounds extend outside the normalized canvas", scene_id=scene_id, shot_id=shot_id, object_id=connector_id)
        start_local = [(p1[0] - left) / width, (p1[1] - top) / height]
        end_local = [(p2[0] - left) / width, (p2[1] - top) / height]
        content = dict(runtime_objects[connector_id].content)
        content.pop("connector_start_object_id", None)
        content.pop("connector_end_object_id", None)
        content.update({"start": start_local, "end": end_local, "connector_start_object_id": start_id, "connector_end_object_id": end_id})
        connector = runtime_objects[connector_id]
        layer = connector.layer.model_copy(update={"x": cx, "y": cy, "width": width, "height": height})
        runtime_objects[connector_id] = connector.model_copy(update={"layer": layer, "content": content})


def _validate_spatial_relationships(shot: Any, runtime_objects: Mapping[str, RuntimeVisualObject], scene_id: str) -> None:
    boxes = {}
    for object_id, obj in runtime_objects.items():
        layer = obj.layer
        boxes[object_id] = (layer.x-layer.width/2, layer.y-layer.height/2, layer.x+layer.width/2, layer.y+layer.height/2)
    for relation in shot.composition.spatial_relationships:
        a = boxes.get(relation.from_object_id)
        b = boxes.get(relation.to_object_id)
        if a is None or b is None:
            _fail("spatial relation references an object nested inside a group; runtime layout cannot address it", scene_id=scene_id, shot_id=shot.shot_id)
        if relation.relation == "left_of":
            ok = a[2] <= b[0] + 1e-6
        elif relation.relation == "right_of":
            ok = a[0] >= b[2] - 1e-6
        elif relation.relation == "above":
            ok = a[3] <= b[1] + 1e-6
        elif relation.relation == "below":
            ok = a[1] >= b[3] - 1e-6
        elif relation.relation == "inside":
            ok = a[0] >= b[0] and a[1] >= b[1] and a[2] <= b[2] and a[3] <= b[3]
        elif relation.relation == "around":
            ok = b[0] >= a[0] and b[1] >= a[1] and b[2] <= a[2] and b[3] <= a[3]
        elif relation.relation == "overlaps":
            ok = a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]
        else:
            _fail(f"spatial relation {relation.relation!r} requires a dedicated layout constraint solver", scene_id=scene_id, shot_id=shot.shot_id)
        if not ok:
            _fail(f"semantic spatial relation {relation.relation!r} is not satisfied by the deterministic layout profile", scene_id=scene_id, shot_id=shot.shot_id)
