"""The store keeps two writers off one session file and caps live lanes."""

from __future__ import annotations

import json
import subprocess
import time

import pytest


def test_two_lanes_cannot_share_one_session(store_module, engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    store = store_module.LaneStore(tmp_path / "data")
    first = store.start(engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi, session_id="s1"))
    try:
        with pytest.raises(Exception) as caught:
            store.start(engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi, session_id="s1"))
        assert getattr(caught.value, "code", "") == "session_locked"
        assert caught.value.payload()["fix"]
    finally:
        store.stop_all()
    assert first.snapshot()["state"] in {"idle", "dead"}


def test_the_same_session_in_another_directory_is_allowed(
    store_module, engine, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    other = tmp_path / "other"
    other.mkdir()
    store = store_module.LaneStore(tmp_path / "data")
    try:
        store.start(engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi, session_id="s1"))
        second = store.start(engine.LaneSpec(cwd=str(other), pi_path=fake_pi, session_id="s1"))
        assert second.snapshot()["state"] in {"idle", "starting"}
    finally:
        store.stop_all()


def test_lane_limit_is_enforced(store_module, engine, fake_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    config_mod = store_module.config
    store = store_module.LaneStore(tmp_path / "data")
    try:
        for _ in range(config_mod.MAX_LANES):
            store.start(engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi))
        with pytest.raises(Exception) as caught:
            store.start(engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi))
        assert getattr(caught.value, "code", "") == "lane_limit_reached"
    finally:
        store.stop_all()


def test_a_live_pid_becomes_an_orphan_after_a_restart(
    store_module, engine, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    data = tmp_path / "data"
    first = store_module.LaneStore(data)
    lane = first.start(engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi))
    try:
        reloaded = store_module.LaneStore(data)
        orphans = reloaded.orphans()
        assert len(orphans) == 1
        assert orphans[0]["pid"] == lane.pid
    finally:
        first.stop_all()


def test_a_dead_pid_is_not_kept_as_an_orphan(store_module, tmp_path):
    data = tmp_path / "data"
    data.mkdir(parents=True)
    (data / "lanes.json").write_text(
        '{"version": 1, "lanes": {"pi-dead": {"lane_id": "pi-dead", "pid": 999999}}}',
        encoding="utf-8",
    )
    store = store_module.LaneStore(data)
    assert store.orphans() == []


def test_a_dead_lane_releases_its_session_lock(
    store_module, engine, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    store = store_module.LaneStore(tmp_path / "data")
    spec = engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi, session_id="s1")
    first = store.start(spec)
    try:
        first.kill()
        deadline = time.time() + 5
        while not first.dead and time.time() < deadline:
            time.sleep(0.01)
        # The documented resume path must work after a crash.
        second = store.start(
            engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi, session_id="s1")
        )
        assert second.lane_id != first.lane_id
    finally:
        store.stop_all()


def test_orphans_survive_a_second_restart(
    store_module, engine, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    data = tmp_path / "data"
    first = store_module.LaneStore(data)
    lane = first.start(engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi))
    try:
        second = store_module.LaneStore(data)
        assert len(second.orphans()) == 1
        second._persist()  # simulate the write that follows a restart
        third = store_module.LaneStore(data)
        assert len(third.orphans()) == 1, "the second restart erased the orphan"
    finally:
        first.stop_all()


def test_the_lane_cap_does_not_block_a_delegation(
    store_module, engine, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    store = store_module.LaneStore(tmp_path / "data")
    try:
        for _ in range(store_module.config.MAX_LANES):
            store.start(engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi))
        delegate = store.start(
            engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi, purpose="delegate")
        )
        assert delegate.snapshot()["purpose"] == "delegate"
    finally:
        store.stop_all()


def test_stop_does_not_kill_a_recycled_pid(store_module, tmp_path):
    data = tmp_path / "data"
    data.mkdir(parents=True)
    # A live process that is not pi. The ledger outlives a reboot, so this is
    # what a reused pid looks like on the next start.
    child = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        (data / "lanes.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "lanes": {},
                    "orphans": {"pi-old": {"lane_id": "pi-old", "pid": child.pid}},
                }
            ),
            encoding="utf-8",
        )
        store = store_module.LaneStore(data)
        assert len(store.orphans()) == 1
        result = store.stop("pi-old")
        assert result["killed"] is False
        assert result["stopped"] is False
        assert child.poll() is None, "an unrelated process must survive"
        # Keeping the entry would refuse the session for the rest of the
        # uptime, and no tool action could ever clear it.
        assert store.orphans() == [], "a cleared orphan must stop holding the session"
    finally:
        if child.poll() is None:
            child.kill()


def _wait_for_exec(pid: int, name: bytes = b"pi") -> None:
    """Wait until the child has replaced bash with the named program."""
    import time

    for _ in range(200):
        try:
            raw = open(f"/proc/{pid}/cmdline", "rb").read()
        except OSError:
            return
        if raw.startswith(name + b"\0"):
            return
        time.sleep(0.02)


def test_stop_kills_an_orphan_that_is_still_pi(store_module, tmp_path):
    data = tmp_path / "data"
    data.mkdir(parents=True)
    child = subprocess.Popen(
        ["bash", "-c", "exec -a pi sleep 30"], start_new_session=True
    )
    try:
        _wait_for_exec(child.pid)
        (data / "lanes.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "lanes": {},
                    "orphans": {"pi-old": {"lane_id": "pi-old", "pid": child.pid}},
                }
            ),
            encoding="utf-8",
        )
        store = store_module.LaneStore(data)
        result = store.stop("pi-old")
        assert result["killed"] is True
        assert store.orphans() == []
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill()


def _write_ledger(data, orphans: dict) -> None:
    (data / "lanes.json").write_text(
        json.dumps({"version": 1, "lanes": {}, "orphans": orphans}),
        encoding="utf-8",
    )


def test_a_recycled_pid_does_not_lock_the_session(
    store_module, engine, fake_pi, tmp_path
):
    """A pid that now belongs to another process holds no session.

    The ledger outlives a reboot. Without a start-time check, a reused pid
    refused the session until the next restart, and no tool action cleared it.
    """
    data = tmp_path / "data"
    data.mkdir(parents=True)
    child = subprocess.Popen(["sleep", "30"], start_new_session=True)
    real_start = store_module._pid_start_time(child.pid)
    try:
        _write_ledger(
            data,
            {
                "pi-old": {
                    "lane_id": "pi-old",
                    "pid": child.pid,
                    "cwd": str(tmp_path),
                    "session_id": "busy",
                    "pid_start": (real_start or 0) + 1,
                }
            },
        )
        store = store_module.LaneStore(data)
        try:
            lane = store.start(
                engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi, session_id="busy")
            )
        finally:
            store.stop_all()
        assert lane.snapshot()["session_id"] == "busy"
        assert child.poll() is None, "the recycled pid must not be signalled"
    finally:
        if child.poll() is None:
            child.kill()


def test_a_live_orphan_still_locks_the_session(store_module, engine, fake_pi, tmp_path):
    """The guard must still refuse a session that a real pi child holds."""
    data = tmp_path / "data"
    data.mkdir(parents=True)
    child = subprocess.Popen(
        ["bash", "-c", "exec -a pi sleep 30"], start_new_session=True
    )
    try:
        _wait_for_exec(child.pid)
        _write_ledger(
            data,
            {
                "pi-old": {
                    "lane_id": "pi-old",
                    "pid": child.pid,
                    "cwd": str(tmp_path),
                    "session_id": "busy",
                    "pid_start": store_module._pid_start_time(child.pid),
                }
            },
        )
        store = store_module.LaneStore(data)
        try:
            store.start(
                engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi, session_id="busy")
            )
        except Exception as caught:
            assert getattr(caught, "code", "") == "session_locked"
        else:
            raise AssertionError("a live orphan must still hold the session")
    finally:
        if child.poll() is None:
            child.kill()
