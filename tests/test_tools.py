"""The two tool handlers, through the real store and a fake pi."""

from __future__ import annotations

import json
import os
import time

import pytest


class FakeCtx:
    def __init__(self, data_dir, cwd=None):
        self.data_dir = str(data_dir)
        self._cwd = str(cwd) if cwd else None
        self.tools = {}
        self.commands = {}
        self.unload = []
        self.skill = None

    def register_tool(self, **kwargs):
        self.tools[kwargs["name"]] = kwargs

    def register_command(self, name, handler, description="", args_hint="", argument_mode=None):
        self.commands[name] = {
            "handler": handler,
            "description": description,
            "args_hint": args_hint,
            "argument_mode": argument_mode,
        }

    def plugin_data_dir(self, *args):
        return self.data_dir

    def session_cwd(self):
        return self._cwd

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


def test_data_dir_sits_outside_the_install_tree(tools_module, monkeypatch, tmp_path):
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.setenv("HERMES_REAL_HOME", str(tmp_path))
    path = tools_module._data_dir(object())
    assert path == str(tmp_path / ".hermes" / "plugin-data" / "hermes-pi-lane")


def test_data_dir_follows_the_profile(tools_module, monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profile-home"))
    path = tools_module._data_dir(object())
    assert path == str(tmp_path / "profile-home" / "plugin-data" / "hermes-pi-lane")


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


def test_a_session_id_with_a_slash_is_refused(tools_module, tmp_path):
    with pytest.raises(Exception) as caught:
        tools_module._spec_from_args(
            {"cwd": str(tmp_path), "session_id": "x/../../etc"}, purpose="delegate"
        )
    assert getattr(caught.value, "code", "") == "bad_argument"


def test_pi_path_must_point_at_a_pi_binary(tools_module, tmp_path):
    with pytest.raises(Exception) as caught:
        tools_module._spec_from_args(
            {"cwd": str(tmp_path), "pi_path": "/bin/sh"}, purpose="delegate"
        )
    assert getattr(caught.value, "code", "") == "bad_argument"


def test_a_provider_error_is_not_reported_as_ok(
    ctx, tools_module, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "provider_error")
    out = json.loads(
        tools_module.pi_delegate({"prompt": "go", "cwd": str(tmp_path), "pi_path": fake_pi})
    )
    assert out["status"] == "error", "a 401 must not read as success"
    assert out["code"] == "provider_error"
    assert "401" in out["error"]


def test_a_handled_prompt_does_not_burn_the_budget(
    ctx, tools_module, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "handled")
    started = time.monotonic()
    out = json.loads(
        tools_module.pi_delegate(
            {"prompt": "go", "cwd": str(tmp_path), "pi_path": fake_pi, "timeout_s": 30}
        )
    )
    assert out["status"] == "ok"
    assert out["disposition"] == "handled"
    assert time.monotonic() - started < 10, "a handled prompt must not wait out the budget"


def test_an_omitted_cwd_uses_the_session_directory(tools_module, fake_pi, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    context = FakeCtx(tmp_path / "data", cwd=project)
    tools_module.register_tools(context)
    try:
        started = json.loads(
            context.tools["pi_lane"]["handler"]({"action": "start", "pi_path": fake_pi})
        )
        assert started["lane"]["cwd"] == str(project), "os.getcwd() must not win over the session"
    finally:
        for callback in context.unload:
            callback()


def test_one_registration_does_not_take_over_another(tools_module, fake_pi, tmp_path):
    first = FakeCtx(tmp_path / "one")
    second = FakeCtx(tmp_path / "two")
    tools_module.register_tools(first)
    try:
        started = json.loads(
            first.tools["pi_lane"]["handler"](
                {"action": "start", "pi_path": fake_pi, "cwd": str(tmp_path)}
            )
        )
        lane_id = started["lane_id"]
        tools_module.register_tools(second)
        status = json.loads(
            first.tools["pi_lane"]["handler"]({"action": "status", "lane_id": lane_id})
        )
        assert status["status"] == "ok", "the first profile lost its own lane"
        assert status["lane"]["state"] != "dead"
    finally:
        for context in (first, second):
            for callback in context.unload:
                callback()


def test_steer_on_an_idle_lane_is_refused(ctx, tools_module, fake_pi, tmp_path):
    started = json.loads(
        tools_module.pi_lane(
            {"action": "start", "pi_path": fake_pi, "cwd": str(tmp_path)}
        )
    )
    out = json.loads(
        tools_module.pi_lane(
            {
                "action": "send",
                "lane_id": started["lane_id"],
                "mode": "steer",
                "message": "go left",
            }
        )
    )
    assert out["status"] == "error"
    assert out["code"] == "bad_argument", "a silent no-op must be refused"


def test_a_non_numeric_timeout_is_refused(ctx, tools_module, fake_pi, tmp_path):
    out = json.loads(
        tools_module.pi_delegate(
            {
                "prompt": "x",
                "cwd": str(tmp_path),
                "pi_path": fake_pi,
                "timeout_s": "soon",
            }
        )
    )
    assert out["status"] == "error"
    assert out["code"] == "bad_argument"


def test_the_slash_command_is_registered(ctx):
    assert "pi" in ctx.commands, "the explicit way in must exist"
    assert ctx.commands["pi"]["args_hint"] == "<task>"


def test_the_slash_command_without_a_task_runs_nothing(ctx):
    reply = ctx.commands["pi"]["handler"]("")
    assert "/pi <task>" in reply
    assert "Ask in your own words" in reply


def test_the_slash_command_runs_one_task(ctx, fake_pi, monkeypatch):
    monkeypatch.setenv("PATH", os.path.dirname(fake_pi) + os.pathsep + os.environ.get("PATH", ""))
    reply = ctx.commands["pi"]["handler"]("say hello")
    assert "pi: ok" in reply
    assert "FAKE_OK" in reply
    assert "session:" in reply


def test_the_version_is_the_same_in_every_file(pkg, root):
    manifest = (root / "plugin.yaml").read_text(encoding="utf-8")
    match = __import__("re").search(r"^version:\s*(\S+)", manifest, __import__("re").M)
    assert match, "plugin.yaml has no version"
    version = match.group(1)
    assert pkg.hermes_pi_lane.__version__ == version
    skill = (root / "skills" / "pi-lane" / "SKILL.md").read_text(encoding="utf-8")
    assert f"version: {version}" in skill
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## {version}" in changelog
