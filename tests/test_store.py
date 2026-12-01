"""The store keeps two writers off one session file and caps live lanes."""

from __future__ import annotations

import json
import os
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
                    "orphans": {
                        "pi-old": {
                            "lane_id": "pi-old",
                            "pid": child.pid,
                            # A live owner keeps the startup sweep away, so the
                            # stop guard is what this test exercises.
                            "owner_pid": os.getpid(),
                            "owner_start": store_module._pid_start_time(os.getpid()),
                        }
                    },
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
                    "orphans": {
                        "pi-old": {
                            "lane_id": "pi-old",
                            "pid": child.pid,
                            "pid_start": store_module._pid_start_time(child.pid),
                            "boot": store_module._boot_id(),
                            # A live owner means another Hermes serves this
                            # profile, so the startup sweep leaves the lane.
                            "owner_pid": os.getpid(),
                            "owner_start": store_module._pid_start_time(os.getpid()),
                        }
                    },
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
                    "boot": store_module._boot_id(),
                    # Another live Hermes owns it, so startup leaves it.
                    "owner_pid": os.getpid(),
                    "owner_start": store_module._pid_start_time(os.getpid()),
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


def test_a_crashed_owner_leaves_a_lane_that_the_next_store_reaps(
    store_module, tmp_path
):
    """A lane whose Hermes process is gone must not survive the next load."""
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
                "pi-crashed": {
                    "lane_id": "pi-crashed",
                    "pid": child.pid,
                    "pid_start": store_module._pid_start_time(child.pid),
                    "boot": store_module._boot_id(),
                    # No process has this pid, so the owner is gone.
                    "owner_pid": 2**31 - 1,
                    "owner_start": 1,
                }
            },
        )
        store = store_module.LaneStore(data)
        assert store.orphans() == [], "the crashed lane must not stay in the ledger"
        child.wait(timeout=5)
        assert child.returncode is not None, "the lane process must be gone"
    finally:
        if child.poll() is None:
            child.kill()


def test_a_lane_owned_by_a_live_process_is_not_reaped(store_module, tmp_path):
    """Two Hermes processes can serve one profile: never reap the other one."""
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
                "pi-live": {
                    "lane_id": "pi-live",
                    "pid": child.pid,
                    "pid_start": store_module._pid_start_time(child.pid),
                    "boot": store_module._boot_id(),
                    "owner_pid": os.getpid(),
                    "owner_start": store_module._pid_start_time(os.getpid()),
                }
            },
        )
        store = store_module.LaneStore(data)
        assert len(store.orphans()) == 1, "a live owner must keep its lane"
        assert child.poll() is None
    finally:
        if child.poll() is None:
            child.kill()


def test_an_idle_lane_is_stopped_by_the_sweep(
    store_module, engine, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    store = store_module.LaneStore(tmp_path / "data", idle_timeout_s=0.05)
    lane = store.start(engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi))
    try:
        time.sleep(0.2)
        assert store.snapshots() == [], "the idle lane must be gone"
        assert [item["lane_id"] for item in store.last_swept] == [lane.lane_id]
        assert store.last_swept[0]["reason"] == "idle"
    finally:
        store.stop_all()


def test_a_running_lane_is_not_swept(
    store_module, engine, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    store = store_module.LaneStore(tmp_path / "data", idle_timeout_s=0.05)
    lane = store.start(engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi))
    try:
        lane.last_active = time.time() - 3600
        with lane._cond:
            lane._pending_runs = 1
        listed = [item["lane_id"] for item in store.snapshots()]
        assert listed == [lane.lane_id], "a running lane is never idle"
        with lane._cond:
            lane._pending_runs = 0
    finally:
        store.stop_all()


def test_a_lane_inside_the_timeout_survives(
    store_module, engine, fake_pi, tmp_path, monkeypatch
):
    monkeypatch.setenv("FAKE_PI_SCENARIO", "echo")
    store = store_module.LaneStore(tmp_path / "data", idle_timeout_s=60)
    lane = store.start(engine.LaneSpec(cwd=str(tmp_path), pi_path=fake_pi))
    try:
        assert [item["lane_id"] for item in store.snapshots()] == [lane.lane_id]
        assert store.last_swept == []
    finally:
        store.stop_all()
