"""The two tool handlers, through the real store and a fake pi."""

from __future__ import annotations

import json
import time

import pytest


class FakeCtx:
    def __init__(self, data_dir):
        self.data_dir = str(data_dir)
        self.tools = {}
        self.unload = []
        self.skill = None

    def register_tool(self, **kwargs):
        self.tools[kwargs["name"]] = kwargs

    def plugin_data_dir(self, *args):
        return self.data_dir

    def on_unload(self, callback):
        self.unload.append(callback)

    def register_skill(self, **kwargs):
        self.skill = kwargs


@pytest.fixture
def ctx(tools_module, tmp_path):
    context = FakeCtx(tmp_path / "data")
    tools_module.register_tools(context)
    yield context
    for callback in context.unload:
        callback()


def test_data_dir_follows_the_profile(tools_module, monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profile-home"))
    assert tools_module._data_dir(object()).endswith("plugins/hermes-pi-lane/data")
    assert str(tmp_path / "profile-home") in tools_module._data_dir(object())


def test_both_schemas_declare_pi_path(ctx):
    for name, tool in ctx.tools.items():
        parameters = tool["schema"]["parameters"]
        assert "pi_path" in parameters["properties"], name
        assert parameters.get("additionalProperties") is False


def test_a_fault_after_the_id_is_chosen_returns_it(ctx, tools_module, fake_pi):
    out = json.loads(
        tools_module.pi_delegate(
            {"prompt": "go", "cwd": "/nonexistent-directory", "pi_path": fake_pi}
        )
    )
    assert out["code"] == "bad_argument"
    assert out["session_id"]


def test_both_tools_and_the_skill_are_registered(ctx):
    assert set(ctx.tools) == {"pi_delegate", "pi_lane"}
    assert "RPC" in ctx.tools["pi_lane"]["schema"]["description"]
    assert ctx.skill is None or ctx.skill["name"] == "pi-lane"


def test_delegate_returns_text_and_a_session_id(ctx, tools_module, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    out = json.loads(tools_module.pi_delegate({"prompt": "go", "cwd": str(tmp_path), "pi_path": fake_pi}))
    assert out["status"] == "ok"
    assert out["text"] == "FAKE_OK"
    assert out["session_id"]
    assert out["tokens"]["total"] == 15
    assert out["exit_reason"] == "settled"


def test_delegate_keeps_the_session_id_it_is_given(ctx, tools_module, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    out = json.loads(
        tools_module.pi_delegate(
            {"prompt": "go", "cwd": str(tmp_path), "pi_path": fake_pi, "session_id": "work-a"}
        )
    )
    assert out["session_id"] == "work-a"


def test_delegate_timeout_still_returns_a_resume_handle(
    ctx, tools_module, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "slow")
    monkeypatch.setenv("FAKE_PI_DELAY", "3")
    out = json.loads(
        tools_module.pi_delegate(
            {"prompt": "go", "cwd": str(tmp_path), "pi_path": fake_pi, "timeout_s": 1}
        )
    )
    assert out["status"] == "timeout"
    assert out["session_id"]
    assert out["session_id"] in out["fix"]


def test_delegate_names_a_missing_directory(ctx, tools_module, fake_pi):
    out = json.loads(
        tools_module.pi_delegate(
            {"prompt": "go", "cwd": "/nonexistent-directory", "pi_path": fake_pi}
        )
    )
    assert out["status"] == "error"
    assert out["code"] == "bad_argument"
    assert out["fix"]


def test_delegate_names_a_missing_binary(ctx, tools_module, tmp_path):
    out = json.loads(
        tools_module.pi_delegate(
            {"prompt": "go", "cwd": str(tmp_path), "pi_path": "/nonexistent/pi"}
        )
    )
    assert out["code"] == "pi_not_found"
    assert "npm install" in out["fix"]


def test_lane_lifecycle_end_to_end(ctx, tools_module, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    start = json.loads(
        tools_module.pi_lane({"action": "start", "cwd": str(tmp_path), "pi_path": fake_pi})
    )
    assert start["status"] == "ok"
    lane_id = start["lane_id"]

    send = json.loads(
        tools_module.pi_lane(
            {"action": "send", "lane_id": lane_id, "message": "go", "wait_s": 10}
        )
    )
    assert send["status"] == "ok"
    assert send["result"]["text"] == "FAKE_OK"

    status = json.loads(tools_module.pi_lane({"action": "status", "lane_id": lane_id}))
    assert status["lane"]["state"] == "idle"

    logs = json.loads(
        tools_module.pi_lane({"action": "logs", "lane_id": lane_id, "limit": 5})
    )
    assert logs["events"]

    stop = json.loads(tools_module.pi_lane({"action": "stop", "lane_id": lane_id}))
    assert stop["stopped"] is True

    gone = json.loads(tools_module.pi_lane({"action": "status", "lane_id": lane_id}))
    assert gone["code"] == "lane_not_found"


def test_a_second_prompt_during_a_run_is_refused(
    ctx, tools_module, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "slow")
    monkeypatch.setenv("FAKE_PI_DELAY", "2")
    start = json.loads(
        tools_module.pi_lane({"action": "start", "cwd": str(tmp_path), "pi_path": fake_pi})
    )
    lane_id = start["lane_id"]
    try:
        first = json.loads(
            tools_module.pi_lane({"action": "send", "lane_id": lane_id, "message": "go"})
        )
        assert first["accepted"] is True
        deadline = time.time() + 2
        while time.time() < deadline:
            status = json.loads(tools_module.pi_lane({"action": "status", "lane_id": lane_id}))
            if status["lane"]["state"] == "running":
                break
            time.sleep(0.02)
        second = json.loads(
            tools_module.pi_lane({"action": "send", "lane_id": lane_id, "message": "again"})
        )
        assert second["code"] == "bad_argument"
        assert "steer" in second["fix"]
    finally:
        tools_module.pi_lane({"action": "stop", "lane_id": lane_id})


def test_string_false_does_not_enable_trust(tools_module, tmp_path):
    spec = tools_module._spec_from_args(
        {"cwd": str(tmp_path), "trust": "false"}, purpose="delegate"
    )
    assert spec.trust is False
    argv = spec.argv("/usr/bin/pi")
    assert "--no-approve" in argv
    assert "--approve" not in argv


def test_string_true_enables_trust(tools_module, tmp_path):
    spec = tools_module._spec_from_args(
        {"cwd": str(tmp_path), "trust": "true"}, purpose="delegate"
    )
    assert spec.trust is True
    assert "--approve" in spec.argv("/usr/bin/pi")


def test_a_bad_boolean_is_refused(tools_module, tmp_path):
    with pytest.raises(Exception) as caught:
        tools_module._spec_from_args(
            {"cwd": str(tmp_path), "trust": "maybe"}, purpose="delegate"
        )
    assert getattr(caught.value, "code", "") == "bad_argument"


def test_an_unknown_thinking_level_is_refused(tools_module, tmp_path):
    with pytest.raises(Exception) as caught:
        tools_module._spec_from_args(
            {"cwd": str(tmp_path), "thinking": "turbo"}, purpose="delegate"
        )
    assert getattr(caught.value, "code", "") == "bad_argument"
