from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kadr_farm.config import ProviderConfig
from kadr_farm.production_recovery import ProductionJournal
import kadr_farm.visual_story_directors_v2 as directors_module
from kadr_farm.visual_story_contract_v2 import SceneCompositionPlan, VisualStoryPlan
from kadr_farm.visual_story_director_prompts_v2 import (
    SCENE_SYSTEM_PROMPT,
    SCENE_PROMPT_VERSION,
    GLOBAL_PROMPT_VERSION,
    GLOBAL_OUTPUT_PROFILE_VERSION,
    GLOBAL_TARGET_COMPLETION_TOKENS,
    GLOBAL_SYSTEM_PROMPT,
    global_user_payload,
    GLOBAL_REASONING_EFFORT_ENV,
    SCENE_REASONING_EFFORT_ENV,
    SCENE_HISTORY_MAX_BYTES,
    SCENE_PROMPT_MAX_BYTES,
    DIRECTOR_REQUEST_MAX_BYTES,
    compact_scene_history,
    scene_user_payload,
)
from kadr_farm.visual_story_directors_v2 import (
    DirectorConfigurationError,
    DirectorResponseError,
    VisualStoryDirectorsV2,
    canonical_storyboard_sha256,
    _normalize_scene_speech_anchor_offsets,
)

FIXTURES = Path(__file__).parent / "fixtures" / "visual_story_contract_v2"


@pytest.fixture(autouse=True)
def _isolate_cp05_reasoning_environment(monkeypatch):
    """Keep test defaults deterministic; individual tests opt into custom levels."""
    monkeypatch.delenv(GLOBAL_REASONING_EFFORT_ENV, raising=False)
    monkeypatch.delenv(SCENE_REASONING_EFFORT_ENV, raising=False)


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _storyboard():
    return {
        "title": "Проверяем уверенный ответ",
        "scenes": [
            {"id": "s_001", "voice_text": "Нейросеть уверенно отвечает, даже когда ошибается."},
            {"id": "s_002", "voice_text": "Но убедительный тон не доказывает достоверность ответа."},
        ],
    }


def _global_payload(storyboard):
    data = _fixture("global_plan_valid.json")
    data["storyboard_sha256"] = canonical_storyboard_sha256(storyboard)
    return data


def _scene_one_payload(storyboard):
    voice = storyboard["scenes"][0]["voice_text"]
    return {
        "schema_version": "2.0",
        "scene_id": "s_001",
        "source_text_sha256": hashlib.sha256(voice.encode("utf-8")).hexdigest(),
        "scene_purpose": "Показать убедительный ответ до проверки его содержания.",
        "shots": [{
            "shot_id": "s_001_shot_01",
            "editorial_purpose": "Сначала показать внешнюю уверенность ответа.",
            "visual_summary": "Крупная типографическая композиция с уверенной формулировкой и спокойным фоном.",
            "speech_anchors": [{
                "anchor_id": "a_opening", "source_scene_id": "s_001",
                "char_start": 0, "char_end": len(voice),
                "text_excerpt": voice, "role": "opening",
            }],
            "composition": {
                "layout_intent": "Одна доминирующая типографическая композиция.",
                "objects": [{
                    "object_id": "answer_headline", "kind": "text", "role": "focal",
                    "layer": {"region": "center", "anchor": "center", "size": "large"},
                    "content": {"text": "УВЕРЕННЫЙ ОТВЕТ", "semantic_role": "headline",
                                "alignment": "center", "hierarchy": "primary"},
                }],
            },
            "events": [],
            "continuity": {"incoming": [], "outgoing": []},
            "fallback_policy": {"asset_miss": "revise_director_plan",
                                "unsupported_renderer_action": "block_execution",
                                "approved_visual_substitution": False},
        }],
    }


def _scene_two_payload():
    return _fixture("scene_plan_contrast_valid.json")


class _Completions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self.responses:
            raise AssertionError("unexpected provider call")
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        finish_reason = "stop"
        if isinstance(value, tuple) and len(value) == 2:
            value, finish_reason = value
        return SimpleNamespace(
            id=f"fake-{len(self.calls)}", created=1,
            usage={"total_tokens": 30},
            choices=[SimpleNamespace(
                finish_reason=finish_reason,
                message=SimpleNamespace(content=value, refusal=None),
            )],
        )


class _Client:
    def __init__(self, responses):
        self.chat = SimpleNamespace(completions=_Completions(responses))


def _settings(include_secondary=True):
    providers = [ProviderConfig("primary", "https://mws.example/v1", "unused", "mws-model", 300.0)]
    if include_secondary:
        providers.append(ProviderConfig("secondary", "http://localhost:11434/v1", "unused", "local-model", 900.0))
    return SimpleNamespace(providers=providers)


def _json(value):
    return json.dumps(value, ensure_ascii=False)

def _fenced_json(value):
    return "```json\n" + _json(value) + "\n```"


def test_global_director_v2_4_uses_compact_single_plan_profile_without_splitting_scenes():
    from kadr_farm.visual_story_directors_v2 import _schema_for_provider

    storyboard = {
        "title": "Длинный тестовый ролик",
        "scenes": [
            {"id": f"s_{index:03d}", "voice_text": f"Дословный фрагмент речи номер {index}."}
            for index in range(1, 29)
        ],
    }
    digest = canonical_storyboard_sha256(storyboard)
    payload = json.loads(global_user_payload(
        storyboard, digest, _schema_for_provider(VisualStoryPlan)
    ))
    schema = _schema_for_provider(VisualStoryPlan)

    assert GLOBAL_PROMPT_VERSION == "global-director-v2.4"
    assert GLOBAL_OUTPUT_PROFILE_VERSION == "compact-whole-video-plan-v1.0"
    assert GLOBAL_TARGET_COMPLETION_TOKENS == 5500
    assert payload["output_profile"]["single_global_plan"] is True
    assert payload["output_profile"]["must_cover_every_scene"] is True
    assert payload["output_profile"]["optional_arcs_and_motifs_only_when_genuinely_recurring"] is True
    assert payload["output_profile"]["maximum_arcs"] == 2
    assert payload["output_profile"]["maximum_motifs"] == 3
    assert payload["output_profile"]["target_completion_tokens"] == 5500
    assert [scene["id"] for scene in payload["authoritative_storyboard"]["scenes"]] == [
        f"s_{index:03d}" for index in range(1, 29)
    ]
    assert [scene["voice_text"] for scene in payload["authoritative_storyboard"]["scenes"]] == [
        f"Дословный фрагмент речи номер {index}." for index in range(1, 29)
    ]

    # A compact provider-profile response for all scenes remains valid under the
    # unchanged canonical Pydantic contract; coverage is not traded for brevity.
    compact_plan = {
        "schema_version": "2.0",
        "plan_id": "ep001_global_compact",
        "title": storyboard["title"],
        "storyboard_sha256": digest,
        "visual_thesis": "Проверяемость важнее уверенного визуального обещания.",
        "arc_summary": "От уверенного заявления — к разбору доказательств и самостоятельной проверке.",
        "style": {
            "visual_language": "Редакционная инфографика и документальные детали.",
            "palette": ["#172033", "#F4F1E8", "#D84A3A"],
            "typography": "editorial_sans",
            "contrast": "high",
            "texture": "clean",
            "camera_language": ["locked", "measured_push"],
            "motion_language": ["reveal", "hold"],
        },
        "arc": [],
        "motifs": [],
        "scenes": [
            {
                "scene_id": scene["id"],
                "narrative_role": "hook" if index == 1 else "development",
                "visual_purpose": "Показать текущий смысловой шаг без дублирования общей стилистики.",
                "visual_strategy": "Один точный образ, отражающий мысль этой сцены и её роль в развитии ролика.",
                "dominant_visual_modes": ["typography"],
                "planned_shot_count": None,
                "relation_to_previous": {
                    "kind": "introduces" if index == 1 else "continues",
                    "source_scene_id": None if index == 1 else f"s_{index-1:03d}",
                    "reason": "Открывает визуальную историю." if index == 1 else "Продолжает предыдущий тезис.",
                },
                "motif_refs": [],
            }
            for index, scene in enumerate(storyboard["scenes"], 1)
        ],
    }
    validated = VisualStoryPlan.model_validate(compact_plan)
    assert len(validated.scenes) == 28
    assert [item.scene_id for item in validated.scenes] == [f"s_{i:03d}" for i in range(1, 29)]

    assert schema["properties"]["visual_thesis"]["maxLength"] == 180
    assert schema["properties"]["arc_summary"]["maxLength"] == 360
    scene_schema = schema["$defs"]["GlobalSceneDirection"]["properties"]
    assert scene_schema["visual_purpose"]["maxLength"] == 120
    assert scene_schema["visual_strategy"]["maxLength"] == 170
    assert scene_schema["dominant_visual_modes"]["maxItems"] == 2
    relation_schema = schema["$defs"]["SceneRelation"]["properties"]
    assert relation_schema["reason"]["maxLength"] == 90
    assert "один JSON-объект" in GLOBAL_SYSTEM_PROMPT
    assert "до 2 дуг и до 3 мотивов" in GLOBAL_SYSTEM_PROMPT


def test_global_provider_schema_is_a_strict_subset_of_canonical_contract():
    from kadr_farm.visual_story_contract_v2.global_plan import VisualStoryPlan as CanonicalPlan
    from kadr_farm.visual_story_directors_v2 import _schema_for_provider

    canonical = CanonicalPlan.model_json_schema()
    provider = _schema_for_provider(VisualStoryPlan)
    # Provider limits only become stricter; field types and required scene coverage remain.
    assert provider["properties"]["visual_thesis"]["maxLength"] < canonical["properties"]["visual_thesis"]["maxLength"]
    assert provider["properties"]["arc_summary"]["maxLength"] < canonical["properties"]["arc_summary"]["maxLength"]
    assert provider["properties"]["scenes"]["minItems"] == canonical["properties"]["scenes"]["minItems"]
    assert provider["properties"]["scenes"]["maxItems"] == canonical["properties"]["scenes"]["maxItems"]
    assert set(canonical["required"]).issubset(set(provider["required"]))


def test_global_once_then_scene_directors_sequentially_with_history_and_no_fallback(tmp_path, monkeypatch):
    monkeypatch.delenv(GLOBAL_REASONING_EFFORT_ENV, raising=False)
    monkeypatch.delenv(SCENE_REASONING_EFFORT_ENV, raising=False)
    storyboard = _storyboard()
    client = _Client([_fenced_json(_global_payload(storyboard)),
                      _json(_scene_one_payload(storyboard)),
                      _json(_scene_two_payload())])
    journal = ProductionJournal(tmp_path / "run")
    result = VisualStoryDirectorsV2(_settings(), journal, client=client).run(storyboard)

    assert [plan.scene_id for plan in result.scene_plans] == ["s_001", "s_002"]
    assert "required_json_schema" not in client.chat.completions.calls[0]["messages"][1]["content"]
    assert "required_json_schema" not in client.chat.completions.calls[1]["messages"][1]["content"]
    assert len(client.chat.completions.calls) == 3  # exactly one request per logical task
    assert all("response_format" not in call for call in client.chat.completions.calls)
    expected_models = [VisualStoryPlan, SceneCompositionPlan, SceneCompositionPlan]
    for call, output_model in zip(client.chat.completions.calls, expected_models):
        schema_text = json.dumps(
            directors_module._schema_for_provider(output_model),
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        effective_system = call["messages"][0]["content"]
        assert "СТРОГО СЛЕДУЙ ЭТОЙ JSON SCHEMA" in effective_system
        assert schema_text in effective_system
    assert [call["max_completion_tokens"] for call in client.chat.completions.calls] == [8500, 7000, 7000]
    assert all("max_tokens" not in call for call in client.chat.completions.calls)
    assert [call["reasoning_effort"] for call in client.chat.completions.calls] == ["none", "none", "none"]
    assert journal.state["run_context"]["request_policy"]["reasoning_effort"] == {"global": "none", "scene": "none"}
    assert journal.state["run_context"]["request_policy"]["request_format_mode"] == "prompt_only"
    assert journal.state["run_context"]["request_policy"]["max_http_attempts_per_logical_task"] == 1
    call_files = list((tmp_path / "run" / "recovery" / "model_calls").glob("*.json"))
    assert len(call_files) == 3
    saved_requests = [json.loads(path.read_text(encoding="utf-8"))["request"] for path in call_files]
    assert {item["reasoning_effort"] for item in saved_requests} == {"none"}
    assert {item["max_completion_tokens"] for item in saved_requests} == {7000, 8500}
    assert {item["request_format_mode"] for item in saved_requests} == {"prompt_only"}
    assert all(item["response_format"] is None for item in saved_requests)
    assert all(item["effective_system_prompt"] for item in saved_requests)
    assert [call["model"] for call in client.chat.completions.calls] == ["mws-model"] * 3
    first_scene_payload = json.loads(
        client.chat.completions.calls[1]["messages"][1]["content"]
    )
    expected_scene_hash = hashlib.sha256(
        storyboard["scenes"][0]["voice_text"].encode("utf-8")
    ).hexdigest()
    assert first_scene_payload["source_text_sha256"] == expected_scene_hash
    second_scene_prompt = client.chat.completions.calls[2]["messages"][1]["content"]
    second_payload = json.loads(second_scene_prompt)
    assert len(second_payload["validated_scene_history"]["recent_full_validated_scene_plans_in_source_order"]) == 1
    assert second_payload["validated_scene_history"]["earlier_validated_scene_summaries_in_source_order"] == []
    assert second_payload["validated_scene_history"]["recent_full_validated_scene_plans_in_source_order"][0]["scene_id"] == "s_001"
    assert journal.state["policy"]["automatic_provider_fallback"] is False
    assert journal.state["run_status"] == "complete"


def test_completed_global_and_scene_checkpoints_are_reused_on_resume(tmp_path):
    storyboard = _storyboard()
    journal = ProductionJournal(tmp_path / "resume")
    first_client = _Client([_json(_global_payload(storyboard)),
                            _json(_scene_one_payload(storyboard)),
                            _json(_scene_two_payload())])
    first = VisualStoryDirectorsV2(_settings(), journal, client=first_client).run(storyboard)
    assert len(first_client.chat.completions.calls) == 3

    resumed_journal = ProductionJournal(tmp_path / "resume")
    empty_client = _Client([])
    resumed = VisualStoryDirectorsV2(_settings(), resumed_journal, client=empty_client).run(storyboard)
    assert len(empty_client.chat.completions.calls) == 0
    assert resumed.global_plan.model_dump(mode="json") == first.global_plan.model_dump(mode="json")
    assert [x.model_dump(mode="json") for x in resumed.scene_plans] == [
        x.model_dump(mode="json") for x in first.scene_plans
    ]


def test_failed_second_scene_preserves_first_scene_checkpoint(tmp_path):
    storyboard = _storyboard()
    journal = ProductionJournal(tmp_path / "partial")
    broken = copy.deepcopy(_scene_two_payload())
    broken["scene_id"] = "wrong_scene"
    first_client = _Client([_json(_global_payload(storyboard)),
                            _json(_scene_one_payload(storyboard)), _json(broken)])
    with pytest.raises(DirectorResponseError):
        VisualStoryDirectorsV2(_settings(), journal, client=first_client).run(storyboard)
    assert journal.state["tasks"][f"visual_story:scene:s_001:{SCENE_PROMPT_VERSION}"]["status"] == "completed"
    assert journal.state["tasks"][f"visual_story:scene:s_002:{SCENE_PROMPT_VERSION}"]["status"] == "rejected"

    resumed_journal = ProductionJournal(tmp_path / "partial")
    repair_client = _Client([_json(_scene_two_payload())])
    resumed = VisualStoryDirectorsV2(_settings(), resumed_journal, client=repair_client).run(storyboard)
    assert [plan.scene_id for plan in resumed.scene_plans] == ["s_001", "s_002"]
    assert len(repair_client.chat.completions.calls) == 1


def test_invalid_incoming_continuity_rejects_current_scene_and_preserves_prefix(tmp_path):
    storyboard = _storyboard()
    bad_second = copy.deepcopy(_scene_two_payload())
    bad_second["shots"][0]["continuity"]["incoming"][0]["reference"]["shot_id"] = "missing_shot"
    journal = ProductionJournal(tmp_path / "bad-incoming")
    client = _Client([_json(_global_payload(storyboard)),
                      _json(_scene_one_payload(storyboard)), _json(bad_second)])

    with pytest.raises(DirectorResponseError):
        VisualStoryDirectorsV2(_settings(), journal, client=client).run(storyboard)

    assert journal.state["tasks"][f"visual_story:scene:s_001:{SCENE_PROMPT_VERSION}"]["status"] == "completed"
    assert journal.state["tasks"][f"visual_story:scene:s_002:{SCENE_PROMPT_VERSION}"]["status"] == "rejected"


def test_invalid_outgoing_link_rejects_its_originating_earlier_scene(tmp_path):
    storyboard = _storyboard()
    bad_first = _scene_one_payload(storyboard)
    bad_first["shots"][0]["continuity"]["outgoing"] = [{
        "relation": "contrast",
        "reference": {"scene_id": "s_002", "shot_id": "missing_future_shot"},
        "reason": "Ссылка намеренно указывает на отсутствующую композицию следующей сцены.",
    }]
    journal = ProductionJournal(tmp_path / "bad-outgoing")
    client = _Client([_json(_global_payload(storyboard)),
                      _json(bad_first), _json(_scene_two_payload())])

    with pytest.raises(DirectorResponseError):
        VisualStoryDirectorsV2(_settings(), journal, client=client).run(storyboard)

    assert journal.state["tasks"][f"visual_story:scene:s_001:{SCENE_PROMPT_VERSION}"]["status"] == "rejected"
    assert journal.state["tasks"][f"visual_story:scene:s_002:{SCENE_PROMPT_VERSION}"]["status"] == "completed"

    resumed_journal = ProductionJournal(tmp_path / "bad-outgoing")
    repair_client = _Client([_json(_scene_one_payload(storyboard)), _json(_scene_two_payload())])
    resumed = VisualStoryDirectorsV2(_settings(), resumed_journal, client=repair_client).run(storyboard)
    assert [plan.scene_id for plan in resumed.scene_plans] == ["s_001", "s_002"]
    assert len(repair_client.chat.completions.calls) == 2



def test_outgoing_continuity_to_later_shot_in_same_scene_is_valid(tmp_path):
    storyboard = _storyboard()
    payload = _scene_one_payload(storyboard)
    first_shot = payload["shots"][0]
    first_shot["continuity"]["outgoing"] = [{
        "relation": "composition",
        "reference": {"scene_id": "s_001", "shot_id": "s_001_shot_02"},
        "reason": "Следующая композиция продолжает действие внутри той же сцены.",
    }]
    second_shot = copy.deepcopy(first_shot)
    second_shot["shot_id"] = "s_001_shot_02"
    second_shot["speech_anchors"][0]["anchor_id"] = "a_second_shot"
    second_shot["continuity"] = {"incoming": [], "outgoing": []}
    payload["shots"].append(second_shot)
    plan = SceneCompositionPlan.model_validate(payload)

    directors = VisualStoryDirectorsV2(
        _settings(), ProductionJournal(tmp_path / "same-scene"), client=_Client([])
    )
    directors._validate_available_continuity([plan], ["s_001", "s_002"])


def test_primary_request_failure_never_calls_secondary(tmp_path):
    storyboard = _storyboard()
    client = _Client([RuntimeError("MWS connection failed")])
    journal = ProductionJournal(tmp_path / "primary-failure")

    with pytest.raises(DirectorResponseError, match="no provider fallback"):
        VisualStoryDirectorsV2(_settings(), journal, client=client).run(storyboard)

    assert len(client.chat.completions.calls) == 1
    assert client.chat.completions.calls[0]["model"] == "mws-model"
    assert journal.state["tasks"]["visual_story:global:global-director-v2.4"]["status"] == "failed"

def test_secondary_only_configuration_is_rejected_without_provider_call(tmp_path):
    settings = SimpleNamespace(providers=[
        ProviderConfig("secondary", "http://localhost:11434/v1", "unused", "local-model", 900.0)
    ])
    with pytest.raises(DirectorConfigurationError):
        VisualStoryDirectorsV2(settings, ProductionJournal(tmp_path / "no-primary"), client=_Client([]))


def test_validation_policy_version_is_part_of_request_fingerprint(tmp_path, monkeypatch):
    directors = VisualStoryDirectorsV2(
        _settings(), ProductionJournal(tmp_path / "validator-fingerprint"), client=_Client([])
    )
    schema = directors_module._schema_for_provider(VisualStoryPlan)
    kwargs = {
        "system_prompt": "system",
        "user_prompt": "user",
        "temperature": 0.2,
        "max_completion_tokens": 100,
        "reasoning_effort": "none",
    }
    first = directors._request_fingerprint(VisualStoryPlan, schema, **kwargs)
    monkeypatch.setattr(
        directors_module, "VALIDATION_POLICY_VERSION", "visual-story-validator-test-override"
    )
    second = directors._request_fingerprint(VisualStoryPlan, schema, **kwargs)
    assert first != second



def test_request_format_mode_is_part_of_request_fingerprint(tmp_path, monkeypatch):
    directors = VisualStoryDirectorsV2(
        _settings(), ProductionJournal(tmp_path / "format-fingerprint"), client=_Client([])
    )
    schema = directors_module._schema_for_provider(VisualStoryPlan)
    kwargs = {
        "system_prompt": "system", "user_prompt": "user", "temperature": 0.2,
        "max_completion_tokens": 100, "reasoning_effort": "none",
    }
    prompt_only_fp = directors._request_fingerprint(VisualStoryPlan, schema, **kwargs)
    monkeypatch.setattr(directors_module, "REQUEST_FORMAT_MODE", "json_schema")
    other_mode_fp = directors._request_fingerprint(VisualStoryPlan, schema, **kwargs)
    assert prompt_only_fp != other_mode_fp


def test_global_and_scene_reasoning_effort_are_independently_configurable(tmp_path, monkeypatch):
    monkeypatch.setenv(GLOBAL_REASONING_EFFORT_ENV, "medium")
    monkeypatch.setenv(SCENE_REASONING_EFFORT_ENV, "none")
    storyboard = _storyboard()
    client = _Client([_json(_global_payload(storyboard)),
                      _json(_scene_one_payload(storyboard)),
                      _json(_scene_two_payload())])
    journal = ProductionJournal(tmp_path / "reasoning-settings")

    VisualStoryDirectorsV2(_settings(), journal, client=client).run(storyboard)

    assert [call["reasoning_effort"] for call in client.chat.completions.calls] == [
        "medium", "none", "none"
    ]
    assert journal.state["run_context"]["request_policy"]["reasoning_effort"] == {
        "global": "medium", "scene": "none"
    }


def test_length_finish_reason_is_reported_as_truncation_and_not_cached(tmp_path):
    storyboard = _storyboard()
    partial = '{"schema_version":"2.0"'
    client = _Client([(partial, "length")])
    journal = ProductionJournal(tmp_path / "truncated")
    directors = VisualStoryDirectorsV2(_settings(), journal, client=client)

    with pytest.raises(DirectorResponseError, match="max_completion_tokens=8500"):
        directors.run(storyboard)

    task = journal.state["tasks"]["visual_story:global:global-director-v2.4"]
    assert task["status"] == "rejected"
    call_path = tmp_path / "truncated" / task["model_calls"][0]
    call = json.loads(call_path.read_text(encoding="utf-8"))
    assert call["response_metadata"]["finish_reason"] == "length"
    assert call["validation"]["status"] == "failed"
    assert "was truncated" in call["validation"]["error"]


def test_invalid_reasoning_effort_is_rejected_before_provider_call(tmp_path, monkeypatch):
    monkeypatch.setenv(GLOBAL_REASONING_EFFORT_ENV, "turbo")
    client = _Client([])
    with pytest.raises(DirectorConfigurationError, match=GLOBAL_REASONING_EFFORT_ENV):
        VisualStoryDirectorsV2(_settings(), ProductionJournal(tmp_path / "bad-reasoning"), client=client)
    assert client.chat.completions.calls == []


def test_reasoning_effort_changes_request_fingerprint(tmp_path, monkeypatch):
    monkeypatch.delenv(GLOBAL_REASONING_EFFORT_ENV, raising=False)
    monkeypatch.delenv(SCENE_REASONING_EFFORT_ENV, raising=False)
    directors = VisualStoryDirectorsV2(
        _settings(), ProductionJournal(tmp_path / "reasoning-fingerprint"), client=_Client([])
    )
    schema = directors_module._schema_for_provider(VisualStoryPlan)
    common = {
        "system_prompt": "system", "user_prompt": "user",
        "temperature": 0.2, "max_completion_tokens": 100,
    }
    none_fp = directors._request_fingerprint(
        VisualStoryPlan, schema, reasoning_effort="none", **common
    )
    medium_fp = directors._request_fingerprint(
        VisualStoryPlan, schema, reasoning_effort="medium", **common
    )
    larger_budget_fp = directors._request_fingerprint(
        VisualStoryPlan, schema, reasoning_effort="none",
        **{**common, "max_completion_tokens": 101},
    )
    assert none_fp != medium_fp
    assert none_fp != larger_budget_fp


def test_prompt_only_request_embeds_exact_schema_and_sends_one_http_request(tmp_path):
    storyboard = _storyboard()
    valid_response = _fenced_json(_global_payload(storyboard))
    client = _Client([valid_response])
    directors = VisualStoryDirectorsV2(
        _settings(), ProductionJournal(tmp_path / "format-prompt-only"), client=client
    )
    schema = directors_module._schema_for_provider(VisualStoryPlan)
    raw, metadata = directors._request(
        "system", "user", schema,
        temperature=0.2, max_completion_tokens=100, reasoning_effort="none",
    )
    from kadr_farm.common import parse_json_response
    assert parse_json_response(raw)["storyboard_sha256"] == canonical_storyboard_sha256(storyboard)
    assert len(client.chat.completions.calls) == 1
    call = client.chat.completions.calls[0]
    assert "response_format" not in call
    assert call["max_completion_tokens"] == 100
    assert call["reasoning_effort"] == "none"
    schema_json = json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert schema_json in call["messages"][0]["content"]
    assert "Верни один JSON-объект" in call["messages"][0]["content"]
    assert metadata["format_mode"] == "prompt_only"
    assert metadata["response_format_sent"] is False


@pytest.mark.parametrize("message", [
    "model unsupported",
    "invalid schema",
    "endpoint does not support this model",
])
def test_unrelated_errors_do_not_trigger_format_negotiation(tmp_path, message):
    client = _Client([RuntimeError(message)])
    directors = VisualStoryDirectorsV2(
        _settings(), ProductionJournal(tmp_path / "no-unrelated-retry"), client=client
    )
    with pytest.raises(RuntimeError):
        directors._request(
            "system", "user", directors_module._schema_for_provider(VisualStoryPlan),
            temperature=0.2, max_completion_tokens=100, reasoning_effort="none",
        )
    assert len(client.chat.completions.calls) == 1


def test_prompt_does_not_import_legacy_quota_rules():
    assert "обязательные мотивы" in SCENE_SYSTEM_PROMPT
    assert "Не вводи обязательные мотивы" in SCENE_SYSTEM_PROMPT
    assert "минимальной доли" not in SCENE_SYSTEM_PROMPT



def _history_plan(scene_id: str, *, label: str = "Повторяющийся визуальный мотив"):
    return {
        "schema_version": "2.0",
        "scene_id": scene_id,
        "scene_purpose": "Показать развитие визуальной мысли и сохранить смысловую связь.",
        "shots": [{
            "shot_id": f"{scene_id}_shot_01",
            "editorial_purpose": "Сопоставить новый смысл с предыдущим визуальным решением.",
            "visual_summary": "Композиция с устойчивым визуальным мотивом и читаемыми деталями.",
            "composition": {"objects": [{
                "object_id": f"{scene_id}_object_01",
                "continuity_id": f"motif_{scene_id}",
                "kind": "text",
                "role": "focal",
                "content": {"text": label},
            }]},
            "continuity": {
                "incoming": [{
                    "relation": "object",
                    "reference": {"scene_id": "s_001", "shot_id": "s_001_shot_01",
                                  "object_id": "s_001_object_01"},
                    "continuity_id": "motif_s_001",
                    "reason": "Продолжение ранее введённого визуального мотива.",
                }],
                "outgoing": [],
            },
        }],
    }


def test_scene_history_keeps_recent_full_and_compacts_older_plans():
    history = [_history_plan(f"s_{index:03d}") for index in range(1, 6)]
    compact = compact_scene_history(history)
    older = compact["earlier_validated_scene_summaries_in_source_order"]
    recent = compact["recent_full_validated_scene_plans_in_source_order"]
    assert [item[0] for item in older] == ["s_001", "s_002", "s_003"]
    assert [item["scene_id"] for item in recent] == ["s_004", "s_005"]
    # Compact shot tuple: [shot_id, visual, continuity_objects, incoming, outgoing].
    assert older[0][2][0][2][0][0] == "s_001_object_01"
    assert older[0][2][0][3][0][2] == "s_001_shot_01"


def test_scene_history_budget_fails_closed_instead_of_silently_truncating():
    huge_history = []
    for index in range(1, 90):
        plan = _history_plan(f"s_{index:03d}")
        plan["shots"] = [
            _history_plan(f"s_{index:03d}_{shot:03d}")["shots"][0]
            for shot in range(1, 30)
        ]
        huge_history.append(plan)
    with pytest.raises(ValueError, match="compact-history budget"):
        compact_scene_history(huge_history)


def test_scene_prompt_budget_fails_before_provider_request():
    history = []
    with pytest.raises(ValueError, match="prompt exceeds the configured preflight budget"):
        scene_user_payload(
            storyboard_sha256="a" * 64,
            source_text_sha256="b" * 64,
            current_scene={"id": "s_001", "voice_text": "x" * (SCENE_HISTORY_MAX_BYTES * 3)},
            global_plan={}, scene_direction={}, previous_neighbor=None,
            next_neighbor=None, validated_scene_history=history, schema={},
        )



def test_scene_history_budget_supports_a_typical_43_scene_storyboard():
    history = []
    for index in range(1, 44):
        plan = _history_plan(f"s_{index:03d}")
        base = plan["shots"][0]
        plan["shots"] = []
        for shot_index in range(1, 3):
            shot = copy.deepcopy(base)
            shot["shot_id"] = f"s_{index:03d}_shot_{shot_index:02d}"
            objects = []
            for object_index in range(1, 5):
                objects.append({
                    "object_id": f"s_{index:03d}_shot_{shot_index:02d}_object_{object_index:02d}",
                    "continuity_id": (
                        f"motif_{index:03d}_{shot_index:02d}_{object_index:02d}"
                        if object_index == 1 else None
                    ),
                    "kind": "text",
                    "role": "focal" if object_index == 1 else "supporting",
                    "content": {"text": f"Проверяемый визуальный объект {index} {shot_index} {object_index}"},
                })
            shot["composition"] = {"objects": objects}
            plan["shots"].append(shot)
        history.append(plan)
    compact = compact_scene_history(history)
    encoded_size = len(json.dumps(compact, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")).encode("utf-8"))
    assert encoded_size <= SCENE_HISTORY_MAX_BYTES
    assert len(compact["earlier_validated_scene_summaries_in_source_order"]) == 41
    assert len(compact["recent_full_validated_scene_plans_in_source_order"]) == 2

    # Include the complete global plan and one current scene, as the real Scene Director sees them.
    source_scenes = [
        {"id": f"s_{index:03d}", "voice_text": f"Дикторская фраза для сцены {index}."}
        for index in range(1, 44)
    ]
    template = _global_payload({"title": "Длинный тест", "scenes": source_scenes[:2]})
    global_plan = copy.deepcopy(template)
    global_plan["scenes"] = []
    global_plan["arc"][0]["scene_ids"] = [scene["id"] for scene in source_scenes]
    for index, source in enumerate(source_scenes):
        direction = copy.deepcopy(template["scenes"][min(index, 1)])
        direction["scene_id"] = source["id"]
        global_plan["scenes"].append(direction)
    scene_prompt = scene_user_payload(
        storyboard_sha256="a" * 64,
        source_text_sha256="b" * 64,
        current_scene=source_scenes[-1],
        global_plan=global_plan,
        scene_direction=global_plan["scenes"][-1],
        previous_neighbor={"source_scene": source_scenes[-2],
                           "global_direction": global_plan["scenes"][-2]},
        next_neighbor=None,
        validated_scene_history=history[:-1],
        schema={},
    )
    assert len(scene_prompt.encode("utf-8")) <= SCENE_PROMPT_MAX_BYTES



def test_structured_request_budget_fails_before_provider_call(tmp_path):
    client = _Client([])
    directors = VisualStoryDirectorsV2(
        _settings(), ProductionJournal(tmp_path / "request-budget"), client=client
    )
    with pytest.raises(ValueError, match="prompt-only request exceeds the configured preflight budget"):
        directors._request(
            "s" * DIRECTOR_REQUEST_MAX_BYTES, "u", {}, temperature=0.2, max_completion_tokens=10, reasoning_effort="none"
        )
    assert client.chat.completions.calls == []


def test_scene_anchor_offsets_are_recomputed_from_unique_exact_source_excerpt():
    storyboard = _storyboard()
    payload = _scene_one_payload(storyboard)
    anchor = payload["shots"][0]["speech_anchors"][0]
    anchor["text_excerpt"] = "Нейросеть уверенно отвечает"
    anchor["char_start"] = 0
    anchor["char_end"] = 24  # Intentionally incorrect model-generated endpoint.

    normalized, audit = _normalize_scene_speech_anchor_offsets(
        payload, storyboard["scenes"][0]
    )

    assert normalized["shots"][0]["speech_anchors"][0]["text_excerpt"] == "Нейросеть уверенно отвечает"
    assert normalized["shots"][0]["speech_anchors"][0]["char_start"] == 0
    assert normalized["shots"][0]["speech_anchors"][0]["char_end"] == 27
    assert audit == [{
        "anchor_id": "a_opening",
        "shot_id": "s_001_shot_01",
        "original_char_start": 0,
        "original_char_end": 24,
        "normalized_char_start": 0,
        "normalized_char_end": 27,
        "offsets_changed": True,
        "method": "unique_exact_substring",
    }]
    plan = SceneCompositionPlan.model_validate(normalized)
    from kadr_farm.visual_story_contract_v2 import validate_scene_composition_plan
    validate_scene_composition_plan(plan, storyboard["scenes"][0])


def test_scene_anchor_offsets_reject_ambiguous_repeated_excerpt():
    scene = {"id": "s_repeat", "voice_text": "АБВ. АБВ."}
    payload = {
        "scene_id": "s_repeat",
        "shots": [{
            "shot_id": "shot_01",
            "speech_anchors": [{
                "anchor_id": "anchor_01",
                "source_scene_id": "s_repeat",
                "char_start": 0,
                "char_end": 3,
                "text_excerpt": "АБВ",
            }],
        }],
    }
    with pytest.raises(ValueError, match="occurs more than once"):
        _normalize_scene_speech_anchor_offsets(payload, scene)


def test_scene_anchor_offsets_reject_paraphrased_or_non_exact_excerpt():
    scene = {"id": "s_001", "voice_text": "Нейросеть уверенно отвечает."}
    payload = {
        "scene_id": "s_001",
        "shots": [{
            "shot_id": "shot_01",
            "speech_anchors": [{
                "anchor_id": "anchor_01",
                "source_scene_id": "s_001",
                "char_start": 0,
                "char_end": 10,
                "text_excerpt": "ИИ отвечает",
            }],
        }],
    }
    with pytest.raises(ValueError, match="not an exact substring"):
        _normalize_scene_speech_anchor_offsets(payload, scene)


def test_scene_prompt_explicitly_forbids_media_only_actions_on_text_and_shapes():
    prompt = SCENE_SYSTEM_PROMPT.lower()
    assert "pan, zoom, ken_burns, play, freeze_frame и crossfade" in SCENE_SYSTEM_PROMPT
    assert "kind=image" in SCENE_SYSTEM_PROMPT
    assert "kind=video" in SCENE_SYSTEM_PROMPT
    assert "не назначай эти действия тексту, shape" in prompt


def test_scene_anchor_normalization_is_journaled_and_raw_response_is_preserved(tmp_path):
    storyboard = _storyboard()
    scene_one = _scene_one_payload(storyboard)
    anchor = scene_one["shots"][0]["speech_anchors"][0]
    anchor["text_excerpt"] = "Нейросеть уверенно отвечает"
    anchor["char_start"] = 0
    anchor["char_end"] = 24

    raw_scene_one = _json(scene_one)
    client = _Client([
        _json(_global_payload(storyboard)),
        raw_scene_one,
        _json(_scene_two_payload()),
    ])
    journal = ProductionJournal(tmp_path / "normalized-run")
    result = VisualStoryDirectorsV2(
        _settings(), journal, client=client
    ).run(storyboard)

    normalized_anchor = result.scene_plans[0].shots[0].speech_anchors[0]
    assert normalized_anchor.text_excerpt == "Нейросеть уверенно отвечает"
    assert (normalized_anchor.char_start, normalized_anchor.char_end) == (0, 27)

    scene_call_files = []
    for path in (tmp_path / "normalized-run" / "recovery" / "model_calls").glob("*.json"):
        item = json.loads(path.read_text(encoding="utf-8"))
        if item.get("stage") == "visual_story_scene" and item.get("task_id", "").endswith("s_001:"):
            scene_call_files.append((path, item))
        elif item.get("stage") == "visual_story_scene" and ":s_001:" in item.get("task_id", ""):
            scene_call_files.append((path, item))
    assert len(scene_call_files) == 1
    _, saved = scene_call_files[0]
    assert saved["raw_response"] == raw_scene_one
    audit = saved["validation"]["normalization"]["speech_anchor_offsets"]
    assert audit[0]["offsets_changed"] is True
    assert (audit[0]["normalized_char_start"], audit[0]["normalized_char_end"]) == (0, 27)


def test_frozen_contract_still_rejects_zoom_on_text_object():
    from pydantic import ValidationError

    storyboard = _storyboard()
    payload = _scene_one_payload(storyboard)
    payload["shots"][0]["events"] = [{
        "event_id": "invalid_text_zoom",
        "target": {"object_id": "answer_headline"},
        "trigger": {"kind": "speech_anchor", "anchor_id": "a_opening"},
        "timing": {"duration": "long", "easing": "ease_in_out"},
        "action": "zoom",
        "movement": "in",
        "focus_region": "center",
    }]
    with pytest.raises(ValidationError, match="zoom requires an image or video target"):
        SceneCompositionPlan.model_validate(payload)



def test_scene_prompt_explicitly_defines_state_event_and_fallback_constraints():
    prompt = SCENE_SYSTEM_PROMPT
    assert SCENE_PROMPT_VERSION == "scene-director-v2.7"
    for state in (
        "hidden", "visible", "emphasized", "dimmed", "collapsed",
        "expanded", "transformed", "removed",
    ):
        assert state in prompt
    assert "entry_state: null" in prompt
    assert "progress_intent разрешён только для GraphicEvent с action=fill_progress" in prompt
    assert "Для VisibilityEvent с action=reveal" in prompt
    assert 'approved_visual_substitution=false' in prompt
    assert 'approved_visual_substitution=true' in prompt
    assert 'asset_miss="retry_search"' in prompt
    assert 'asset_miss="manual_review"' in prompt
    assert "entry_state: null и exit_state: null" in prompt
    assert "Условный пример — данные не проверены" in prompt
    assert "реальных на вид ссылок и цитат" in prompt
    assert "char_end исключителен" in prompt
    assert "reference.shot_id никогда" in prompt


def test_scene_prompt_forbids_unverified_overlay_facts_and_fake_sources():
    prompt = SCENE_SYSTEM_PROMPT
    assert "весь текст внутри визуальных объектов" in prompt
    assert "[имя], [дата], [источник], [ссылка]" in prompt
    assert "Не создавай реальных на вид ссылок и цитат" in prompt


def test_real_mws_scene_s001_v2_6_metadata_normalization_and_factual_guard():
    """Replay the saved production response; normalize only exact metadata, never fake facts."""
    from pydantic import ValidationError
    from kadr_farm.visual_story_contract_v2 import validate_scene_composition_plan

    fixture_root = Path(__file__).parent / "fixtures" / "visual_story_directors_v2"
    raw_payload = json.loads((fixture_root / "mws_scene_s001_response_invalid_v2_6.json").read_text(encoding="utf-8"))
    source_scene = json.loads((fixture_root / "mws_scene_s001_source_scene.json").read_text(encoding="utf-8"))

    normalized, audit = _normalize_scene_speech_anchor_offsets(raw_payload, source_scene)

    # Speech and text emphasis ranges are corrected only from unique, exact substrings.
    emphasis = [item for item in audit if "emphasis_span_index" in item]
    assert len(emphasis) == 1
    assert (emphasis[0]["normalized_char_start"], emphasis[0]["normalized_char_end"]) == (0, 16)
    anchors = [item for item in audit if "anchor_id" in item]
    assert len(anchors) == 2
    assert (anchors[0]["normalized_char_start"], anchors[0]["normalized_char_end"]) == (0, 153)

    # The three chat messages are local one-shot objects: explicit appear events own
    # their visibility transition, so boundary continuity states are null, not invented IDs.
    local_states = [item for item in audit if item.get("method") == "local_visibility_event_without_cross_shot_continuity_v1"]
    assert {item["object_id"] for item in local_states} == {"user_msg_1", "user_msg_2", "user_msg_3"}
    for shot in normalized["shots"]:
        for obj in shot["composition"]["objects"]:
            if obj["object_id"].startswith("user_msg_"):
                assert obj["continuity_id"] is None
                assert obj["entry_state"] is None and obj["exit_state"] is None
                assert obj["initial_state"] == "hidden"
                assert any(event["target"]["object_id"] == obj["object_id"] and event["action"] == "appear" for event in shot["events"])

    # A self-referential outgoing object link is retargeted only because exactly one
    # later shot contains the exact same continuity_id.
    link_audit = [item for item in audit if item.get("method") == "unique_directional_continuity_id_match"]
    assert len(link_audit) == 1
    assert link_audit[0]["normalized_reference_shot_id"] == "shot_02"
    assert link_audit[0]["normalized_reference_object_id"] == "chat_bg"
    scene_level_links = [item for item in audit if item.get("method") == "scene_level_relation_without_known_target_shot_v1"]
    assert len(scene_level_links) == 1
    assert scene_level_links[0]["target_scene_id"] == "s_002"
    assert normalized["shots"][1]["continuity"]["outgoing"][0]["reference"]["object_id"] is None
    assert normalized["shots"][1]["continuity"]["outgoing"][0]["continuity_id"] is None
    assert normalized["shots"][0]["continuity"]["outgoing"][0]["reference"]["shot_id"] == "shot_02"

    # Do NOT silently preserve the hallucinated year, author, archive name or URL.
    with pytest.raises(ValidationError, match="numeric text requires a trusted"):
        SceneCompositionPlan.model_validate(normalized)

    # Explicit editorial correction to clearly marked placeholders; not an automatic
    # normalizer behavior. The corrected visual plan now passes the frozen contract.
    corrected = copy.deepcopy(normalized)
    for shot in corrected["shots"]:
        for obj in shot["composition"]["objects"]:
            if obj["object_id"] == "ai_response":
                obj["content"]["text"] = (
                    "Условный пример — данные не проверены\n"
                    "Автор: [имя]\nДата: [дата]\n"
                    "Источник: [не проверен]\nСсылка: [не проверена]"
                )
                obj["content"]["emphasis_spans"] = []
    plan = SceneCompositionPlan.model_validate(corrected)
    validate_scene_composition_plan(plan, source_scene)
    assert plan.scene_id == "s_001" and len(plan.shots) == 2


def test_local_boundary_states_are_not_cleared_without_visibility_event():
    from pydantic import ValidationError

    storyboard = _storyboard()
    payload = _scene_one_payload(storyboard)
    payload["shots"][0]["composition"]["objects"][0]["exit_state"] = "visible"
    normalized, audit = _normalize_scene_speech_anchor_offsets(payload, storyboard["scenes"][0])
    assert normalized["shots"][0]["composition"]["objects"][0]["exit_state"] == "visible"
    assert not [item for item in audit if "cleared_exit_state" in item]
    with pytest.raises(ValidationError, match="entry_state/exit_state require continuity_id"):
        SceneCompositionPlan.model_validate(normalized)


def test_real_mws_scene_probe_v1_2_response_replays_exact_contract_failure_and_explicit_repair():
    """Keep the received MWS output as a regression fixture; never auto-repair semantics."""
    from pydantic import ValidationError
    from kadr_farm.visual_story_contract_v2 import validate_scene_composition_plan

    fixture_path = (
        Path(__file__).parent / "fixtures" / "visual_story_directors_v2"
        / "mws_scene_s001_response_invalid_v2_5.json"
    )
    raw_payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    source_scene = _storyboard()["scenes"][0]

    normalized, audit = _normalize_scene_speech_anchor_offsets(raw_payload, source_scene)
    anchor_audit = [item for item in audit if "anchor_id" in item]
    assert len(anchor_audit) == 1
    assert anchor_audit[0]["offsets_changed"] is True
    assert (anchor_audit[0]["normalized_char_start"], anchor_audit[0]["normalized_char_end"]) == (0, 50)

    with pytest.raises(ValidationError) as rejected:
        SceneCompositionPlan.model_validate(normalized)
    error_text = str(rejected.value)
    assert "entry_state" in error_text and "fade_in" in error_text
    assert "progress_intent" in error_text and "Extra inputs are not permitted" in error_text
    assert "visual substitution requires an explicit asset/plan revision policy" in error_text

    # These are explicit semantic decisions, not runtime normalizations:
    # a newly introduced object has no prior entry state; reveal has no progress
    # parameter; retry_search does not authorize visual substitution.
    corrected = copy.deepcopy(normalized)
    corrected["shots"][0]["composition"]["objects"][1]["entry_state"] = None
    corrected["shots"][0]["events"][0].pop("progress_intent", None)
    corrected["shots"][0]["fallback_policy"]["approved_visual_substitution"] = False

    plan = SceneCompositionPlan.model_validate(corrected)
    validate_scene_composition_plan(plan, source_scene)
    assert plan.scene_id == "s_001"
    assert len(plan.shots) == 1
    assert plan.shots[0].fallback_policy.asset_miss == "retry_search"
    assert plan.shots[0].fallback_policy.approved_visual_substitution is False
