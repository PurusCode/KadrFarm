# Явное редакторское разрешение медиаматериала (KadrFarm).
#
# Правило: после исчерпания попыток система НЕ подменяет материал сама.
# Она фиксирует manual_review_required и ждёт явного решения человека.
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EditorialDecisionRequired(RuntimeError):
    # Продолжение невозможно без явного решения редактора.
    pass


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fingerprint(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class AssetRequest(StrictModel):
    request_id: str = Field(min_length=3)
    project_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    scene_id: str = Field(min_length=1)
    shot_id: str = Field(min_length=1)
    media_type: Literal["image", "video"]
    semantic_query: str = Field(min_length=3)
    spoken_context: str = ""
    provider_allow_list: list[str] = Field(default_factory=list)


class AttemptRecord(StrictModel):
    provider_id: str
    operation: str = "download"
    status_code: int | None = None
    error: str = ""
    attempts: int = Field(default=1, ge=1)
    cooldown_until: str | None = None


class AssetResolution(StrictModel):
    request: AssetRequest
    status: Literal["resolved", "manual_review_required", "failed"]
    attempts: list[AttemptRecord] = Field(default_factory=list)
    asset_path: str | None = None
    asset_sha256: str | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""

    @model_validator(mode="after")
    def _consistent(self):
        if self.status == "resolved":
            if not self.asset_path or not self.asset_sha256 or not self.provenance:
                raise ValueError("resolved требует asset_path, asset_sha256 и provenance")
        else:
            if self.asset_path or self.asset_sha256:
                raise ValueError("нерешённый запрос не может содержать asset")
            if not self.reason.strip():
                raise ValueError("нерешённый запрос требует reason")
        return self


def exhausted_resolution(request: AssetRequest, attempts: list[AttemptRecord],
                         reason: str) -> AssetResolution:
    # Итог исчерпанных попыток. Всегда manual_review_required, никогда не native.
    if not attempts:
        raise ValueError("нужна хотя бы одна зафиксированная попытка")
    if not reason.strip():
        raise ValueError("нужна причина сбоя")
    return AssetResolution(request=request, status="manual_review_required",
                           attempts=attempts, reason=reason)


class EditorialDecision(StrictModel):
    decision_id: str = Field(min_length=3)
    request_id: str = Field(min_length=3)
    kind: Literal["native_composition", "alternative_source", "keep_blocked"]
    justification: str = Field(min_length=20)
    editor: str = Field(min_length=2)
    decided_at: str = Field(default_factory=utc_now)
    native_brief: str | None = None
    alternative_provider: str | None = None

    @model_validator(mode="after")
    def _kind_fields(self):
        if self.kind == "native_composition" and not (self.native_brief or "").strip():
            raise ValueError("native_composition требует native_brief")
        if self.kind == "alternative_source" and not (self.alternative_provider or "").strip():
            raise ValueError("alternative_source требует alternative_provider")
        if self.kind == "keep_blocked" and (self.native_brief or self.alternative_provider):
            raise ValueError("keep_blocked не должен содержать план замены")
        return self


class EditorialOutcome(StrictModel):
    request_id: str
    decision_id: str
    status: Literal["native_composition_planned", "alternative_source_planned", "blocked"]
    justification: str
    editor: str
    decided_at: str
    original_reason: str
    attempts: list[AttemptRecord]
    native_brief: str | None = None
    alternative_provider: str | None = None
    audit_fingerprint: str = ""


_STATUS_BY_KIND = {
    "native_composition": "native_composition_planned",
    "alternative_source": "alternative_source_planned",
    "keep_blocked": "blocked",
}


def apply_editorial_decision(resolution: AssetResolution,
                             decision: EditorialDecision) -> EditorialOutcome:
    if resolution.status == "resolved":
        raise ValueError("нельзя применять решение к уже разрешённому запросу")
    if decision.request_id != resolution.request.request_id:
        raise ValueError("решение относится к другому запросу")
    payload = {
        "request": resolution.request.model_dump(mode="json"),
        "resolution_status": resolution.status,
        "reason": resolution.reason,
        "attempts": [a.model_dump(mode="json") for a in resolution.attempts],
        "decision": decision.model_dump(mode="json"),
    }
    return EditorialOutcome(
        request_id=resolution.request.request_id,
        decision_id=decision.decision_id,
        status=_STATUS_BY_KIND[decision.kind],
        justification=decision.justification,
        editor=decision.editor,
        decided_at=decision.decided_at,
        original_reason=resolution.reason,
        attempts=resolution.attempts,
        native_brief=decision.native_brief,
        alternative_provider=decision.alternative_provider,
        audit_fingerprint=fingerprint(payload),
    )


def continue_after_failure(resolution: AssetResolution,
                           decision: EditorialDecision | None = None):
    # Единственная точка продолжения после сбоя. Без решения — явный стоп.
    if resolution.status == "resolved":
        return resolution
    if decision is None:
        raise EditorialDecisionRequired(
            "Материал не получен: " + resolution.reason + ". Требуется явное решение редактора."
        )
    return apply_editorial_decision(resolution, decision)


def write_decision_journal(out_dir: Path, resolution: AssetResolution,
                           decision: EditorialDecision,
                           outcome: EditorialOutcome) -> Path:
    out_dir = Path(out_dir)
    target = out_dir / "editorial_decisions" / (resolution.request.request_id + ".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "request": resolution.request.model_dump(mode="json"),
        "resolution": resolution.model_dump(mode="json"),
        "decision": decision.model_dump(mode="json"),
        "outcome": outcome.model_dump(mode="json"),
        "automatic_substitution": False,
    }
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    return target
