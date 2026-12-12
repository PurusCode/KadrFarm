# install_editorial_resolution.py
# Создаёт ZIP, ставит модуль и тесты, сразу прогоняет тесты.
# Запуск: python install_editorial_resolution.py
from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODULE_REL = "src/kadr_farm/editorial_resolution.py"
TEST_REL = "tests/test_editorial_resolution.py"

MODULE_SRC = r'''# Явное редакторское разрешение медиаматериала (KadrFarm).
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
'''

TEST_SRC = r'''import json

import pytest
from pydantic import ValidationError

from kadr_farm.editorial_resolution import (
    AssetRequest,
    AssetResolution,
    AttemptRecord,
    EditorialDecision,
    EditorialDecisionRequired,
    apply_editorial_decision,
    continue_after_failure,
    exhausted_resolution,
    write_decision_journal,
)


def _request(rid="req-s016-b01"):
    return AssetRequest(request_id=rid, project_id="EP001", run_id="run-1",
                        scene_id="s_016", shot_id="b01", media_type="image",
                        semantic_query="архивный документ крупным планом")


def _attempts_429():
    return [AttemptRecord(provider_id="pixabay", operation="download", status_code=429,
                          error="CDN rate limited", attempts=3,
                          cooldown_until="2026-12-08T16:28:28+03:00")]


def _blocked():
    return exhausted_resolution(_request(), _attempts_429(),
                                "Pixabay CDN 429: бюджет повторов исчерпан")


def _resolved():
    return AssetResolution(request=_request(), status="resolved",
                           asset_path="data/assets/x.jpg", asset_sha256="a" * 64,
                           provenance={"provider_id": "pixabay", "license_id": "CC0"})


def _native(rid="req-s016-b01"):
    return EditorialDecision(
        decision_id="dec-001", request_id=rid, kind="native_composition",
        justification="Документ недоступен; смысл передаём схемой полей и подписей.",
        editor="alexey",
        native_brief="Схема бланка: поля, подписи, акцент на пустом поле.")


def test_exhausted_attempts_require_manual_review():
    res = _blocked()
    assert res.status == "manual_review_required"
    assert res.asset_path is None
    assert res.attempts[0].status_code == 429


def test_429_never_becomes_native_automatically():
    with pytest.raises(EditorialDecisionRequired):
        continue_after_failure(_blocked())


def test_resolved_requires_provenance():
    with pytest.raises(ValidationError):
        AssetResolution(request=_request(), status="resolved", asset_path="x.jpg")


def test_unresolved_cannot_carry_asset():
    with pytest.raises(ValidationError):
        AssetResolution(request=_request(), status="manual_review_required",
                        reason="429", asset_path="x.jpg")


def test_native_decision_requires_brief():
    with pytest.raises(ValidationError):
        EditorialDecision(decision_id="dec-002", request_id="req-s016-b01",
                          kind="native_composition",
                          justification="Достаточно длинное обоснование решения.",
                          editor="alexey")


def test_justification_cannot_be_short():
    with pytest.raises(ValidationError):
        EditorialDecision(decision_id="dec-003", request_id="req-s016-b01",
                          kind="keep_blocked", justification="нет", editor="alexey")


def test_decision_must_match_request():
    with pytest.raises(ValueError):
        apply_editorial_decision(_blocked(), _native(rid="req-other"))


def test_cannot_decide_on_resolved_request():
    with pytest.raises(ValueError):
        apply_editorial_decision(_resolved(), _native())


def test_native_decision_produces_planned_outcome():
    outcome = continue_after_failure(_blocked(), _native())
    assert outcome.status == "native_composition_planned"
    assert outcome.native_brief
    assert outcome.original_reason.startswith("Pixabay CDN 429")
    assert len(outcome.audit_fingerprint) == 64


def test_fingerprint_changes_with_justification():
    first = apply_editorial_decision(_blocked(), _native())
    other = _native()
    other.justification = "Другое обоснование: заменяем документ временной шкалой событий."
    second = apply_editorial_decision(_blocked(), other)
    assert first.audit_fingerprint != second.audit_fingerprint


def test_keep_blocked_stays_blocked():
    decision = EditorialDecision(decision_id="dec-004", request_id="req-s016-b01",
                                 kind="keep_blocked",
                                 justification="Исторический документ незаменим графикой.",
                                 editor="alexey")
    outcome = continue_after_failure(_blocked(), decision)
    assert outcome.status == "blocked"
    assert outcome.native_brief is None


def test_alternative_source_requires_provider():
    with pytest.raises(ValidationError):
        EditorialDecision(decision_id="dec-005", request_id="req-s016-b01",
                          kind="alternative_source",
                          justification="Пробуем другой разрешённый источник материала.",
                          editor="alexey")


def test_journal_keeps_full_history(tmp_path):
    res = _blocked()
    decision = _native()
    outcome = apply_editorial_decision(res, decision)
    path = write_decision_journal(tmp_path, res, decision, outcome)
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["automatic_substitution"] is False
    assert record["request"]["request_id"] == "req-s016-b01"
    assert record["resolution"]["attempts"][0]["status_code"] == 429
    assert record["decision"]["editor"] == "alexey"
    assert record["outcome"]["audit_fingerprint"] == outcome.audit_fingerprint
'''


def write_file(rel: str, text: str) -> None:
    path = ROOT / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        old = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if old == text.replace("\r\n", "\n"):
            print("[skip] уже установлен:", rel)
            return
        print("[stop] файл уже существует и отличается:", rel)
        print("       Ничего не перезаписано. Переименуй старый файл и запусти снова.")
        raise SystemExit(1)
    path.write_text(text, encoding="utf-8", newline="\n")
    print("[ok] создан:", rel)


def make_zip() -> Path:
    zpath = ROOT / "KadrFarm_editorial_resolution_v1.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MODULE_REL, MODULE_SRC)
        archive.writestr(TEST_REL, TEST_SRC)
    print("[ok] архив создан:", zpath.name)
    return zpath


def run(args: list[str]) -> int:
    print(">", " ".join(args), flush=True)
    return subprocess.call(args, cwd=ROOT)


def main() -> int:
    if not (ROOT / "src" / "kadr_farm").is_dir():
        print("Запусти скрипт из корня проекта KadrFarm.")
        return 1

    make_zip()
    write_file(MODULE_REL, MODULE_SRC)
    write_file(TEST_REL, TEST_SRC)

    print("")
    print("=== Новые тесты ===")
    new_code = run([sys.executable, "-m", "pytest", "-q", TEST_REL])

    print("")
    print("=== Весь набор ===")
    all_code = run([sys.executable, "-m", "pytest", "-q"])

    print("")
    if new_code == 0 and all_code == 0:
        print("ГОТОВО. Модуль установлен, новые и старые тесты зелёные.")
        print("Дальше: подключить continue_after_failure в путь EP001 и закоммитить.")
    else:
        print("ЕСТЬ ОШИБКИ. Пришли вывод — разберём. Файлы созданы, но ничего не сломано:")
        print("модуль пока никем не импортируется.")
    return 0 if (new_code == 0 and all_code == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())