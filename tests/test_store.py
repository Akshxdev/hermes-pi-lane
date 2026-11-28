"""The store keeps two writers off one session file and caps live lanes."""

from __future__ import annotations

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
