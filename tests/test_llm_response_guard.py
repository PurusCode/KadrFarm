"""Тесты проверки ответов. Fixture повторяет реальный сбой s_013."""
import json
from pathlib import Path

import pytest

from kadr_farm.llm_response_guard import (
    ModelOutputValidationError, WhitespaceRunMonitor, analyze_raw,
    guard_raw_response, nonempty_lines, whitespace_ratio,
)

PREFIX = '{\n  "scenes": [\n    {\n      "scene_id": "s_013",\n      "shots": [\n        {\n          "spoken_text": "Вторая — давление формата.",\n          "shot_id": "b01_s01"\n        '
FIXTURE_LIKE = PREFIX + "\n        " * 2600  # как в реальном сбое: текст + гора пробелов


def test_fixture_like_is_degenerate():
    report = analyze_raw(FIXTURE_LIKE, "length")
    assert report["whitespace_ratio"] > 0.9
    assert report["degenerate"] is True
    assert report["json_valid"] is False


def test_guard_rejects_fixture_like():
    with pytest.raises(ModelOutputValidationError):
        guard_raw_response(FIXTURE_LIKE, {"finish_reason": "length"})


def test_guard_accepts_clean_json():
    good = json.dumps({"scenes": [{"scene_id": "s_013", "shots": []}]}, ensure_ascii=False)
    guard_raw_response(good, {"finish_reason": "stop"})  # не должно бросить


def test_guard_rejects_truncated_even_without_whitespace():
    with pytest.raises(ModelOutputValidationError):
        guard_raw_response('{"scenes": [', {"finish_reason": "length"})


def test_guard_rejects_empty():
    with pytest.raises(ModelOutputValidationError):
        guard_raw_response("", {"finish_reason": "stop"})


def test_monitor_aborts_on_whitespace_stream():
    monitor = WhitespaceRunMonitor(max_run=2000)
    assert monitor.feed(PREFIX) is False
    aborted = False
    for _ in range(200):                      # 200 кусочков по 21 пробелу
        if monitor.feed("\n        " * 2 + "   "):
            aborted = True
            break
    assert aborted is True
    assert monitor.aborted is True


def test_monitor_does_not_abort_on_normal_json():
    good = json.dumps({"scenes": [{"scene_id": "s", "shots": [{"shot_id": "b"}]}]}, indent=2)
    monitor = WhitespaceRunMonitor(max_run=2000)
    for i in range(0, len(good), 16):
        assert monitor.feed(good[i:i + 16]) is False
    assert monitor.aborted is False


def test_real_fixture_if_present():
    path = Path("tests/fixtures/mws_s013_reasoning_none_stream.json")
    if not path.is_file():
        pytest.skip("реальный fixture не скопирован в tests/fixtures")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    report = analyze_raw(data["raw_response"], data.get("finish_reason"))
    assert report["whitespace_ratio"] > 0.9
    assert report["degenerate"] is True