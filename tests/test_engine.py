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


def test_wait_idle_returns_at_once_on_a_fresh_lane(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    lane = make_lane(engine, fake_pi, tmp_path)
    try:
        started = time.monotonic()
        result = lane.wait_idle(10)
        assert result["settled"] is True
        assert time.monotonic() - started < 1.0
    finally:
        lane.stop()


def test_command_on_a_dead_lane_raises_at_once(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    lane = make_lane(engine, fake_pi, tmp_path)
    lane.kill()
    deadline = time.time() + 5
    while not lane.dead and time.time() < deadline:
        time.sleep(0.01)
    started = time.monotonic()
    with pytest.raises(Exception) as caught:
        lane.command({"type": "get_state"}, timeout=20)
    assert getattr(caught.value, "code", "") == "lane_dead"
    assert time.monotonic() - started < 2.0


def test_a_new_run_clears_the_previous_text(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    lane = make_lane(engine, fake_pi, tmp_path)
    try:
        generation = lane.begin_run()
        lane.prompt("go")
        first = lane.wait_run(generation, 10)
        assert first["text"] == "FAKE_OK"
        # A second run that dies before message_end must not report run one.
        lane._record_event({"type": "agent_start"})
        lane._record_event({"type": "agent_settled", "aborted": False})
        assert lane._settle_result(True, None)["text"] == ""
    finally:
        lane.stop()


def test_a_private_key_flood_is_redacted_in_linear_time(engine):
    """An unterminated block used to make the scan quadratic.

    A hostile repository can print megabytes of BEGIN markers. The old lazy
    pattern restarted at every marker, so one record could hold the reader
    thread for hours and stop the lane draining.
    """
    import time

    flood = b"-----BEGIN PRIVATE KEY-----" * 5000  # about 135 KiB
    began = time.monotonic()
    out = engine.redact(flood)
    elapsed = time.monotonic() - began
    assert out == b"[redacted]", "an unterminated block must not survive"
    assert elapsed < 2.0, f"redaction took {elapsed:.2f}s for {len(flood)} bytes"


def test_the_run_delta_starts_when_the_run_starts(engine, fake_pi, tmp_path, monkeypatch):
    """A steer or follow-up must not rebase the counters mid-run."""
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    lane = make_lane(engine, fake_pi, tmp_path)
    try:
        lane.tokens["total"] = 100
        lane.tool_calls = 3
        lane.begin_run()
        lane._record_event({"type": "agent_start"})
        lane.tokens["total"] = 140
        lane.tool_calls = 5
        lane._record_event({"type": "agent_settled", "aborted": False})
        out = lane._settle_result(True, None)
        assert out["tokens_run"]["total"] == 40
        assert out["tool_calls_run"] == 2
    finally:
        lane.stop()


def test_a_queued_follow_up_is_not_reported_idle(engine, fake_pi, tmp_path, monkeypatch):
    """A follow-up queued before agent_start must hold the lane busy."""
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    lane = make_lane(engine, fake_pi, tmp_path)
    try:
        lane.command = lambda command, timeout=None: {"type": "response", "success": True}
        lane.follow_up("later")
        assert lane._pending_runs == 1, "a queued follow-up must not read as idle"
        lane._record_event({"type": "agent_start"})
        assert lane._pending_runs == 0
    finally:
        lane.stop()


def test_redaction_catches_a_secret_inside_nested_json(engine):
    record = {"type": "message_end", "message": {"content": '{"api_key": "abcd1234efgh5678"}'}}
    out = engine._redact_obj(record)
    assert "abcd1234efgh5678" not in out["message"]["content"]
    assert "[redacted]" in out["message"]["content"]


def test_a_logged_event_never_holds_the_raw_token(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    secret = "sk-abcdef0123456789abcdef"
    lane = make_lane(engine, fake_pi, tmp_path)
    log_path = tmp_path / "lane.jsonl"
    lane.log_path = str(log_path)
    lane._log = open(log_path, "ab", buffering=0)
    try:
        lane._record_event({"type": "tool_execution_end", "output": f'{{"token": "{secret}"}}'})
    finally:
        lane.close_log()
        lane.stop()
    assert secret.encode() not in log_path.read_bytes()
    assert b"[redacted]" in log_path.read_bytes()


def test_stop_closes_the_log(engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    lane = make_lane(engine, fake_pi, tmp_path)
    lane.stop()
    assert lane._log is None


def test_pi_path_of_a_bare_name_resolves(capabilities, fake_pi, monkeypatch):
    monkeypatch.setenv("PATH", os.path.dirname(fake_pi) + os.pathsep + "/usr/bin:/bin")
    resolved = capabilities.find_pi("pi")
    assert resolved != "pi"
    assert os.path.isfile(resolved)
