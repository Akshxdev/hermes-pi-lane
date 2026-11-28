"""Live lane registry, per-session locks, and the durable ledger.

The ledger is the answer to a crash or a restart. It records the lane id,
the pid, the working directory and the session id for every lane this
plugin started. On the next load, a record whose process is still alive
becomes an orphan: reported, never silently adopted, because the pipes
that could drive it are gone.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from . import config
from .engine import Lane, LaneSpec, new_lane_id, pid_is_alive
from .errors import LaneLimitReached, LaneNotFound, SessionLocked


class LaneStore:
    def __init__(self, data_dir: str | os.PathLike):
        self.data_dir = Path(data_dir)
        self.log_dir = self.data_dir / "logs"
        self.ledger_path = self.data_dir / "lanes.json"
        self._lock = threading.RLock()
        self._lanes: dict[str, Lane] = {}
        self._sessions: dict[str, str] = {}
        self._orphans: dict[str, dict] = {}
        self._load()

    # ------------------------------------------------------------------ ledger

    @staticmethod
    def session_key(cwd: str, session_id: str | None) -> str | None:
        if not session_id:
            return None
        return f"{os.path.realpath(cwd)}::{session_id}"

    def _read_ledger(self) -> dict:
        try:
            raw = self.ledger_path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _load(self) -> None:
        data = self._read_ledger()
        lanes = data.get("lanes")
        if not isinstance(lanes, dict):
            return
        for lane_id, entry in lanes.items():
            if not isinstance(entry, dict):
                continue
            pid = entry.get("pid")
            if isinstance(pid, int) and pid_is_alive(pid):
                self._orphans[lane_id] = entry

    def _persist(self) -> None:
        with self._lock:
            payload = {
                "version": 1,
                "updated_at": int(time.time()),
                "lanes": {
                    lane_id: self._entry(lane) for lane_id, lane in self._lanes.items()
                },
                "orphans": dict(self._orphans),
            }
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.ledger_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp, self.ledger_path)
        except OSError:
            pass

    @staticmethod
    def _entry(lane: Lane) -> dict:
        snap = lane.snapshot()
        return {
            "lane_id": snap["lane_id"],
            "pid": snap["pid"],
            "purpose": snap["purpose"],
            "cwd": snap["cwd"],
            "session_id": snap["session_id"],
            "started_at": snap["started_at"],
            "log_path": snap["log_path"],
        }

    def orphans(self) -> list:
        with self._lock:
            return [dict(entry) for entry in self._orphans.values()]

    def drop_orphan(self, lane_id: str, force: bool = False) -> dict:
        """Forget an orphan, optionally killing a tree that is still alive."""
        with self._lock:
            entry = self._orphans.pop(lane_id, None)
            if entry is None:
                raise LaneNotFound(
                    f"There is no orphan lane with id {lane_id!r}.",
                    fix="Call pi_lane with action=status to list the known lanes.",
                    lane=lane_id,
                )
            pid = entry.get("pid")
            killed = False
            if force and isinstance(pid, int) and pid_is_alive(pid):
                from .engine import _kill_tree

                _kill_tree(pid, 9)
                killed = True
        self._persist()
        return {"dropped": lane_id, "killed": killed, "pid": pid}

    # ------------------------------------------------------------------- lanes

    def start(self, spec: LaneSpec) -> Lane:
        key = self.session_key(spec.cwd, spec.session_id)
        with self._lock:
            live = [lane for lane in self._lanes.values() if not lane.dead]
            if len(live) >= config.MAX_LANES:
                raise LaneLimitReached(
                    f"There are already {len(live)} live lanes. The limit is {config.MAX_LANES}.",
                    fix="Stop a lane with pi_lane action=stop, or reuse an open lane.",
                    lane_ids=[lane.lane_id for lane in live],
                )
            if key and key in self._sessions:
                holder = self._sessions[key]
                raise SessionLocked(
                    f"The session {spec.session_id!r} is already open in lane {holder!r}.",
                    fix="Two pi processes must not write one session file. Reuse that lane, "
                        "or start this one with a different session_id.",
                    lane=holder,
                    session_id=spec.session_id,
                )
            lane_id = new_lane_id()
            lane = Lane(lane_id, spec, str(self.log_dir / f"{lane_id}.jsonl"))
            self._lanes[lane_id] = lane
            if key:
                self._sessions[key] = lane_id
        try:
            lane.start()
        except Exception:
            with self._lock:
                self._lanes.pop(lane_id, None)
                if key:
                    self._sessions.pop(key, None)
            lane.kill()
            raise
        self._persist()
        return lane

    def get(self, lane_id: str) -> Lane:
        with self._lock:
            lane = self._lanes.get(lane_id)
        if lane is None:
            known = ", ".join(sorted(self._lanes)) or "none"
            raise LaneNotFound(
                f"There is no lane with id {lane_id!r}. Live lanes: {known}.",
                fix="Call pi_lane with action=status to list the live lanes.",
                lane=lane_id,
            )
        return lane

    def stop(self, lane_id: str, grace: float = config.STOP_GRACE_S) -> dict:
        lane = self.get(lane_id)
        result = lane.stop(grace)
        with self._lock:
            self._lanes.pop(lane_id, None)
            for key, holder in list(self._sessions.items()):
                if holder == lane_id:
                    self._sessions.pop(key, None)
        self._persist()
        return result

    def stop_all(self) -> list:
        with self._lock:
            lane_ids = list(self._lanes)
        results = []
        for lane_id in lane_ids:
            try:
                results.append({"lane_id": lane_id, **self.stop(lane_id)})
            except Exception as exc:  # never let one lane block the rest
                results.append({"lane_id": lane_id, "stopped": False, "error": str(exc)})
        return results

    def snapshots(self) -> list:
        with self._lock:
            lanes = list(self._lanes.values())
        return [lane.snapshot() for lane in lanes]

    def live_count(self) -> int:
        with self._lock:
            return sum(1 for lane in self._lanes.values() if not lane.dead)
