import json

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
