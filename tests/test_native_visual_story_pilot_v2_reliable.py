from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from kadr_farm.native_visual_story_pilot_v2_reliable import (
    extract_semantic_contact_frames_batched,
)


def _requests(count: int) -> list[dict]:
    return [
        {
            "frame_index": index * 2,
            "shot_ids": [f"shot_{index // 8:02d}"],
            "states": ["event_middle" if index % 2 else "shot_start"],
        }
        for index in range(count)
    ]


def _write_jpegs(command: list[str], output_count: int) -> None:
    pattern = command[-1]
    for frame_number in range(1, output_count + 1):
        path = Path(pattern.replace("%04d", f"{frame_number:04d}"))
        image = Image.new("RGB", (480, 270), (frame_number % 255, 40, 90))
        image.save(path, format="JPEG", quality=80)


def test_exact_frames_are_preserved_in_bounded_batches(tmp_path, monkeypatch):
    source = tmp_path / "video.mp4"
    source.write_bytes(b"video-placeholder")
    requests = _requests(39)
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        expression = command[command.index("-vf") + 1]
        selected = [int(value) for value in re.findall(r"eq\(n\\,(\d+)\)", expression)]
        expected = [item["frame_index"] for item in requests[(len(calls) - 1) * 16:len(calls) * 16]]
        assert selected == expected
        assert len(selected) <= 16
        assert "-fps_mode" in command and command[command.index("-fps_mode") + 1] == "passthrough"
        output_count = int(command[command.index("-frames:v") + 1])
        assert output_count == len(selected)
        _write_jpegs(command, output_count)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("kadr_farm.native_visual_story_pilot_v2_reliable.subprocess.run", fake_run)
    result = extract_semantic_contact_frames_batched(
        source, tmp_path / "frames", "ffmpeg", requests
    )

    assert len(calls) == 3  # 16 + 16 + 7, no contact frames are dropped.
    assert len(result) == len(requests)
    observed = [int(re.search(r"_f(\d{7})_", path.name).group(1)) for path in result]
    assert observed == [item["frame_index"] for item in requests]
    assert all(path.is_file() for path in result)
    assert not list((tmp_path / "frames").glob("_semantic_batches_*"))


def test_batch_failure_removes_partial_publication_and_keeps_old_files(tmp_path, monkeypatch):
    source = tmp_path / "video.mp4"
    source.write_bytes(b"video-placeholder")
    output = tmp_path / "frames"
    output.mkdir()
    old = output / "semantic_previous.jpg"
    old.write_bytes(b"previous-qc")
    requests = _requests(17)
    calls = 0

    def fake_run(command, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            _write_jpegs(command, 16)
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(command, 1, "", "synthetic FFmpeg failure")

    monkeypatch.setattr("kadr_farm.native_visual_story_pilot_v2_reliable.subprocess.run", fake_run)
    with pytest.raises(RuntimeError, match=r"(?s)batch 2/2.*synthetic FFmpeg failure"):
        extract_semantic_contact_frames_batched(source, output, "ffmpeg", requests)

    assert old.read_bytes() == b"previous-qc"
    assert list(output.glob("semantic_*.jpg")) == [old]
    assert not list(output.glob("_semantic_batches_*"))


@pytest.mark.parametrize(
    "requests, message",
    [
        ([], "No semantic contact-frame requests"),
        (_requests(2)[:1] + [{**_requests(2)[1], "frame_index": -1}], "negative/invalid"),
        (_requests(2)[:1] + [{**_requests(2)[1], "frame_index": 0}], "unique"),
        (_requests(3)[:1] + [{**_requests(3)[1], "frame_index": 10}, _requests(3)[2]], "sorted"),
    ],
)
def test_invalid_requests_are_rejected_before_ffmpeg(tmp_path, monkeypatch, requests, message):
    source = tmp_path / "video.mp4"
    source.write_bytes(b"video-placeholder")
    calls = 0

    def fake_run(command, **kwargs):
        nonlocal calls
        calls += 1
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("kadr_farm.native_visual_story_pilot_v2_reliable.subprocess.run", fake_run)
    with pytest.raises(ValueError, match=message):
        extract_semantic_contact_frames_batched(source, tmp_path / "frames", "ffmpeg", requests)
    assert calls == 0


def test_missing_source_video_is_rejected(tmp_path):
    with pytest.raises(FileNotFoundError, match="Video for semantic contact extraction"):
        extract_semantic_contact_frames_batched(
            tmp_path / "missing.mp4", tmp_path / "frames", "ffmpeg", _requests(1)
        )


def test_real_ffmpeg_can_extract_112_exact_frames_when_available(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is not installed in this test environment")

    source = tmp_path / "source.mp4"
    create = subprocess.run(
        [
            ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25:duration=12",
            "-an", "-c:v", "mpeg4", "-q:v", "5", "-pix_fmt", "yuv420p", str(source),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert create.returncode == 0, create.stderr

    requests = _requests(112)
    result = extract_semantic_contact_frames_batched(
        source, tmp_path / "frames_real", ffmpeg, requests, batch_size=16
    )

    assert len(result) == 112
    assert [int(re.search(r"_f(\d{7})_", path.name).group(1)) for path in result] == [
        item["frame_index"] for item in requests
    ]
    with Image.open(result[0]) as image:
        assert image.format == "JPEG"
        assert image.size == (480, 270)


def test_repair_completed_run_reuses_mp4_and_writes_missing_qc_artifacts(tmp_path, monkeypatch):
    import json
    import sys
    import types

    from kadr_farm import native_visual_story_pilot_v2_reliable as runner

    run_dir = tmp_path / "run_existing"
    audio_dir = run_dir / "audio"
    preflight_dir = run_dir / "work" / "preflight"
    segment_dir = run_dir / "work" / "segments"
    audio_dir.mkdir(parents=True)
    preflight_dir.mkdir(parents=True)
    segment_dir.mkdir(parents=True)

    video = run_dir / "video.mp4"
    video.write_bytes(b"complete-mp4-must-not-change")
    original_video = video.read_bytes()
    plan_path = run_dir / "visual_story_plan.json"
    plan_path.write_text("{}", encoding="utf-8")
    design_path = run_dir / "visual_history_design_audit.json"
    design_path.write_text('{"status":"compiled"}', encoding="utf-8")
    (audio_dir / "01_silent.wav").write_bytes(b"synthetic-wav")
    (preflight_dir / "preflight_report.json").write_text(json.dumps({
        "status": "passed",
        "shots": [{"shot_id": "s01", "status": "passed", "auto_fit": {"fitted_count": 0}}],
    }), encoding="utf-8")
    (segment_dir / "0001_s01.mp4").write_bytes(b"segment")
    (segment_dir / "0001_s01.mp4.geometry.json").write_text(json.dumps({
        "status": "passed", "errors": [], "warnings": [],
    }), encoding="utf-8")

    class FakePlan:
        title = "Recovery test"
        width = 1920
        height = 1080
        fps = 25
        speech_units = [types.SimpleNamespace(unit_id="u01")]
        shots = [types.SimpleNamespace(shot_id="s01", events=[object()], objects=[object()])]

        @classmethod
        def model_validate(cls, payload):
            return cls()

    class FakeVisualStoryPlan:
        @classmethod
        def model_validate(cls, payload):
            return FakePlan()

    settings = types.SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe")
    fake_config = types.ModuleType("kadr_farm.config")
    fake_config.load_settings = lambda: settings

    fake_audit = types.ModuleType("kadr_farm.visual_audit_v2")

    def fake_write_audit(plan, jobs, durations, hashes, output_path, *, video_probe=None):
        Path(output_path).write_text(json.dumps({"title": plan.title}), encoding="utf-8")
        return Path(output_path)

    def fake_contact_sheet(paths, output_path, **kwargs):
        Path(output_path).write_bytes(b"contact-sheet")
        return Path(output_path)

    fake_audit.write_audit = fake_write_audit
    fake_audit.create_contact_sheet = fake_contact_sheet

    fake_execution = types.ModuleType("kadr_farm.visual_execution_v2")
    fake_wav = audio_dir / "01_silent.wav"
    fake_execution.measure_speech_units = lambda plan, base: (
        {"u01": 2.0}, {"u01": fake_wav}, {"u01": "a" * 64}
    )
    fake_execution.probe_video = lambda path, ffprobe: {
        "format": {"duration": "2.0", "size": "100"},
        "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080},
            {"codec_type": "audio", "codec_name": "aac"},
        ],
    }

    fake_qc = types.ModuleType("kadr_farm.visual_professional_qc_v2")
    fake_qc.build_event_timeline = lambda plan, jobs: [{"action": "move", "event_id": "e1"}]
    fake_qc.build_object_inventory = lambda plan: {"object_count": 1, "objects": []}
    fake_qc.build_semantic_frame_requests = lambda jobs, fps, events: [{
        "frame_index": 0, "shot_ids": ["s01"], "states": ["shot_start"],
    }]

    fake_compiler = types.ModuleType("kadr_farm.visual_scene_compiler_v2")
    fake_compiler.compile_plan = lambda plan, durations: [
        types.SimpleNamespace(shot_id="s01", frame_end=50)
    ]

    fake_story = types.ModuleType("kadr_farm.visual_story_v2")
    fake_story.VisualStoryPlan = FakeVisualStoryPlan

    for name, module in {
        "kadr_farm.config": fake_config,
        "kadr_farm.visual_audit_v2": fake_audit,
        "kadr_farm.visual_execution_v2": fake_execution,
        "kadr_farm.visual_professional_qc_v2": fake_qc,
        "kadr_farm.visual_scene_compiler_v2": fake_compiler,
        "kadr_farm.visual_story_v2": fake_story,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    def fake_frame_extract(source, output_dir, ffmpeg, requests):
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        frame = output_dir / "semantic_0001_f0000000_s01_shot_start.jpg"
        Image.new("RGB", (480, 270), (10, 20, 30)).save(frame, format="JPEG")
        return [frame]

    monkeypatch.setattr(runner, "extract_semantic_contact_frames_batched", fake_frame_extract)
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a[0], 0, '{"streams":[{"nb_read_frames":"50"}]}', ""
    ))

    result = runner.repair_completed_pilot_run(run_dir)

    assert result["status"] == "complete"
    assert result["recovered_without_rerender"] is True
    assert result["contact_frame_count"] == 1
    assert video.read_bytes() == original_video
    assert (run_dir / "video.contact.jpg").is_file()
    assert (run_dir / "video.audit.json").is_file()
    assert (run_dir / "run_manifest.json").is_file()
    assert (run_dir / "contact_frame_recovery.json").is_file()
    saved = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert saved["video_sha256"] == result["video_sha256"]
    assert saved["video_sha256_before_recovery"] == saved["video_sha256_after_recovery"]
    recovery = json.loads((run_dir / "contact_frame_recovery.json").read_text(encoding="utf-8"))
    assert recovery["video_sha256_unchanged"] is True
    assert recovery["video_rewritten"] is False


def test_safe_runner_patches_only_the_in_process_pipeline_function(monkeypatch):
    import importlib
    import sys
    import types

    from kadr_farm import native_visual_story_pilot_v2_reliable as runner

    # Simulate cached package attributes that point to an older module object.
    # The current in-process sys.modules entries must remain authoritative.
    package = importlib.import_module("kadr_farm")
    stale_qc = types.ModuleType("stale_visual_professional_qc_v2")
    stale_pipeline = types.ModuleType("stale_visual_professional_pipeline_v2")
    monkeypatch.setattr(package, "visual_professional_qc_v2", stale_qc, raising=False)
    monkeypatch.setattr(package, "visual_professional_pipeline_v2", stale_pipeline, raising=False)

    qc = types.ModuleType("kadr_farm.visual_professional_qc_v2")
    pipeline = types.ModuleType("kadr_farm.visual_professional_pipeline_v2")
    qc.extract_semantic_contact_frames = lambda *a, **k: []
    qc.build_semantic_frame_requests = lambda *a, **k: []
    pipeline.extract_semantic_contact_frames = lambda *a, **k: []
    pipeline.render_professional_plan = lambda *a, **k: {}
    pilot = types.ModuleType("kadr_farm.native_visual_story_pilot_v2")

    def fake_run(output_dir, *, silent_preview=False, crf=19):
        assert qc.extract_semantic_contact_frames is runner.extract_semantic_contact_frames_batched
        assert pipeline.extract_semantic_contact_frames is runner.extract_semantic_contact_frames_batched
        return {"status": "complete", "output_dir": str(output_dir), "silent": silent_preview}

    pilot.run_native_visual_story_pilot_v2 = fake_run
    monkeypatch.setitem(sys.modules, "kadr_farm.visual_professional_qc_v2", qc)
    monkeypatch.setitem(sys.modules, "kadr_farm.visual_professional_pipeline_v2", pipeline)
    monkeypatch.setitem(sys.modules, "kadr_farm.native_visual_story_pilot_v2", pilot)

    result = runner.run_safe_pilot("output/safe", silent_preview=True, crf=19)
    assert result == {"status": "complete", "output_dir": "output/safe", "silent": True}
