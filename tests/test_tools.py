"""The two tool handlers, through the real store and a fake pi."""

from __future__ import annotations

import json
import time

import pytest


class FakeCtx:
    def __init__(self, data_dir, cwd=None, config=None, profile="builder-local"):
        self.data_dir = str(data_dir)
        self._cwd = str(cwd) if cwd else None
        self.config = dict(config or {})
        self.profile = profile
        self.tools = {}
        self.unload = []
        self.skill = None

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    @property
    def profile_name(self):
        return self.profile

    def register_tool(self, **kwargs):
        self.tools[kwargs["name"]] = kwargs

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


def test_a_host_without_a_data_dir_is_a_named_fault(tools_module):
    """No guessing at HERMES_HOME: a wrong directory is worse than a refusal."""

    class Bare:
        pass

    with pytest.raises(Exception) as caught:
        tools_module._data_dir(Bare())
    assert getattr(caught.value, "code", "") == "data_dir_unavailable"


def test_an_omitted_cwd_follows_the_calling_session(ctx, fake_pi, tmp_path):
    """The directory is resolved per call, not once when the plugin loaded."""
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    handler = ctx.tools["pi_lane"]["handler"]
    ctx._cwd = str(first)
    a = json.loads(
        handler({"action": "start", "tools": "read"}, conversation_id="chat-a")
    )
    ctx._cwd = str(second)
    b = json.loads(
        handler({"action": "start", "tools": "read"}, conversation_id="chat-b")
    )
    try:
        assert a["lane"]["cwd"] == str(first)
        assert b["lane"]["cwd"] == str(second), "the second session reused the first directory"
    finally:
        handler({"action": "stop", "lane_id": a["lane_id"]}, conversation_id="chat-a")
        handler({"action": "stop", "lane_id": b["lane_id"]}, conversation_id="chat-b")


def test_two_sessions_see_only_their_own_lanes(ctx, fake_pi, tmp_path):
    handler = ctx.tools["pi_lane"]["handler"]
    a = json.loads(
        handler(
            {"action": "start", "cwd": str(tmp_path), "tools": "read"},
            conversation_id="chat-a",
        )
    )
    b = json.loads(
        handler(
            {"action": "start", "cwd": str(tmp_path), "tools": "read"},
            conversation_id="chat-b",
        )
    )
    try:
        seen = json.loads(handler({"action": "status"}, conversation_id="chat-a"))
        assert [lane["lane_id"] for lane in seen["lanes"]] == [a["lane_id"]]
        assert seen["orphans"] == []
    finally:
        handler({"action": "stop", "lane_id": a["lane_id"]}, conversation_id="chat-a")
        handler({"action": "stop", "lane_id": b["lane_id"]}, conversation_id="chat-b")


def test_a_session_cannot_drive_another_sessions_lane(ctx, fake_pi, tmp_path):
    handler = ctx.tools["pi_lane"]["handler"]
    mine = json.loads(
        handler(
            {"action": "start", "cwd": str(tmp_path), "tools": "read"},
            conversation_id="chat-a",
        )
    )
    try:
        for call in (
            {"action": "send", "lane_id": mine["lane_id"], "message": "hi"},
            {"action": "wait", "lane_id": mine["lane_id"], "timeout_s": 1},
            {"action": "logs", "lane_id": mine["lane_id"]},
            {"action": "status", "lane_id": mine["lane_id"]},
            {"action": "stop", "lane_id": mine["lane_id"]},
        ):
            out = json.loads(handler(call, conversation_id="chat-b"))
            assert out["code"] == "lane_not_found", (call["action"], out)
    finally:
        handler({"action": "stop", "lane_id": mine["lane_id"]}, conversation_id="chat-a")


def test_pi_path_comes_from_plugin_settings(tools_module, tmp_path):
    binary = tmp_path / "pi"
    binary.write_text("#!/bin/sh\necho 1.7.0\n", encoding="utf-8")
    binary.chmod(0o755)
    ctx = FakeCtx(tmp_path / "data", config={"pi_path": str(binary)})
    assert tools_module._operator_pi_path(ctx) == str(binary)


def test_settings_win_over_the_legacy_env_var(tools_module, tmp_path, monkeypatch):
    old = tmp_path / "old"
    new = tmp_path / "new"
    for path in (old, new):
        path.write_text("#!/bin/sh\necho 1.7.0\n", encoding="utf-8")
        path.chmod(0o755)
    monkeypatch.setenv("HERMES_PI_LANE_PI", str(old))
    ctx = FakeCtx(tmp_path / "data", config={"pi_path": str(new)})
    assert tools_module._operator_pi_path(ctx) == str(new)


def test_trust_comes_from_plugin_settings(tools_module, tmp_path):
    on = FakeCtx(tmp_path / "a", config={"trust": True})
    off = FakeCtx(tmp_path / "b", config={"trust": "false"})
    assert tools_module._trust_arg({}, on) is True
    assert tools_module._trust_arg({}, off) is False, "the string 'false' must not enable trust"


def test_the_schemas_keep_operator_settings_out(ctx):
    for name, tool in ctx.tools.items():
        parameters = tool["schema"]["parameters"]
        assert parameters.get("additionalProperties") is False, name
        assert "pi_path" not in parameters["properties"], name
        assert "trust" not in parameters["properties"], name


def test_a_fault_after_the_id_is_chosen_returns_it(ctx, tools_module, fake_pi):
    out = json.loads(
        tools_module.pi_delegate(
            {"prompt": "go", "cwd": "/nonexistent-directory", "pi_path": fake_pi}
        )
    )
    assert out["code"] == "bad_argument"
    assert out["session_id"]


def test_a_version_warning_is_reported_once(tools_module):
    tools_module._WARNED.clear()
    warning = ["pi 2.0.0 is outside the tested 1.x line."]
    first = tools_module._new_warnings("2.0.0", warning)
    second = tools_module._new_warnings("2.0.0", warning)
    other = tools_module._new_warnings("3.0.0", list(warning))
    assert first == warning
    assert second == [], "the same warning must not repeat on every call"
    assert other == warning, "a different version still gets its warning"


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


def test_delegate_names_a_missing_binary(ctx, tools_module, tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_PI_LANE_PI", "/nonexistent/pi")
    out = json.loads(tools_module.pi_delegate({"prompt": "go", "cwd": str(tmp_path)}))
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


def test_trust_is_off_by_default(tools_module, tmp_path, monkeypatch):
    monkeypatch.delenv("HERMES_PI_LANE_TRUST", raising=False)
    spec = tools_module._spec_from_args({"cwd": str(tmp_path)}, purpose="delegate")
    assert spec.trust is False
    argv = spec.argv("/usr/bin/pi")
    assert "--no-approve" in argv
    assert "--approve" not in argv


def test_the_operator_can_enable_trust(tools_module, tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_PI_LANE_TRUST", "1")
    spec = tools_module._spec_from_args({"cwd": str(tmp_path)}, purpose="delegate")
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


def test_pi_path_is_refused_when_the_operator_set_no_binary(tools_module, tmp_path, monkeypatch):
    monkeypatch.delenv("HERMES_PI_LANE_PI", raising=False)
    with pytest.raises(Exception) as caught:
        tools_module._spec_from_args(
            {"cwd": str(tmp_path), "pi_path": str(tmp_path / "pi")}, purpose="delegate"
        )
    assert getattr(caught.value, "code", "") == "bad_argument"


def test_pi_path_must_match_the_operator_binary(tools_module, tmp_path, fake_pi):
    with pytest.raises(Exception) as caught:
        tools_module._spec_from_args(
            {"cwd": str(tmp_path), "pi_path": str(tmp_path / "other" / "pi")},
            purpose="delegate",
        )
    assert getattr(caught.value, "code", "") == "bad_argument"


def test_the_operator_binary_is_used_when_pi_path_is_absent(tools_module, tmp_path, fake_pi):
    spec = tools_module._spec_from_args({"cwd": str(tmp_path)}, purpose="delegate")
    assert spec.pi_path == fake_pi


def test_trust_is_refused_as_a_tool_argument(tools_module, tmp_path, fake_pi):
    with pytest.raises(Exception) as caught:
        tools_module._spec_from_args({"cwd": str(tmp_path), "trust": True}, purpose="delegate")
    assert getattr(caught.value, "code", "") == "bad_argument"


def test_an_empty_tools_value_does_not_widen_the_allowlist(tools_module, tmp_path, fake_pi):
    with pytest.raises(Exception) as caught:
        tools_module._spec_from_args({"cwd": str(tmp_path), "tools": ""}, purpose="delegate")
    assert getattr(caught.value, "code", "") == "bad_argument"


def test_the_redactor_catches_the_shapes_tool_output_produces(engine):
    samples = [
        b"AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        b"postgres://app:s3cretPass@db.internal:5432/prod",
        b"xoxb-1234567890-abcdefghij",
        b"AIzaSyD-1234567890abcdefghijklmnopqrstuvw",
        b"glpat-AbCdEfGhIjKlMnOpQrSt",
        b"npm_0123456789abcdefghijklmnopqrstuvwxyz",
        b"hf_0123456789abcdefghij",
        b"-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n-----END OPENSSH PRIVATE KEY-----",
        b'{"access_token": "abcdefghijklmno"}',
        b'{"client_secret":"abcdefghijklmnop"}',
        b"eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijklmnop",
    ]
    for sample in samples:
        out = engine.redact(sample)
        assert b"[redacted]" in out, sample
        assert sample not in out, sample


def test_the_redactor_catches_the_shapes_it_used_to_miss(engine):
    samples = [
        b'{"AWS_SECRET_ACCESS_KEY": "wJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY"}',
        b'{"x-api-key": "abcdefghijklmnop"}',
        b'API_KEY="abcdefghijklmnop"',
        b"postgres://:hunter2hunter2@db.internal/prod",
        b"HTTPS://app:hunter2hunter2@db.internal/prod",
    ]
    for sample in samples:
        out = engine.redact(sample)
        assert b"[redacted]" in out, sample
        assert sample not in out, sample


def test_a_handled_prompt_with_a_wait_returns_at_once(
    ctx, tools_module, fake_pi, tmp_path, monkeypatch
):
    """An extension that consumes the prompt must not burn the wait budget."""
    import time

    monkeypatch.setenv("FAKE_PI_SCENARIO", "handled")
    started = json.loads(tools_module.pi_lane({"action": "start", "cwd": str(tmp_path)}))
    lane_id = started["lane_id"]
    began = time.monotonic()
    try:
        out = json.loads(
            tools_module.pi_lane(
                {
                    "action": "send",
                    "lane_id": lane_id,
                    "message": "go",
                    "wait_s": 20,
                }
            )
        )
    finally:
        tools_module.pi_lane({"action": "stop", "lane_id": lane_id})
    elapsed = time.monotonic() - began
    assert out["status"] == "ok", out
    assert out["result"]["settled"] is True
    assert out["result"]["reason"] == "handled"
    assert elapsed < 5.0, f"a handled prompt burned {elapsed:.1f}s of wait"


def test_a_handled_prompt_does_not_wedge_the_lane(
    ctx, tools_module, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "handled")
    started = json.loads(
        tools_module.pi_lane({"action": "start", "cwd": str(tmp_path)})
    )
    lane_id = started["lane_id"]
    out = json.loads(
        tools_module.pi_lane(
            {"action": "send", "lane_id": lane_id, "message": "go"}
        )
    )
    assert out["status"] == "ok"
    status = json.loads(
        tools_module.pi_lane({"action": "status", "lane_id": lane_id})
    )
    assert status["lane"]["state"] == "idle", "a handled prompt must release the lane"


def test_a_stop_that_leaves_the_child_alive_is_not_reported_ok(tools_module):
    """The call returned, but the process it had to end is still running."""

    class Store:
        def stop(self, lane_id, grace=None, owner=None):
            return {
                "stopped": False,
                "orphan": True,
                "killed": False,
                "pid": 1,
                "note": "The child is still alive after every signal.",
            }

    out = json.loads(
        tools_module.pi_lane({"action": "stop", "lane_id": "pi-x"}, store=Store())
    )
    assert out["status"] == "error"
    assert out["code"] == "stop_failed"
    assert out["stopped"] is False


def test_a_provider_without_a_model_is_refused(tools_module, tmp_path, fake_pi):
    with pytest.raises(Exception) as caught:
        tools_module._spec_from_args(
            {"cwd": str(tmp_path), "provider": "some-provider"}, purpose="delegate"
        )
    assert getattr(caught.value, "code", "") == "bad_argument"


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
