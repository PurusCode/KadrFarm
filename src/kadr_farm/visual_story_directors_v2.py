"""Isolated two-pass Visual Story 2.0 directors (CP-05 candidate).

This module does not adapt to runtime V2, render media, alter CLI, or switch production.
It performs one whole-story Global Director call and then sequential Scene Director calls.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from dataclasses import dataclass
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ValidationError

from .common import parse_json_response
from .production_recovery import ProductionJournal, fingerprint
from .visual_story_contract_v2 import (
    SceneCompositionPlan,
    VisualStoryPlan,
    validate_global_plan_against_storyboard,
    validate_scene_composition_plan,
    validate_continuity_references,
    validate_visual_story_bundle,
)
from .visual_story_director_prompts_v2 import (
    GLOBAL_MAX_COMPLETION_TOKENS,
    REQUEST_FORMAT_MODE,
    REQUEST_POLICY_VERSION,
    GLOBAL_REASONING_EFFORT_ENV,
    DEFAULT_GLOBAL_REASONING_EFFORT,
    ALLOWED_REASONING_EFFORTS,
    GLOBAL_PROMPT_VERSION,
    GLOBAL_OUTPUT_PROFILE_VERSION,
    GLOBAL_TARGET_COMPLETION_TOKENS,
    GLOBAL_SYSTEM_PROMPT,
    GLOBAL_TEMPERATURE,
    DIRECTOR_REQUEST_MAX_BYTES,
    SCENE_MAX_COMPLETION_TOKENS,
    SCENE_REASONING_EFFORT_ENV,
    DEFAULT_SCENE_REASONING_EFFORT,
    SCENE_PROMPT_VERSION,
    SCENE_SYSTEM_PROMPT,
    SCENE_TEMPERATURE,
    VALIDATION_POLICY_VERSION,
    global_user_payload,
    scene_user_payload,
)

T = TypeVar("T", bound=BaseModel)


class VisualStoryDirectorError(RuntimeError):
    """Base error for a halted CP-05 director run."""


class DirectorConfigurationError(VisualStoryDirectorError):
    """The required explicitly selected primary provider is not configured."""


class DirectorResponseError(VisualStoryDirectorError):
    """A provider request or structured response failed; no provider fallback occurs."""


class _ContinuityValidationError(VisualStoryDirectorError):
    def __init__(self, task_id: str, message: str):
        super().__init__(message)
        self.task_id = task_id


@dataclass(frozen=True)
class DirectorRunResult:
    storyboard_sha256: str
    global_plan: VisualStoryPlan
    scene_plans: tuple[SceneCompositionPlan, ...]


def canonical_storyboard_sha256(storyboard: dict[str, Any]) -> str:
    canonical = json.dumps(storyboard, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _schema_for_provider(model: type[BaseModel]) -> dict[str, Any]:
    schema = copy.deepcopy(model.model_json_schema())

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and isinstance(node.get("properties"), dict):
                node["additionalProperties"] = False
                node["required"] = list(node["properties"].keys())
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(schema)

    # The canonical Pydantic contract stays unchanged. For the whole-video Global
    # Director request only, send a stricter provider-facing JSON Schema profile so
    # a verbose answer cannot consume the entire completion budget before covering
    # every source scene. Every value accepted by this subset remains valid under
    # the canonical contract; Scene Director schemas are not modified.
    if model.__name__ == "VisualStoryPlan":
        root = schema.get("properties", {})
        defs = schema.get("$defs", {})
        scene = defs.get("GlobalSceneDirection", {}).get("properties", {})
        relation = defs.get("SceneRelation", {}).get("properties", {})
        style = defs.get("VisualStyle", {}).get("properties", {})
        arc = defs.get("VisualArc", {}).get("properties", {})
        motif = defs.get("VisualMotif", {}).get("properties", {})

        for key, limit in {"visual_thesis": 180, "arc_summary": 360}.items():
            if key in root:
                root[key]["maxLength"] = limit
        for key, limit in {"visual_purpose": 120, "visual_strategy": 170}.items():
            if key in scene:
                scene[key]["maxLength"] = limit
        if "dominant_visual_modes" in scene:
            scene["dominant_visual_modes"]["maxItems"] = 2
        if "motif_refs" in scene:
            scene["motif_refs"]["maxItems"] = 3
        if "reason" in relation:
            relation["reason"]["maxLength"] = 90
        for key, limit in {"visual_language": 90, "typography": 50, "texture": 50}.items():
            if key in style:
                style[key]["maxLength"] = limit
        for key, limit in {"palette": 5, "camera_language": 3, "motion_language": 3}.items():
            if key in style:
                style[key]["maxItems"] = limit
        if "arc" in root:
            root["arc"]["maxItems"] = 2
        if "motifs" in root:
            root["motifs"]["maxItems"] = 3
        if "purpose" in arc:
            arc["purpose"]["maxLength"] = 160
        if "description" in motif:
            motif["description"]["maxLength"] = 160
        if "purpose" in motif:
            motif["purpose"]["maxLength"] = 120

    return schema




def _prompt_only_system_prompt(system_prompt: str, schema: dict[str, Any]) -> str:
    """Carry the exact response schema in the system prompt; do not send response_format."""
    schema_json = json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return (
        system_prompt
        + "\n\nСТРОГО СЛЕДУЙ ЭТОЙ JSON SCHEMA. Не добавляй и не удаляй поля. "
          "Все перечисленные обязательные поля должны присутствовать. Верни один JSON-объект.\n"
        + schema_json
    )


def _configured_reasoning_effort(env_name: str, default: str) -> str:
    """Read and validate one independently configurable MWS reasoning level."""
    value = os.getenv(env_name, default).strip().lower()
    if value not in ALLOWED_REASONING_EFFORTS:
        allowed = ", ".join(sorted(ALLOWED_REASONING_EFFORTS))
        raise DirectorConfigurationError(
            f"{env_name} must be one of: {allowed}; received {value!r}"
        )
    return value


def _jsonable(value: Any) -> Any:
    """Convert SDK metadata to plain JSON values before persisting the journal."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if hasattr(value, "model_dump"):
        try:
            return _jsonable(value.model_dump(mode="json"))
        except Exception:
            pass
    return str(value)


def _source_scenes(storyboard: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(storyboard, dict):
        raise ValueError("authoritative storyboard must be a JSON object")
    scenes = storyboard.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        raise ValueError("authoritative storyboard must contain a non-empty scenes list")
    copied = copy.deepcopy(scenes)
    ids: list[str] = []
    for index, scene in enumerate(copied):
        if not isinstance(scene, dict):
            raise ValueError(f"storyboard scene at index {index} must be an object")
        scene_id = scene.get("id", scene.get("scene_id"))
        voice_text = scene.get("voice_text")
        if not isinstance(scene_id, str) or not scene_id:
            raise ValueError(f"storyboard scene at index {index} has no id/scene_id")
        if not isinstance(voice_text, str) or not voice_text:
            raise ValueError(f"{scene_id}: voice_text must be a non-empty string")
        ids.append(scene_id)
    if len(ids) != len(set(ids)):
        raise ValueError("authoritative storyboard contains duplicate scene IDs")
    return copied


def _normalize_scene_speech_anchor_offsets(
    payload: Any, source_scene: dict[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Normalize only unambiguous exact offsets and event-owned local states.

    This is deliberately not semantic/fuzzy repair:
    - speech and emphasis excerpts must each occur exactly once, byte-for-byte as Python text;
    - object boundary states are cleared only when the object has no cross-shot identity,
      no continuity link, and an explicit same-shot VisibilityEvent already owns the change;
    - visual text, facts, references, object kinds, events and editorial decisions are untouched.
    The original provider response remains preserved separately in the model-call journal.
    """
    if not isinstance(payload, dict):
        raise ValueError("Scene Director response must be a JSON object before normalization")
    scene_id = source_scene.get("id", source_scene.get("scene_id"))
    source_text = source_scene.get("voice_text")
    if not isinstance(scene_id, str) or not scene_id:
        raise ValueError("authoritative scene is missing a valid id/scene_id")
    if not isinstance(source_text, str) or not source_text:
        raise ValueError(f"{scene_id}: authoritative voice_text is missing or empty")
    if payload.get("scene_id") != scene_id:
        raise ValueError(
            f"Scene Director scene_id {payload.get('scene_id')!r} does not match "
            f"authoritative scene {scene_id!r}"
        )

    normalized = copy.deepcopy(payload)
    shots = normalized.get("shots")
    if not isinstance(shots, list):
        return normalized, []

    audit: list[dict[str, Any]] = []

    def unique_exact_span(text: str, excerpt: Any, label: str) -> tuple[int, int]:
        if not isinstance(excerpt, str) or not excerpt:
            raise ValueError(f"{label}: text_excerpt must be a non-empty exact string")
        positions: list[int] = []
        cursor = 0
        while True:
            position = text.find(excerpt, cursor)
            if position < 0:
                break
            positions.append(position)
            cursor = position + 1  # Include overlapping occurrences in ambiguity check.
            if len(positions) > 1:
                break
        if not positions:
            raise ValueError(f"{label}: text_excerpt is not an exact substring; fuzzy repair is forbidden")
        if len(positions) != 1:
            raise ValueError(f"{label}: text_excerpt occurs more than once; offset normalization is ambiguous")
        return positions[0], positions[0] + len(excerpt)

    visibility_actions = {"appear", "reveal", "fade_in", "fade_out", "hide", "remove"}
    for shot_index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            continue
        shot_id = str(shot.get("shot_id") or f"shot[{shot_index}]")

        # Speech anchor offsets are aligned only to the authoritative narration.
        anchors = shot.get("speech_anchors")
        if isinstance(anchors, list):
            for anchor_index, anchor in enumerate(anchors):
                if not isinstance(anchor, dict):
                    continue
                if anchor.get("source_scene_id") != scene_id:
                    continue  # Strict scene validation reports this; do not repair it.
                excerpt = anchor.get("text_excerpt")
                label = str(anchor.get("anchor_id") or f"{shot_id}.anchor[{anchor_index}]")
                new_start, new_end = unique_exact_span(source_text, excerpt, label)
                old_start, old_end = anchor.get("char_start"), anchor.get("char_end")
                if isinstance(old_start, bool) or not isinstance(old_start, int):
                    raise ValueError(f"{label}: char_start must be an integer before normalization")
                if isinstance(old_end, bool) or not isinstance(old_end, int):
                    raise ValueError(f"{label}: char_end must be an integer before normalization")
                anchor["char_start"], anchor["char_end"] = new_start, new_end
                audit.append({
                    "anchor_id": anchor.get("anchor_id"), "shot_id": shot_id,
                    "original_char_start": old_start, "original_char_end": old_end,
                    "normalized_char_start": new_start, "normalized_char_end": new_end,
                    "offsets_changed": old_start != new_start or old_end != new_end,
                    "method": "unique_exact_substring",
                })

        composition = shot.get("composition")
        objects = composition.get("objects") if isinstance(composition, dict) else None
        if not isinstance(objects, list):
            continue
        events = shot.get("events") if isinstance(shot.get("events"), list) else []
        links = []
        continuity = shot.get("continuity")
        if isinstance(continuity, dict):
            for side in ("incoming", "outgoing"):
                value = continuity.get(side)
                if isinstance(value, list):
                    links.extend(item for item in value if isinstance(item, dict))

        # A rare model mistake points a same-scene continuity link back to its own
        # shot. Correct only when the link's existing continuity_id resolves to exactly
        # one matching object in the strictly required direction (earlier for incoming,
        # later for outgoing). Otherwise preserve the raw value for strict rejection.
        shot_id_value = shot.get("shot_id")
        if isinstance(continuity, dict) and isinstance(shot_id_value, str):
            for side, neighbor_indices in (
                ("incoming", range(0, shot_index)),
                ("outgoing", range(shot_index + 1, len(shots))),
            ):
                side_links = continuity.get(side)
                if not isinstance(side_links, list):
                    continue
                for link_index, link in enumerate(side_links):
                    if not isinstance(link, dict) or link.get("relation") != "object":
                        continue
                    reference = link.get("reference")
                    if not isinstance(reference, dict):
                        continue
                    if reference.get("scene_id") != scene_id or reference.get("shot_id") != shot_id_value:
                        continue
                    continuity_id = link.get("continuity_id")
                    if not isinstance(continuity_id, str) or not continuity_id:
                        continue
                    candidates = []
                    for neighbor_index in neighbor_indices:
                        neighbor = shots[neighbor_index]
                        if not isinstance(neighbor, dict):
                            continue
                        neighbor_comp = neighbor.get("composition")
                        neighbor_objects = neighbor_comp.get("objects") if isinstance(neighbor_comp, dict) else None
                        if not isinstance(neighbor_objects, list):
                            continue
                        for candidate in neighbor_objects:
                            if isinstance(candidate, dict) and candidate.get("continuity_id") == continuity_id:
                                candidates.append((neighbor, candidate))
                    if len(candidates) == 1:
                        neighbor, candidate = candidates[0]
                        old_shot_id = reference.get("shot_id")
                        old_object_id = reference.get("object_id")
                        reference["shot_id"] = neighbor.get("shot_id")
                        reference["object_id"] = candidate.get("object_id")
                        audit.append({
                            "shot_id": shot_id_value,
                            "continuity_side": side,
                            "link_index": link_index,
                            "continuity_id": continuity_id,
                            "original_reference_shot_id": old_shot_id,
                            "original_reference_object_id": old_object_id,
                            "normalized_reference_shot_id": reference.get("shot_id"),
                            "normalized_reference_object_id": reference.get("object_id"),
                            "method": "unique_directional_continuity_id_match",
                        })

        # A cross-scene relation without a concrete shot cannot safely identify an
        # object in the target scene. For non-object relations, keep the scene-level
        # relationship but remove unsupported object/continuity identifiers. Direct
        # relation="object" links are never weakened and remain subject to strict rejection.
        if isinstance(continuity, dict):
            for side in ("incoming", "outgoing"):
                side_links = continuity.get(side)
                if not isinstance(side_links, list):
                    continue
                for link_index, link in enumerate(side_links):
                    if not isinstance(link, dict) or link.get("relation") == "object":
                        continue
                    reference = link.get("reference")
                    if not isinstance(reference, dict):
                        continue
                    if reference.get("scene_id") == scene_id or reference.get("shot_id") is not None:
                        continue
                    old_object_id = reference.get("object_id")
                    old_continuity_id = link.get("continuity_id")
                    old_entry_state = link.get("entry_state")
                    old_exit_state = link.get("exit_state")
                    if all(value is None for value in (old_object_id, old_continuity_id, old_entry_state, old_exit_state)):
                        continue
                    reference["object_id"] = None
                    link["continuity_id"] = None
                    link["entry_state"] = None
                    link["exit_state"] = None
                    audit.append({
                        "shot_id": shot_id_value,
                        "continuity_side": side,
                        "link_index": link_index,
                        "target_scene_id": reference.get("scene_id"),
                        "cleared_object_id": old_object_id,
                        "cleared_continuity_id": old_continuity_id,
                        "cleared_entry_state": old_entry_state,
                        "cleared_exit_state": old_exit_state,
                        "method": "scene_level_relation_without_known_target_shot_v1",
                    })

        for object_index, obj in enumerate(objects):
            if not isinstance(obj, dict):
                continue
            object_id = obj.get("object_id")

            # Text emphasis offsets can be corrected only from a unique exact excerpt
            # inside the very same content.text. This never changes the displayed text.
            if obj.get("kind") == "text":
                content = obj.get("content")
                if isinstance(content, dict) and isinstance(content.get("text"), str):
                    full_text = content["text"]
                    spans = content.get("emphasis_spans")
                    if isinstance(spans, list):
                        for span_index, span in enumerate(spans):
                            if not isinstance(span, dict):
                                continue
                            label = f"{shot_id}.{object_id or object_index}.emphasis[{span_index}]"
                            new_start, new_end = unique_exact_span(full_text, span.get("text_excerpt"), label)
                            old_start, old_end = span.get("char_start"), span.get("char_end")
                            if isinstance(old_start, bool) or not isinstance(old_start, int):
                                raise ValueError(f"{label}: char_start must be an integer before normalization")
                            if isinstance(old_end, bool) or not isinstance(old_end, int):
                                raise ValueError(f"{label}: char_end must be an integer before normalization")
                            span["char_start"], span["char_end"] = new_start, new_end
                            audit.append({
                                "object_id": object_id, "shot_id": shot_id,
                                "emphasis_span_index": span_index,
                                "original_char_start": old_start, "original_char_end": old_end,
                                "normalized_char_start": new_start, "normalized_char_end": new_end,
                                "offsets_changed": old_start != new_start or old_end != new_end,
                                "method": "unique_exact_substring_in_content_text",
                            })

            # Boundary states are meaningful only when the same visual identity is
            # tracked between shots. For a local one-shot object, an explicit visibility
            # event owns the within-shot transition; nulling boundary fields preserves
            # that event and does not invent a continuity_id.
            if obj.get("continuity_id") is None and (
                obj.get("entry_state") is not None or obj.get("exit_state") is not None
            ):
                has_visibility_event = any(
                    isinstance(event, dict)
                    and event.get("action") in visibility_actions
                    and isinstance(event.get("target"), dict)
                    and event["target"].get("object_id") == object_id
                    for event in events
                )
                has_continuity_reference = any(
                    isinstance(link.get("reference"), dict)
                    and link["reference"].get("scene_id") == scene_id
                    and link["reference"].get("shot_id") == shot.get("shot_id")
                    and link["reference"].get("object_id") == object_id
                    for link in links
                )
                if has_visibility_event and not has_continuity_reference:
                    old_entry, old_exit = obj.get("entry_state"), obj.get("exit_state")
                    obj["entry_state"] = None
                    obj["exit_state"] = None
                    audit.append({
                        "object_id": object_id, "shot_id": shot_id,
                        "cleared_entry_state": old_entry,
                        "cleared_exit_state": old_exit,
                        "method": "local_visibility_event_without_cross_shot_continuity_v1",
                    })

    return normalized, audit



class VisualStoryDirectorsV2:
    """Run Global Director once, then Scene Directors one-by-one, using MWS primary only."""

    def __init__(self, settings: Any, journal: ProductionJournal, *, client: Any | None = None):
        self.settings = settings
        self.journal = journal
        providers = list(getattr(settings, "providers", []) or [])
        primary = [provider for provider in providers if getattr(provider, "name", "") == "primary"]
        if len(primary) != 1:
            raise DirectorConfigurationError(
                "CP-05 requires exactly one configured LLM provider named 'primary'. "
                "Secondary providers are never selected automatically."
            )
        self.provider = primary[0]
        timeout_seconds = float(getattr(self.provider, "timeout_seconds", 0) or 0)
        if not 10 <= timeout_seconds <= 3600:
            raise DirectorConfigurationError(
                "Primary provider timeout_seconds must be finite and between 10 and 3600 seconds"
            )
        self.provider_identity = {
            "name": self.provider.name,
            "model": self.provider.model,
            "endpoint": self.provider.base_url,
        }
        self.reasoning_effort = {
            "global": _configured_reasoning_effort(
                GLOBAL_REASONING_EFFORT_ENV, DEFAULT_GLOBAL_REASONING_EFFORT
            ),
            "scene": _configured_reasoning_effort(
                SCENE_REASONING_EFFORT_ENV, DEFAULT_SCENE_REASONING_EFFORT
            ),
        }
        if client is None:
            try:
                from openai import OpenAI
            except ImportError as exc:
                raise DirectorConfigurationError(
                    "OpenAI-compatible client is unavailable; install project dependencies first"
                ) from exc
            client = OpenAI(
                base_url=self.provider.base_url,
                api_key=self.provider.api_key,
                timeout=timeout_seconds,
                max_retries=0,
            )
        self.client = client
        self.journal.set_run_context({
            "pipeline": "visual_story_directors_v2",
            "global_prompt_version": GLOBAL_PROMPT_VERSION,
            "global_output_profile_version": GLOBAL_OUTPUT_PROFILE_VERSION,
            "global_target_completion_tokens": GLOBAL_TARGET_COMPLETION_TOKENS,
            "scene_prompt_version": SCENE_PROMPT_VERSION,
            "validation_policy_version": VALIDATION_POLICY_VERSION,
            "provider_identity": self.provider_identity,
            "request_policy": {
                "request_format_mode": REQUEST_FORMAT_MODE,
                "request_policy_version": REQUEST_POLICY_VERSION,
                "schema_transport": "system_prompt",
                "max_http_attempts_per_logical_task": 1,
                "max_completion_tokens_parameter": "max_completion_tokens",
                "reasoning_effort": dict(self.reasoning_effort),
            },
            "automatic_provider_fallback": False,
        })

    def _request(self, system_prompt: str, user_prompt: str, schema: dict[str, Any],
                 *, temperature: float, max_completion_tokens: int,
                 reasoning_effort: str) -> tuple[str, dict[str, Any]]:
        effective_system_prompt = _prompt_only_system_prompt(system_prompt, schema)
        estimated_request_bytes = (
            len(effective_system_prompt.encode("utf-8"))
            + len(user_prompt.encode("utf-8"))
        )
        if estimated_request_bytes > DIRECTOR_REQUEST_MAX_BYTES:
            raise ValueError(
                "CP-05 prompt-only request exceeds the configured preflight budget "
                f"({estimated_request_bytes} > {DIRECTOR_REQUEST_MAX_BYTES} UTF-8 bytes). "
                "No provider request was sent."
            )

        # MWS prompt-only mode is deliberate: the exact JSON Schema is carried in
        # the system prompt and response_format is never sent. This avoids the
        # response_format path that produced pathological whitespace output.
        response = self.client.chat.completions.create(
            model=self.provider.model,
            messages=[
                {"role": "system", "content": effective_system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
            max_completion_tokens=max_completion_tokens,
            reasoning_effort=reasoning_effort,
        )
        choices = getattr(response, "choices", None) or []
        if not choices:
            raise DirectorResponseError("Primary provider returned no completion choices")
        choice = choices[0]
        message = choice.message
        content = getattr(message, "content", None)
        if isinstance(content, str):
            raw = content
        elif content is None:
            raw = ""
        else:
            raw = json.dumps(content, ensure_ascii=False, default=str)
        metadata = {
            "format_mode": REQUEST_FORMAT_MODE,
            "request_policy_version": REQUEST_POLICY_VERSION,
            "format_fallback_errors": [],
            "response_format_sent": False,
            "response_id": getattr(response, "id", None),
            "created": getattr(response, "created", None),
            "finish_reason": getattr(choice, "finish_reason", None),
            "usage": _jsonable(getattr(response, "usage", None)),
        }
        return raw, metadata

    def _request_fingerprint(
        self, model: type[T], schema: dict[str, Any], *,
        system_prompt: str, user_prompt: str,
        temperature: float, max_completion_tokens: int, reasoning_effort: str,
    ) -> str:
        """Fingerprint the validator policy as well as the complete model request."""
        effective_system_prompt = _prompt_only_system_prompt(system_prompt, schema)
        return fingerprint({
            "schema_name": model.__name__,
            "schema": schema,
            "request_format_mode": REQUEST_FORMAT_MODE,
            "request_policy_version": REQUEST_POLICY_VERSION,
            "system_prompt": effective_system_prompt,
            "user_prompt": user_prompt,
            "temperature": temperature,
            "max_completion_tokens": max_completion_tokens,
            "reasoning_effort": reasoning_effort,
            "provider_identity": self.provider_identity,
            "validation_policy_version": VALIDATION_POLICY_VERSION,
        })

    def _complete(self, model: type[T], *, system_prompt: str, user_prompt: str,
                  task_id: str, stage: str, temperature: float,
                  max_completion_tokens: int, reasoning_effort: str,
                  validator: Callable[[T], None],
                  normalizer: Callable[[Any], tuple[Any, list[dict[str, Any]]]] | None = None) -> T:
        schema = _schema_for_provider(model)
        request_fingerprint = self._request_fingerprint(
            model, schema, system_prompt=system_prompt, user_prompt=user_prompt,
            temperature=temperature, max_completion_tokens=max_completion_tokens,
            reasoning_effort=reasoning_effort,
        )
        cached = self.journal.cached_result(task_id, request_fingerprint)
        if cached is not None:
            try:
                result = model.model_validate(cached)
                validator(result)
                return result
            except (ValidationError, ValueError, TypeError) as error:
                self.journal.reject_task(task_id, f"Cached result failed current validation: {error}")

        request_record = {
            "system_prompt": system_prompt,
            "effective_system_prompt": _prompt_only_system_prompt(system_prompt, schema),
            "request_format_mode": REQUEST_FORMAT_MODE,
            "request_policy_version": REQUEST_POLICY_VERSION,
            "schema_transport": "system_prompt",
            "response_format": None,
            "user_prompt": user_prompt,
            "temperature": temperature,
            "max_completion_tokens": max_completion_tokens,
            "reasoning_effort": reasoning_effort,
            "schema_name": model.__name__,
            "json_schema": schema,
            "prompt_versions": {
                "global": GLOBAL_PROMPT_VERSION,
                "global_output_profile": GLOBAL_OUTPUT_PROFILE_VERSION,
                "scene": SCENE_PROMPT_VERSION,
            },
            "validation_policy_version": VALIDATION_POLICY_VERSION,
        }
        self.journal.start_task(
            task_id, stage=stage, input_fingerprint=request_fingerprint,
            provider=self.provider.name, model=self.provider.model,
        )
        try:
            raw, metadata = self._request(
                system_prompt, user_prompt, schema,
                temperature=temperature,
                max_completion_tokens=max_completion_tokens,
                reasoning_effort=reasoning_effort,
            )
        except Exception as error:
            self.journal.record_model_call(
                task_id=task_id, stage=stage, provider=self.provider.name,
                model=self.provider.model, request=request_record,
                error=error, call_kind="initial",
            )
            self.journal.fail_task(
                task_id, stage=stage, input_fingerprint=request_fingerprint,
                provider=self.provider.name, model=self.provider.model, error=error,
            )
            raise DirectorResponseError(
                f"{stage}: primary provider request failed; no provider fallback was attempted"
            ) from error

        raw_artifact = self.journal.record_model_call(
            task_id=task_id, stage=stage, provider=self.provider.name,
            model=self.provider.model, request=request_record,
            raw_response=raw, response_metadata=metadata, call_kind="initial",
        )
        try:
            if metadata.get("finish_reason") == "length":
                raise ValueError(
                    "Provider response was truncated because max_completion_tokens="
                    f"{max_completion_tokens} was exhausted (finish_reason='length')."
                )
            parsed_payload = parse_json_response(raw)
            normalization_audit: list[dict[str, Any]] = []
            if normalizer is not None:
                parsed_payload, normalization_audit = normalizer(parsed_payload)
            result = model.model_validate(parsed_payload)
            validator(result)
        except (ValidationError, ValueError, TypeError, json.JSONDecodeError) as error:
            self.journal.update_model_call(raw_artifact, {
                "status": "failed", "error_type": type(error).__name__,
                "error": str(error)[:4000],
            })
            self.journal.reject_task(task_id, str(error))
            raise DirectorResponseError(
                f"{stage}: response failed strict schema or semantic validation: "
                f"{str(error)[:800]}; raw response was preserved and will not be reused from cache"
            ) from error

        validation_record: dict[str, Any] = {"status": "passed"}
        if normalizer is not None:
            validation_record["normalization"] = {
                "policy": "scene-response-normalization-v2.0",
                "speech_anchor_offsets": [item for item in normalization_audit if "anchor_id" in item],
                "text_emphasis_offsets": [item for item in normalization_audit if "emphasis_span_index" in item],
                "local_boundary_states": [
                    item for item in normalization_audit
                    if item.get("method") == "local_visibility_event_without_cross_shot_continuity_v1"
                ],
                "continuity_self_references": [
                    item for item in normalization_audit
                    if item.get("method") == "unique_directional_continuity_id_match"
                ],
                "scene_level_relation_targets": [
                    item for item in normalization_audit
                    if item.get("method") == "scene_level_relation_without_known_target_shot_v1"
                ],
            }
        self.journal.update_model_call(raw_artifact, validation_record)
        self.journal.complete_task(
            task_id, stage=stage, input_fingerprint=request_fingerprint,
            result=result.model_dump(mode="json"), schema_name=model.__name__,
            provider=self.provider.name, model=self.provider.model,
            raw_artifact=raw_artifact,
        )
        return result

    @staticmethod
    def _scene_task_id(scene_id: str) -> str:
        return f"visual_story:scene:{scene_id}:{SCENE_PROMPT_VERSION}"

    def _validate_available_continuity(
        self, plans: list[SceneCompositionPlan], all_scene_ids: list[str]
    ) -> None:
        """Validate all incoming refs and every outgoing ref whose target now exists.

        Outgoing references to not-yet-produced later scenes are deferred. Once the
        target plan exists, the source task is checked and rejected if its link is bad.
        This preserves valid earlier checkpoints without caching a bad source link.
        """
        if not plans:
            return
        scene_order = {scene_id: index for index, scene_id in enumerate(all_scene_ids)}
        prefix_count = len(plans)

        incoming_only = []
        for plan in plans:
            data = plan.model_dump(mode="json")
            for shot in data["shots"]:
                shot["continuity"]["outgoing"] = []
            incoming_only.append(SceneCompositionPlan.model_validate(data))
        try:
            validate_continuity_references(incoming_only)
        except (ValueError, ValidationError) as error:
            current_task = self._scene_task_id(plans[-1].scene_id)
            raise _ContinuityValidationError(current_task, str(error)) from error

        for source_index, source_plan in enumerate(plans):
            for shot_index, shot in enumerate(source_plan.shots):
                for link in shot.continuity.outgoing:
                    target_index = scene_order.get(link.reference.scene_id)
                    source_task = self._scene_task_id(source_plan.scene_id)
                    if target_index is None:
                        raise _ContinuityValidationError(
                            source_task,
                            f"{source_plan.scene_id}/{shot.shot_id}: outgoing link references "
                            f"unknown scene {link.reference.scene_id}",
                        )
                    if target_index < source_index:
                        raise _ContinuityValidationError(
                            source_task,
                            f"{source_plan.scene_id}/{shot.shot_id}: outgoing link must not point "
                            "to an earlier scene",
                        )
                    # A same-scene outgoing link may point to a later shot in the
                    # already available current SceneCompositionPlan. Validate it now.
                    # A later-scene link is deferred until that scene plan is available.
                    if target_index > source_index and target_index >= prefix_count:
                        continue

                    probe = []
                    for plan_index, plan in enumerate(plans):
                        data = plan.model_dump(mode="json")
                        for item in data["shots"]:
                            item["continuity"]["incoming"] = []
                            item["continuity"]["outgoing"] = []
                        if plan_index == source_index:
                            data["shots"][shot_index]["continuity"]["outgoing"] = [
                                link.model_dump(mode="json")
                            ]
                        probe.append(SceneCompositionPlan.model_validate(data))
                    try:
                        validate_continuity_references(probe)
                    except (ValueError, ValidationError) as error:
                        raise _ContinuityValidationError(source_task, str(error)) from error

    def run(self, storyboard: dict[str, Any]) -> DirectorRunResult:
        source_scenes = _source_scenes(storyboard)
        canonical_hash = canonical_storyboard_sha256(storyboard)
        source_ids = [str(scene.get("id", scene.get("scene_id"))) for scene in source_scenes]
        global_schema = _schema_for_provider(VisualStoryPlan)
        global_prompt = global_user_payload(storyboard, canonical_hash, global_schema)
        global_stage_fp = fingerprint({
            "storyboard_sha256": canonical_hash,
            "prompt_version": GLOBAL_PROMPT_VERSION,
            "validation_policy_version": VALIDATION_POLICY_VERSION,
            "provider_identity": self.provider_identity,
            "reasoning_effort": self.reasoning_effort["global"],
            "max_completion_tokens": GLOBAL_MAX_COMPLETION_TOKENS,
        })
        self.journal.start_stage(
            "visual_story_global", input_fingerprint=global_stage_fp,
            details={
                "scene_count": len(source_scenes),
                "logical_director_tasks": 1,
                "max_http_attempts_per_logical_task": 1,
                "storyboard_splitting": False,
            },
        )
        try:
            global_plan = self._complete(
                VisualStoryPlan, system_prompt=GLOBAL_SYSTEM_PROMPT,
                user_prompt=global_prompt, task_id=f"visual_story:global:{GLOBAL_PROMPT_VERSION}",
                stage="visual_story_global", temperature=GLOBAL_TEMPERATURE,
                max_completion_tokens=GLOBAL_MAX_COMPLETION_TOKENS,
                reasoning_effort=self.reasoning_effort["global"],
                validator=lambda plan: validate_global_plan_against_storyboard(plan, storyboard),
            )
        except Exception as error:
            self.journal.fail_stage("visual_story_global", error)
            raise
        self.journal.complete_stage(
            "visual_story_global", details={"scene_count": len(global_plan.scenes)},
        )

        direction_by_id = {direction.scene_id: direction for direction in global_plan.scenes}
        scene_stage_fp = fingerprint({
            "storyboard_sha256": canonical_hash,
            "global_plan": global_plan.model_dump(mode="json"),
            "prompt_version": SCENE_PROMPT_VERSION,
            "validation_policy_version": VALIDATION_POLICY_VERSION,
            "provider_identity": self.provider_identity,
            "reasoning_effort": self.reasoning_effort["scene"],
            "max_completion_tokens": SCENE_MAX_COMPLETION_TOKENS,
        })
        self.journal.start_stage(
            "visual_story_scenes", input_fingerprint=scene_stage_fp,
            details={
                "scene_count": len(source_scenes),
                "logical_director_tasks": len(source_scenes),
                "execution_order": "sequential",
                "max_http_attempts_per_logical_task": 1,
            },
        )
        scene_plans: list[SceneCompositionPlan] = []
        try:
            for index, current_scene in enumerate(source_scenes):
                scene_id = source_ids[index]
                previous_neighbor = None
                next_neighbor = None
                if index > 0:
                    previous_id = source_ids[index - 1]
                    previous_neighbor = {
                        "source_scene": source_scenes[index - 1],
                        "global_direction": direction_by_id[previous_id].model_dump(mode="json"),
                    }
                if index + 1 < len(source_scenes):
                    next_id = source_ids[index + 1]
                    next_neighbor = {
                        "source_scene": source_scenes[index + 1],
                        "global_direction": direction_by_id[next_id].model_dump(mode="json"),
                    }
                scene_schema = _schema_for_provider(SceneCompositionPlan)
                scene_prompt = scene_user_payload(
                    storyboard_sha256=canonical_hash,
                    source_text_sha256=hashlib.sha256(
                        current_scene["voice_text"].encode("utf-8")
                    ).hexdigest(),
                    current_scene=current_scene,
                    global_plan=global_plan.model_dump(mode="json"),
                    scene_direction=direction_by_id[scene_id].model_dump(mode="json"),
                    previous_neighbor=previous_neighbor,
                    next_neighbor=next_neighbor,
                    validated_scene_history=[plan.model_dump(mode="json") for plan in scene_plans],
                    schema=scene_schema,
                )
                task_id = f"visual_story:scene:{scene_id}:{SCENE_PROMPT_VERSION}"
                scene_plan = self._complete(
                    SceneCompositionPlan, system_prompt=SCENE_SYSTEM_PROMPT,
                    user_prompt=scene_prompt, task_id=task_id,
                    stage="visual_story_scene", temperature=SCENE_TEMPERATURE,
                    max_completion_tokens=SCENE_MAX_COMPLETION_TOKENS,
                    reasoning_effort=self.reasoning_effort["scene"],
                    validator=lambda plan, source=current_scene: validate_scene_composition_plan(plan, source),
                    normalizer=lambda payload, source=current_scene: _normalize_scene_speech_anchor_offsets(
                        payload, source
                    ),
                )
                scene_plans.append(scene_plan)
                try:
                    self._validate_available_continuity(scene_plans, source_ids)
                except _ContinuityValidationError as continuity_error:
                    self.journal.reject_task(continuity_error.task_id, str(continuity_error))
                    raise DirectorResponseError(
                        "A scene continuity reference failed validation; the originating "
                        "scene task was rejected and valid earlier checkpoints were preserved"
                    ) from continuity_error
        except Exception as error:
            self.journal.fail_stage("visual_story_scenes", error)
            raise

        try:
            validate_visual_story_bundle(global_plan, scene_plans, storyboard)
        except (ValueError, ValidationError) as error:
            # Keep each scene's locally validated checkpoint for diagnosis. The completed
            # bundle is not returned, and a later code/prompt revision changes fingerprints.
            self.journal.fail_stage("visual_story_scenes", error)
            raise VisualStoryDirectorError(
                "Full cross-scene bundle validation failed; validated task artifacts were preserved"
            ) from error

        self.journal.complete_stage(
            "visual_story_scenes", details={
                "validated_scene_count": len(scene_plans),
                "source_scene_order": source_ids,
            },
        )
        self.journal.finish_run(status="complete")
        return DirectorRunResult(
            storyboard_sha256=canonical_hash,
            global_plan=global_plan,
            scene_plans=tuple(scene_plans),
        )
