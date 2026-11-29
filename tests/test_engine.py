"""Engine behaviour against a fake pi that speaks the real framing."""

from __future__ import annotations

import os
import time

import pytest


def make_lane(engine, fake_pi, cwd, session_id=None):
    spec = engine.LaneSpec(
        cwd=str(cwd), pi_path=fake_pi, session_id=session_id, tools="read,bash"
    )
    lane = engine.Lane(engine.new_lane_id(), spec, log_path=None)
    lane.start()
    return lane


def wait_for_event(lane, kind, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if any(event["type"] == kind for event in list(lane.events)):
            return True
        time.sleep(0.01)
    return False


def test_prompt_settles_with_text_and_tokens(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    lane = make_lane(engine, fake_pi, tmp_path)
    try:
        generation = lane.begin_run()
        lane.prompt("go")
        result = lane.wait_run(generation, 10)
        assert result["settled"] is True
        assert result["text"] == "FAKE_OK"
        assert result["tokens"]["total"] == 15
        assert lane.snapshot()["state"] == "idle"
    finally:
        lane.stop()


def test_a_steer_during_a_tool_call_changes_the_answer(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "steer")
    monkeypatch.setenv("FAKE_PI_STEER_WINDOW", "2.0")
    lane = make_lane(engine, fake_pi, tmp_path)
    try:
        generation = lane.begin_run()
        lane.prompt("go")
        assert wait_for_event(lane, "tool_execution_start"), "the fake never started a tool"
        lane.steer("change of plan")
        result = lane.wait_run(generation, 10)
        assert result["settled"] is True
        assert result["text"] == "STEERED_OK"
        assert result["tool_calls"] == 1
    finally:
        lane.stop()


def test_a_dialog_is_cancelled_and_logged(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "dialog")
    lane = make_lane(engine, fake_pi, tmp_path)
    try:
        generation = lane.begin_run()
        lane.prompt("go")
        result = lane.wait_run(generation, 15)
        assert result["settled"] is True
        kinds = [event["type"] for event in list(lane.events)]
        assert "lane_dialog_cancelled" in kinds
        assert len(lane.dialogs) == 1
    finally:
        lane.stop()


def test_a_child_that_dies_is_reported_not_hung(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "crash")
    lane = make_lane(engine, fake_pi, tmp_path)
    try:
        generation = lane.begin_run()
        lane.prompt("go")
        result = lane.wait_run(generation, 10)
        assert result["settled"] is False
        assert result["dead"] is True
        assert lane.snapshot()["state"] == "dead"
    finally:
        lane.stop()


def test_a_rejected_prompt_names_the_fault(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "reject")
    lane = make_lane(engine, fake_pi, tmp_path)
    try:
        with pytest.raises(Exception) as caught:
            lane.prompt("go")
        assert getattr(caught.value, "code", "") == "command_rejected"
    finally:
        lane.stop()


def test_a_malformed_line_is_skipped_and_the_run_still_settles(
    engine, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "badjson")
    lane = make_lane(engine, fake_pi, tmp_path)
    try:
        generation = lane.begin_run()
        lane.prompt("go")
        result = lane.wait_run(generation, 10)
        assert result["settled"] is True
        assert result["text"] == "FAKE_OK"
    finally:
        lane.stop()


def test_unknown_command_does_not_hang(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    lane = make_lane(engine, fake_pi, tmp_path)
    try:
        with pytest.raises(Exception) as caught:
            lane.command({"type": "silent_probe"}, timeout=1)
        assert getattr(caught.value, "code", "") == "command_timeout"
    finally:
        lane.stop()


def test_a_log_line_redacts_common_tokens(engine):
    line = (
        b'{"text":"key sk-abcdef0123456789xyz and ghp_'
        + b"A" * 30
        + b' and bearer abcdefghijklmnopqrstuvwx"}'
    )
    out = engine.redact(line)
    assert b"sk-abcdef" not in out
    assert b"ghp_AAAA" not in out
    assert b"abcdefghijklmnopqrstuvwx" not in out
    assert out.count(b"[redacted]") == 3
    assert b'"text"' in out


def test_redaction_leaves_plain_text_alone(engine):
    plain = b'{"text":"the build passed","count":3}'
    assert engine.redact(plain) == plain


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes only")
def test_the_lane_log_is_private(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    log = tmp_path / "logs" / "lane.jsonl"
    spec = engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi)
    lane = engine.Lane(engine.new_lane_id(), spec, log_path=str(log))
    lane.start()
    lane.stop()
    assert log.exists()
    assert log.stat().st_mode & 0o777 == 0o600


def test_stop_is_orderly(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    lane = make_lane(engine, fake_pi, tmp_path)
    result = lane.stop()
    assert result["stopped"] is True
    assert result.get("forced") is False
    assert result["exit_code"] == 0
