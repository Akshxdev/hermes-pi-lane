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
import signal
import threading
import time
from pathlib import Path

from . import config
from .engine import Lane, LaneSpec, _kill_tree, new_lane_id, pid_is_alive
from .errors import LaneLimitReached, LaneNotFound, SessionLocked


def _looks_like_pi(pid: int) -> bool:
    """True only when the process at this pid still runs a pi binary.

    The ledger outlives a reboot, so a recorded pid can belong to an unrelated
    process by the time someone stops the orphan. Never signal on a guess.
    """
    if os.name == "nt":
        return False  # cannot verify the image name here; refuse to kill
    # cmdline is briefly empty between fork and exec, so retry before refusing.
    for _ in range(10):
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return False
        if raw:
            first = raw.split(b"\0", 1)[0].decode("utf-8", "replace")
            return os.path.basename(first).lower() in (
                "pi",
                "pi.exe",
                "pi.cmd",
                "pi.bat",
            )
        time.sleep(0.1)
    return False


def _pid_start_time(pid: int) -> int | None:
    """Field 22 of /proc/<pid>/stat: the start time since boot.

    A pid alone does not identify a process across a reboot. The start time
    does, so a recycled pid can be told apart from the lane we recorded.
    """
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # The comm field can hold spaces and brackets, so cut after the last ")".
    tail = raw.rpartition(")")[2].split()
    try:
        return int(tail[19])
    except (IndexError, ValueError):
        return None


def _same_process(pid: int, entry: dict) -> bool:
    """False when the pid now belongs to another process.

    With no recorded start time there is no evidence either way, so the
    caller falls back to the executable name.
    """
    recorded = entry.get("pid_start")
    if not isinstance(recorded, int):
        return True
    current = _pid_start_time(pid)
    return current is not None and current == recorded


_BOOT_ID: str | None = None
_BOOT_ID_READ = False


def _boot_id() -> str | None:
    """The kernel boot id, so a pid from an earlier boot is never trusted."""
    global _BOOT_ID, _BOOT_ID_READ
    if not _BOOT_ID_READ:
        _BOOT_ID_READ = True
        try:
            _BOOT_ID = (
                Path("/proc/sys/kernel/random/boot_id").read_text().strip() or None
            )
        except OSError:
            _BOOT_ID = None
    return _BOOT_ID


def _is_zombie(pid: int) -> bool:
    """A zombie is already dead. A signal cannot correct it."""
    if os.name == "nt":
        return False
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    tail = raw.rpartition(")")[2].split()
    return bool(tail) and tail[0] == "Z"


def _entry_state(entry: dict) -> str:
    """One answer to "is this still the child we started?".

    Identity is the pid plus the process start time plus the boot id. The
    executable name is deliberately not part of it: a lane can be started from
    a wrapper, and the name is only a check before a signal, never proof that
    the record is dead. See ``_killable``.

    live      the recorded process is alive and is the same process
    zombie    the process is dead but its parent has not reaped it
    recycled  the pid now belongs to another process
    boot      the record comes from an earlier boot
    dead      no process at that pid
    """
    recorded_boot = entry.get("boot")
    current_boot = _boot_id()
    if recorded_boot and current_boot and recorded_boot != current_boot:
        return "boot"
    pid = entry.get("pid")
    if not isinstance(pid, int) or not pid_is_alive(pid):
        return "dead"
    if _is_zombie(pid):
        return "zombie"
    if not _same_process(pid, entry):
        return "recycled"
    return "live"


def _killable(entry: dict) -> bool:
    """True only when a signal cannot hit a stranger.

    The record must still name the same live child, the command line must
    show a pi binary, and the process must not share this process group.
    """
    if _entry_state(entry) != "live":
        return False
    pid = entry.get("pid")
    if not isinstance(pid, int) or not _looks_like_pi(pid):
        return False
    try:
        return os.getpgid(pid) != os.getpgrp()
    except (AttributeError, OSError):
        return False


def _owner_allows(
    lane: tuple[str, str], caller: tuple[str, str] | None
) -> bool:
    """True when the caller may touch this lane.

    ``caller=None`` means no ownership check (an internal call or the
    operator's share setting). A lane that records no owner at all is a legacy
    entry from a build before ownership existed: it stays reachable only to an
    internal call, because nobody can prove it is theirs.

    Two handles are accepted because hosts rotate one of them: a per-response
    run id changes every turn, and a context compression rotates the session
    id. The same conversation answers to both.
    """
    if caller is None or caller == ("", ""):
        # No identity supplied at all means an internal call (the module API),
        # not a host caller. Tool handlers always pass at least "anonymous".
        return True
    lane_owner, lane_session = lane
    call_owner, call_session = caller
    if not lane_owner and not lane_session:
        return False
    if lane_owner and lane_owner == call_owner:
        return True
    return bool(lane_session and lane_session == call_session)


class LaneStore:
    def __init__(
        self,
        data_dir: str | os.PathLike,
        idle_timeout_s: float | None = None,
    ):
        self.data_dir = Path(data_dir)
        self.log_dir = self.data_dir / "logs"
        self.ledger_path = self.data_dir / "lanes.json"
        self._lock = threading.RLock()
        self._lanes: dict[str, Lane] = {}
        self._sessions: dict[str, str] = {}
        self._orphans: dict[str, dict] = {}
        self.idle_timeout_s = (
            config.IDLE_LANE_TIMEOUT_S
            if idle_timeout_s is None
            else max(0.0, float(idle_timeout_s))
        )
        self.last_swept: list[dict] = []
        self._load()
        # A store that has just loaded has no lanes of its own, so every live
        # record belongs to an earlier process. End the ones whose owner is
        # gone; leave the ones another live Hermes still serves.
        self._reap_crashed_orphans()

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
        # Read both blocks. A live process can sit in either one after a
        # restart, and reading only "lanes" erased the orphans on the next run.
        candidates: dict[str, dict] = {}
        for block_name in ("orphans", "lanes"):
            block = data.get(block_name)
            if isinstance(block, dict):
                for lane_id, entry in block.items():
                    if isinstance(entry, dict):
                        candidates[lane_id] = entry
        for lane_id, entry in candidates.items():
            pid = entry.get("pid")
            if isinstance(pid, int) and pid_is_alive(pid):
                self._orphans[lane_id] = entry

    def _persist(self) -> None:
        # One lock for the snapshot, the temp file and the rename. A fixed
        # temp name let two writers clobber each other.
        with self._lock:
            payload = {
                "version": 1,
                "updated_at": int(time.time()),
                "lanes": {
                    lane_id: self._entry(lane) for lane_id, lane in self._lanes.items()
                },
                "orphans": dict(self._orphans),
            }
            self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(self.data_dir, 0o700)
            except OSError:
                pass
            tmp = self.ledger_path.with_name(
                f".{self.ledger_path.name}.{os.getpid()}.{threading.get_ident()}."
                f"{time.monotonic_ns()}.tmp"
            )
            try:
                # 0600 and fsync: the ledger holds absolute paths and the ids
                # needed to resume a session, and it should survive a crash.
                descriptor = os.open(
                    tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                )
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    handle.write(json.dumps(payload, indent=2))
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, self.ledger_path)
                # Publish the rename too. Without this a power loss can bring
                # back the previous ledger, and its pids are the very ones the
                # orphan checks exist to distrust.
                try:
                    dir_fd = os.open(self.data_dir, os.O_RDONLY)
                except OSError:
                    dir_fd = None
                if dir_fd is not None:
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
            except OSError:
                try:
                    tmp.unlink()
                except OSError:
                    pass

    @staticmethod
    def _entry(lane: Lane) -> dict:
        snap = lane.snapshot()
        pid = snap["pid"]
        return {
            "lane_id": snap["lane_id"],
            "pid": pid,
            # Recorded so a later run can prove the pid is this child and not
            # one that reused the number after a reboot.
            "pid_start": _pid_start_time(pid) if isinstance(pid, int) else None,
            "purpose": snap["purpose"],
            # Read from the spec, not the snapshot: the snapshot is the public
            # view, and ownership is internal.
            "owner": lane.spec.owner,
            "owner_session": lane.spec.owner_session,
            "cwd": snap["cwd"],
            "session_id": snap["session_id"],
            "started_at": snap["started_at"],
            "log_path": snap["log_path"],
            # The process that owns this lane, so a later run can tell a crash
            # leftover from a lane that another live Hermes is serving.
            "owner_pid": os.getpid(),
            "owner_start": _pid_start_time(os.getpid()),
            "boot": _boot_id(),
            "last_active_at": int(getattr(lane, "last_active", time.time())),
        }

    def orphans(self, owner: tuple[str, str] | None = None) -> list:
        with self._lock:
            # Re-check each pid. An orphan can exit between two status calls.
            alive = {
                lane_id: entry
                for lane_id, entry in self._orphans.items()
                if _entry_state(entry) == "live"
            }
            self._orphans = alive
            return [
                dict(entry)
                for entry in alive.values()
                if _owner_allows(
                    (
                        str(entry.get("owner") or ""),
                        str(entry.get("owner_session") or ""),
                    ),
                    owner,
                )
            ]

    @staticmethod
    def is_owned(lane: Lane, owner: tuple[str, str] | None) -> bool:
        return _owner_allows((lane.spec.owner, lane.spec.owner_session), owner)

    @staticmethod
    def reduce_snapshot(snap: dict) -> dict:
        """What another session may see about a lane it does not own.

        No cwd, no session id, no log path, no pid: a session id is a resume
        token, so sharing it would hand over the work, not just the status.
        """
        return {
            key: snap.get(key)
            for key in ("lane_id", "state", "purpose", "started_at")
        }

    def shared_snapshots(self, owner: tuple[str, str] | None) -> list:
        """Every lane, reduced where the caller is not the owner."""
        self._sweep_idle()
        with self._lock:
            self._release_dead_sessions()
            out = []
            for lane in self._lanes.values():
                snap = lane.snapshot()
                if not _owner_allows(
                    (lane.spec.owner, lane.spec.owner_session), owner
                ):
                    snap = self.reduce_snapshot(snap)
                    snap["owned"] = False
                else:
                    snap["owned"] = True
                out.append(snap)
            return out

    def _orphan_session_key(self, entry: dict) -> str | None:
        return self.session_key(entry.get("cwd") or "", entry.get("session_id"))

    @staticmethod
    def _orphan_is_live_pi(entry: dict) -> bool:
        """True only when the recorded pid is still the pi child we started."""
        return _entry_state(entry) == "live"

    def _release_dead_sessions(self) -> None:
        """Free a session key whose holder has died.

        Without this, a crashed lane keeps its (cwd, session id) lock for the
        life of the process, and the documented resume path is refused.
        """
        for key, holder in list(self._sessions.items()):
            lane = self._lanes.get(holder)
            if lane is None or lane.dead:
                self._sessions.pop(key, None)

    # --------------------------------------------------------- lifetime policy

    @staticmethod
    def _owner_process_alive(entry: dict) -> bool:
        """True when the Hermes process that wrote this record still runs."""
        pid = entry.get("owner_pid")
        if not isinstance(pid, int) or not pid_is_alive(pid):
            return False
        recorded = entry.get("owner_start")
        if isinstance(recorded, int):
            current = _pid_start_time(pid)
            if current is not None and current != recorded:
                return False
        return True

    def _reap_crashed_orphans(self) -> list[str]:
        """End the lanes of a Hermes process that is gone.

        A fresh store has no lanes in memory, so a live record belongs to an
        earlier process. If that process still runs, it owns the lane and this
        store must not touch it. If it is gone, the lane is a crash leftover:
        it holds memory and a session file, and no pipe can drive it again.
        """
        reaped: list[str] = []
        changed = False
        with self._lock:
            for lane_id, entry in list(self._orphans.items()):
                state = _entry_state(entry)
                if state != "live":
                    # Dead, recycled, not pi, a zombie, or an earlier boot:
                    # there is nothing safe to signal. Forget the record.
                    self._orphans.pop(lane_id, None)
                    changed = True
                    continue
                if self._owner_process_alive(entry):
                    # Another live Hermes serves this profile and owns it.
                    continue
                pid = entry["pid"]
                if not _looks_like_pi(pid):
                    # Cannot prove this is pi, so never signal it. Clear the
                    # record so it stops holding the session.
                    self._orphans.pop(lane_id, None)
                    changed = True
                    continue
                try:
                    same_group = os.getpgid(pid) == os.getpgrp()
                except (AttributeError, OSError):
                    same_group = False
                if same_group:
                    # Signalling the group would signal this process too.
                    continue
                _kill_tree(pid, signal.SIGTERM)
                reaped.append(lane_id)
            if reaped:
                # One wait for all of them, not one wait for each.
                time.sleep(config.ORPHAN_REAP_GRACE_S)
                for lane_id in reaped:
                    entry = self._orphans.get(lane_id) or {}
                    pid = entry.get("pid")
                    if (
                        isinstance(pid, int)
                        and pid_is_alive(pid)
                        and not _is_zombie(pid)
                    ):
                        _kill_tree(pid, signal.SIGKILL)
                    self._orphans.pop(lane_id, None)
                changed = True
            if changed:
                self._persist()
        return reaped

    def _sweep_idle(self) -> list[dict]:
        """Stop lanes that nobody has used for the idle timeout.

        Called from start and status. A lazy sweep needs no background thread
        and cannot race an unload. A running lane is never swept: its activity
        is its own proof of life.
        """
        timeout = self.idle_timeout_s
        if not timeout or timeout <= 0:
            return []
        now = time.time()
        with self._lock:
            victims = [
                lane_id
                for lane_id, lane in self._lanes.items()
                if not lane.dead
                and not lane.is_running()
                and now - float(getattr(lane, "last_active", now)) >= timeout
            ]
        swept: list[dict] = []
        for lane_id in victims:
            try:
                result = self.stop(lane_id, grace=config.STOP_GRACE_S)
            except Exception as exc:  # a failed sweep must not break the call
                swept.append(
                    {
                        "lane_id": lane_id,
                        "reason": "idle",
                        "stopped": False,
                        "error": str(exc),
                    }
                )
                continue
            swept.append({"lane_id": lane_id, "reason": "idle", **result})
        self.last_swept = swept
        return swept

    # ------------------------------------------------------------------- lanes

    def start(self, spec: LaneSpec, start_timeout: float = config.QUERY_TIMEOUT_S) -> Lane:
        key = self.session_key(spec.cwd, spec.session_id)
        spec_identity = (spec.owner, spec.owner_session)
        # Free an idle lane before the cap is checked, so an abandoned lane
        # cannot refuse a new one for the rest of the uptime.
        self._sweep_idle()
        with self._lock:
            self._release_dead_sessions()
            # The cap is on long-lived lanes. A synchronous delegation must not
            # be starved by four open lanes.
            live = [
                lane
                for lane in self._lanes.values()
                if not lane.dead and lane.spec.purpose == "lane"
            ]
            # Two caps: one session must not take every slot, and no number of
            # sessions may fork the machine to a halt.
            mine = [
                lane
                for lane in live
                if (lane.spec.owner, lane.spec.owner_session)
                == (spec.owner, spec.owner_session)
            ]
            if spec.purpose == "lane" and len(mine) >= config.MAX_LANES:
                raise LaneLimitReached(
                    f"This conversation already holds {len(mine)} live lanes, "
                    f"the per-conversation cap of {config.MAX_LANES}.",
                    fix="Call pi_lane action=status, then stop one with action=stop, "
                        "or send to a lane you already have.",
                )
            # Orphans are live pi children too: a crash must not let the next
            # process admit a fresh set while the old ones still run.
            orphan_live = sum(
                1 for entry in self._orphans.values() if _entry_state(entry) == "live"
            )
            total_live = (
                sum(1 for lane in self._lanes.values() if not lane.dead) + orphan_live
            )
            if total_live >= config.MAX_LANES_TOTAL:
                raise LaneLimitReached(
                    f"The profile is at its cap of {config.MAX_LANES_TOTAL} live lanes; "
                    "lanes held by other chats count against it.",
                    fix="Free one you own: pi_lane action=status, then action=stop, "
                        "then retry. You cannot see or free another chat's lane.",
                )
            if key and key in self._sessions:
                holder_id = self._sessions[key]
                holder = self._lanes.get(holder_id)
                if holder is None or holder.dead:
                    self._sessions.pop(key, None)
                else:
                    # Name the holder only when the caller already owns it.
                    # Otherwise the refusal would tell one session the id of
                    # another session's lane.
                    if _owner_allows(
                        (holder.spec.owner, holder.spec.owner_session), spec_identity
                    ):
                        raise SessionLocked(
                            f"The session {spec.session_id!r} is already open in lane {holder_id!r}.",
                            fix="Two pi processes must not write one session file. Reuse that lane, "
                                "or start this one with a different session_id.",
                            lane=holder_id,
                            session_id=spec.session_id,
                        )
                    raise SessionLocked(
                        f"The session {spec.session_id!r} is already open in another lane.",
                        fix="Two pi processes must not write one session file. "
                            "Use a different session_id.",
                        session_id=spec.session_id,
                    )
            if key:
                # A live orphan holds the session too, and it may belong to an
                # earlier Hermes process. The in-memory map cannot see that.
                # An orphan whose pid is gone, or whose pid now belongs to
                # another process, holds nothing: drop it, so it cannot refuse
                # this start for the rest of the uptime.
                stale = [
                    orphan_id
                    for orphan_id, orphan in self._orphans.items()
                    if self._orphan_session_key(orphan) == key
                    and not self._orphan_is_live_pi(orphan)
                ]
                for orphan_id in stale:
                    self._orphans.pop(orphan_id, None)
                if stale:
                    self._persist()
                for orphan in self._orphans.values():
                    if self._orphan_session_key(orphan) == key:
                        # Attach the id only when the caller already owns it:
                        # otherwise this refusal is the enumeration oracle the
                        # rest of the design removes.
                        owner_visible = _owner_allows(
                            (
                                str(orphan.get("owner") or ""),
                                str(orphan.get("owner_session") or ""),
                            ),
                            spec_identity,
                        )
                        context = {"session_id": spec.session_id}
                        if owner_visible:
                            context["lane"] = orphan.get("lane_id")
                        raise SessionLocked(
                            f"The session {spec.session_id!r} is held by an orphan lane."
                            + (f" {orphan.get('lane_id')!r}." if owner_visible else ""),
                            fix="Stop that lane id, then start again. Two pi processes "
                                "must not write one session file.",
                            **context,
                        )
            lane_id = new_lane_id()
            lane = Lane(lane_id, spec, str(self.log_dir / f"{lane_id}.jsonl"))
            self._lanes[lane_id] = lane
            if key:
                self._sessions[key] = lane_id
        try:
            lane.start(start_timeout)
        except Exception:
            with self._lock:
                self._lanes.pop(lane_id, None)
                if key:
                    self._sessions.pop(key, None)
            lane.kill()
            # Reap the child. A failed start must not leave a zombie behind.
            try:
                if lane.proc is not None:
                    lane.proc.wait(timeout=5)
            except Exception:
                pass
            raise
        self._persist()
        return lane

    def get(self, lane_id: str, owner: tuple[str, str] | None = None) -> Lane:
        with self._lock:
            lane = self._lanes.get(lane_id)
            if lane is not None and not _owner_allows(
                (lane.spec.owner, lane.spec.owner_session), owner
            ):
                # Another session's lane is indistinguishable from one that
                # does not exist, so the refusal cannot be used to enumerate.
                lane = None
        if lane is None:
            raise LaneNotFound(
                f"No lane with id {lane_id!r} is open in this conversation; "
                "a lane id belongs to the conversation that started it.",
                fix="Call pi_lane action=status to list this conversation's lanes, "
                    "then start a new lane. Another chat's lane cannot be reached here.",
                lane=lane_id,
            )
        return lane

    def stop(
        self,
        lane_id: str,
        grace: float = config.STOP_GRACE_S,
        owner: tuple[str, str] | None = None,
    ) -> dict:
        with self._lock:
            if lane_id not in self._lanes and lane_id in self._orphans:
                # An orphan is a lane from an older run. The only useful
                # action is to end its process and forget it.
                entry = self._orphans.get(lane_id) or {}
                if not _owner_allows(
                    (
                        str(entry.get("owner") or ""),
                        str(entry.get("owner_session") or ""),
                    ),
                    owner,
                ):
                    # Someone else's orphan. Same answer as a missing lane, so
                    # it cannot be used to enumerate.
                    raise LaneNotFound(
                        f"No lane with id {lane_id!r} is open in this conversation; "
                        "a lane id belongs to the conversation that started it.",
                        fix="Call pi_lane action=status to list this conversation's lanes, "
                            "then start a new lane. Another chat's lane cannot be reached here.",
                        lane=lane_id,
                    )
                pid = entry.get("pid")
                if not isinstance(pid, int):
                    self._orphans.pop(lane_id, None)
                    self._persist()
                    return {
                        "stopped": True,
                        "orphan": True,
                        "killed": False,
                        "pid": None,
                        "note": "The record had no process id. The orphan was cleared.",
                    }
                state = _entry_state(entry)
                if state != "live":
                    # Nothing safe to signal: the pid is gone, belongs to
                    # another process, is not pi, is a zombie, or the record
                    # comes from an earlier boot. Clear it so it stops holding
                    # the session.
                    self._orphans.pop(lane_id, None)
                    self._persist()
                    notes = {
                        "recycled": "The recorded pid now belongs to another process. "
                                    "The orphan was cleared and nothing was signalled.",
                        "zombie": "That process is already dead. The orphan was cleared.",
                        "boot": "The record comes from an earlier boot, so its pid means "
                                "nothing now. The orphan was cleared and nothing was signalled.",
                        "dead": "That process is already gone. The orphan was cleared.",
                    }
                    return {
                        "stopped": state in ("dead", "zombie", "boot"),
                        "orphan": True,
                        "killed": False,
                        "pid": pid,
                        "note": notes.get(state, "The orphan was cleared."),
                    }
                if not _looks_like_pi(pid):
                    # Cannot prove this is pi. On Windows that is always true.
                    # Clear the entry so it stops holding the session, but never
                    # signal a process we cannot name.
                    self._orphans.pop(lane_id, None)
                    self._persist()
                    return {
                        "stopped": False,
                        "orphan": True,
                        "killed": False,
                        "pid": pid,
                        "note": "That pid is not provably a pi process. Left alone, "
                                "and the orphan was cleared so it no longer holds the session.",
                    }
                try:
                    same_group = os.getpgid(pid) == os.getpgrp()
                except (AttributeError, OSError):
                    same_group = False
                if same_group:
                    self._orphans.pop(lane_id, None)
                    self._persist()
                    return {
                        "stopped": False,
                        "orphan": True,
                        "killed": False,
                        "pid": pid,
                        "note": "That pid shares this process group. Refused to "
                                "signal it, and the orphan was cleared.",
                    }
                self._orphans.pop(lane_id, None)
                _kill_tree(pid, signal.SIGKILL)
                self._persist()
                return {"stopped": True, "orphan": True, "killed": True, "pid": pid}
        lane = self.get(lane_id, owner)
        result = lane.stop(grace)
        with self._lock:
            if result.get("stopped"):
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
                lane = self.get(lane_id)
                if lane.is_running():
                    # Closing stdin ends pi at once, so abort first and give the
                    # turn a moment to land before the shutdown.
                    try:
                        lane.abort(timeout=5)
                    except Exception:
                        pass
                results.append({"lane_id": lane_id, **self.stop(lane_id)})
            except Exception as exc:  # never let one lane block the rest
                results.append({"lane_id": lane_id, "stopped": False, "error": str(exc)})
        return results

    def snapshots(self, owner: tuple[str, str] | None = None) -> list:
        self._sweep_idle()
        with self._lock:
            # A dead lane must not keep a session key while status is read.
            self._release_dead_sessions()
            lanes = [
                lane
                for lane in self._lanes.values()
                if _owner_allows((lane.spec.owner, lane.spec.owner_session), owner)
            ]
        return [lane.snapshot() for lane in lanes]

    def live_count(self) -> int:
        with self._lock:
            return sum(1 for lane in self._lanes.values() if not lane.dead)
