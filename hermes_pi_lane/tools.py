"""The two Hermes tools.

``pi_delegate`` is the blocking shape: one task, one answer, one session id
that survives a timeout. ``pi_lane`` is the live shape: a long-lived pi
child in RPC mode, kept open across agent turns, with steering and status.

Both handlers return a JSON string. A fault becomes a payload with a
stable code and a named fix. A traceback never reaches the caller.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path

from . import capabilities, config
from .engine import LaneSpec
from .errors import BadArgument, DataDirUnavailable, LaneDead, PiLaneError
from .store import LaneStore

logger = logging.getLogger(__name__)

_STORE: LaneStore | None = None
_STORE_KEY: str | None = None
_STORE_LOCK = threading.Lock()

LANE_ACTIONS = ("start", "send", "wait", "status", "logs", "stop", "abort")
SEND_MODES = ("prompt", "steer", "follow_up")
THINKING = ("off", "minimal", "low", "medium", "high", "xhigh", "max")


# --------------------------------------------------------------------- helpers


def _dumps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _clamp(value, low: float, high: float, default: float) -> float:
    """Read a number, or fail. A typo must not silently become the default."""
    if value is None or value == "":
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise BadArgument(
            f"Expected a number, got {type(value).__name__}.",
            fix="Pass a number of seconds.",
        )
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise BadArgument(
            f"Expected a number of seconds, got {value!r}.",
            fix="Pass a number of seconds.",
        ) from None
    return max(low, min(high, number))


def _text_arg(args: dict, name: str, required: bool = False) -> str | None:
    value = args.get(name)
    if value is None or value == "":
        if required:
            raise BadArgument(
                f"The {name!r} argument is required.",
                fix="Pass a non-empty string for this argument.",
                argument=name,
            )
        return None
    if not isinstance(value, str):
        raise BadArgument(
            f"The {name!r} argument must be a string.",
            fix="Pass a string.",
            argument=name,
        )
    return value


def _cwd_arg(args: dict, default: str | None = None) -> str:
    # os.getcwd() is the Hermes home on the gateway and desktop surfaces, so
    # the host's session directory must win over it.
    raw = args.get("cwd") or default or os.getcwd()
    if not isinstance(raw, str):
        raise BadArgument("cwd must be a string.", fix="Pass a directory path.")
    cwd = os.path.abspath(os.path.expanduser(raw))
    if not os.path.isdir(cwd):
        raise BadArgument(
            f"The working directory does not exist: {cwd}",
            fix="Pass an existing directory, or omit cwd to use the current one.",
            cwd=cwd,
        )
    return cwd


_UNREADABLE = object()


def _config(ctx, key: str, default=None):
    """Read one plugin setting, tolerating a host that has no settings API.

    ``_UNREADABLE`` means the host has the API but the read failed. Callers
    that guard a privilege (trust) must treat that as "off", never as "unset",
    because an unset key falls back to the deprecated environment variable.
    """
    getter = getattr(ctx, "get_config", None)
    if not callable(getter):
        return default
    try:
        return getter(key, default)
    except Exception:  # a host fault must not turn into a crash
        logger.warning("hermes-pi-lane: could not read the %r setting", key)
        return _UNREADABLE


def _session_cwd(ctx) -> str | None:
    """The calling session's directory, resolved now.

    Resolved per call: a gateway serves many sessions from one process, so a
    value captured at registration would belong to whichever session loaded
    the plugin.
    """
    getter = getattr(ctx, "session_cwd", None)
    if not callable(getter):
        return None
    try:
        value = getter()
    except Exception:
        return None
    return str(value) if value else None


_ANON_WARNED = False


def _identity(ctx, kwargs: dict | None = None) -> tuple[str, str]:
    """The calling turn's identity: (conversation, session).

    Both handles are recorded because a host may rotate either one: a
    per-response run id changes every turn, and a context compression rotates
    the session id. A lane answers to either, so the same chat keeps its lane.

    Only the documented handler keywords are used. With no identity at all
    (cron, an old host) the caller joins one anonymous bucket, so it can never
    reach a chat's lanes.
    """
    kwargs = kwargs or {}
    conversation = str(kwargs.get("conversation_id") or "").strip()
    session = str(kwargs.get("session_id") or "").strip()
    if not conversation and not session:
        global _ANON_WARNED
        if not _ANON_WARNED:
            _ANON_WARNED = True
            logger.warning(
                "hermes-pi-lane: the host supplied no session identity, so this "
                "caller shares one anonymous lane pool. Hermes 0.23 and later "
                "pass a conversation id."
            )
        conversation = "anonymous"
    return conversation, session


def _data_dir(ctx) -> str:
    """Return a profile-scoped directory for the ledger and the logs.

    It must sit outside the plugin's own install tree: ``hermes plugins remove``
    deletes that tree, and the crash ledger is exactly what a user needs then.
    """
    state = getattr(ctx, "state", None)
    state_dir = getattr(state, "data_dir", None)
    if state_dir:
        return str(state_dir)
    getter = getattr(ctx, "plugin_data_dir", None)
    if callable(getter):
        for args in ((), ("hermes-pi-lane",)):
            try:
                path = getter(*args)
            except TypeError:
                continue
            except Exception:  # a host fault must not stop registration
                break
            if path:
                return str(path)
    # No guessing: writing into a bare HERMES_HOME can land outside the active
    # profile, and a wrong path is worse than a clear refusal.
    raise DataDirUnavailable(
        "hermes-pi-lane cannot start: the host reported no plugin data directory, "
        "so lane state and logs have nowhere safe to live.",
        fix="Run `hermes plugins doctor hermes-pi-lane`. If it repeats, upgrade Hermes: "
            "this plugin needs a host that reports a plugin data directory.",
    )


def _store() -> LaneStore:
    with _STORE_LOCK:
        if _STORE is None:
            raise BadArgument(
                "The pi lane store is not ready.",
                fix="This is a plugin fault. Reload the plugin and retry.",
            )
        return _STORE


_WARNED: set[tuple[str, str]] = set()


def _new_warnings(version: str, warnings: list[str]) -> list[str]:
    """Return each version warning once per process.

    Every result already carries the version. A warning that repeats on every
    call spends tokens and trains the reader to ignore the field.
    """
    fresh: list[str] = []
    for text in warnings:
        key = (version, text)
        if key in _WARNED:
            continue
        _WARNED.add(key)
        fresh.append(text)
    return fresh


def _pi_info(pi_path: str | None) -> tuple[dict, list]:
    info = capabilities.probe(pi_path)
    return info, _new_warnings(str(info.get("version") or ""), list(info.get("warnings") or []))


# pi binds a session to a working directory. Keep the id to characters that are
# safe in a filename, because a build without pi's own check builds the session
# path from this value.
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _session_id_arg(args: dict) -> str | None:
    value = _text_arg(args, "session_id")
    if value is None:
        return None
    if not _SESSION_ID_RE.match(value):
        raise BadArgument(
            "The 'session_id' value has characters that are not allowed.",
            fix="Use letters, digits, dot, dash or underscore, up to 64 characters.",
            argument="session_id",
        )
    return value


def _strict_bool(value, name: str, default: bool = False) -> bool:
    """Read a boolean from settings without letting the string "false" win."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes"):
            return True
        if lowered in ("0", "false", "no", ""):
            return False
    logger.warning(
        "hermes-pi-lane: the %r setting is not a boolean; using %r", name, default
    )
    return default


def _operator_pi_path(ctx=None) -> str | None:
    """The pi binary the operator selected, if any.

    A plugin setting first, so it is per profile and appears in the settings
    form. The old environment variable still works, with a warning: it is
    process-wide, so one gateway could not hold a different value per profile.
    """
    value = _config(ctx, "pi_path", None)
    if value is _UNREADABLE:
        value = None
    if value:
        return os.path.realpath(os.path.expanduser(str(value)))
    legacy = os.environ.get("HERMES_PI_LANE_PI")
    if legacy:
        logger.warning(
            "hermes-pi-lane: HERMES_PI_LANE_PI is deprecated; set the plugin "
            "setting 'pi_path' instead."
        )
        return os.path.realpath(os.path.expanduser(legacy))
    return None


def _pi_path_arg(args: dict, ctx=None) -> str | None:
    operator = _operator_pi_path(ctx)
    value = _text_arg(args, "pi_path")
    if value is None:
        return operator
    if operator is None:
        raise BadArgument(
            "pi_path was refused: the pi binary comes from this profile's settings, "
            "not from a tool call.",
            fix="Drop pi_path and call again. The run uses the binary the settings "
                "select, or PATH when they select none.",
            argument="pi_path",
        )
    if os.path.realpath(os.path.expanduser(value)) != operator:
        raise BadArgument(
            "pi_path was refused: it must match the binary this profile's settings select.",
            fix="Drop pi_path and call again. The setting already chose the binary.",
            argument="pi_path",
        )
    return operator


def _trust_arg(args: dict, ctx=None) -> bool:
    """Project trust is the operator's decision, never the model's."""
    if args.get("trust") is not None:
        raise BadArgument(
            "trust is an operator setting, not a tool argument.",
            fix="Unset trust. The operator enables project trust once with the "
                "plugin setting 'trust'.",
            argument="trust",
        )
    configured = _config(ctx, "trust", None)
    if configured is _UNREADABLE:
        # The host has settings but the read failed. Fail closed: a stale
        # HERMES_PI_LANE_TRUST in the environment must not approve a project
        # that the profile says is untrusted.
        return False
    if configured is not None:
        return _strict_bool(configured, "trust")
    return os.environ.get("HERMES_PI_LANE_TRUST", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def _tools_arg(args: dict) -> str:
    """Read the tool allowlist without letting an empty value widen it."""
    if "tools" in args and args.get("tools") == "":
        raise BadArgument(
            "The 'tools' value is empty.",
            fix="Name at least one tool, or omit tools to use the default.",
            argument="tools",
        )
    return _text_arg(args, "tools") or config.DEFAULT_TOOLS


def _spec_from_args(
    args: dict,
    *,
    purpose: str,
    default_cwd: str | None = None,
    owner: tuple[str, str] = ("", ""),
    ctx=None,
) -> LaneSpec:
    thinking = _text_arg(args, "thinking")
    if thinking is not None and thinking not in THINKING:
        raise BadArgument(
            f"Unknown thinking level {thinking!r}.",
            fix=f"Use one of: {', '.join(THINKING)}.",
            argument="thinking",
        )
    model = _text_arg(args, "model")
    provider = _text_arg(args, "provider")
    if provider and not model:
        raise BadArgument(
            "pi refuses a provider without a model.",
            fix="Pass model as well, for example model='deepseek/deepseek-v4.1-flash', "
                "or drop provider and let pi use its own configuration.",
            argument="provider",
        )
    return LaneSpec(
        cwd=_cwd_arg(args, default_cwd),
        session_id=_session_id_arg(args),
        model=model,
        provider=provider,
        thinking=thinking,
        tools=_tools_arg(args),
        trust=_trust_arg(args, ctx),
        pi_path=_pi_path_arg(args, ctx),
        purpose=purpose,
        owner=owner[0],
        owner_session=owner[1],
    )


def _error_payload(exc: BaseException) -> dict:
    if isinstance(exc, PiLaneError):
        return exc.payload()
    logger.exception("hermes-pi-lane: unexpected fault")
    return {
        "status": "error",
        "code": "internal_error",
        "error": f"{type(exc).__name__}: {exc}",
        "fix": "This is a plugin fault. Report it with the log path from the lane status.",
    }


# ------------------------------------------------------------------ pi_delegate


def pi_delegate(
    args: dict,
    store: LaneStore | None = None,
    default_cwd: str | None = None,
    ctx=None,
    owner: tuple[str, str] = ("", ""),
) -> str:
    session_id: str | None = None
    try:
        prompt = _text_arg(args, "prompt", required=True) or ""
        if not prompt.strip():
            raise BadArgument(
                "The 'prompt' argument is empty.",
                fix="Pass the task for pi.",
                argument="prompt",
            )
        # Choose the id before anything can fail. A bad path, a missing binary
        # or a locked session then still hands back the handle to resume with.
        session_id = _text_arg(args, "session_id") or f"pi-{uuid.uuid4().hex[:8]}"
        spec = _spec_from_args(
            args, purpose="delegate", default_cwd=default_cwd, owner=owner, ctx=ctx
        )
        spec.session_id = session_id
        budget = _clamp(
            args.get("timeout_s"),
            1.0,
            config.MAX_DELEGATE_BUDGET_S,
            config.DEFAULT_DELEGATE_BUDGET_S,
        )
        info, warnings = _pi_info(spec.pi_path)
        store = store or _store()
        started = time.monotonic()
        deadline = started + budget

        def remaining(floor: float = 1.0) -> float:
            """Time left in the one budget that covers every step."""
            return max(floor, deadline - time.monotonic())

        lane = store.start(
            spec, start_timeout=min(config.QUERY_TIMEOUT_S, remaining())
        )
        settled = False
        aborted = False
        disposition = None
        outcome: dict = {"settled": False, "reason": "error"}
        try:
            generation = lane.begin_run()
            accepted = lane.prompt(prompt, timeout=min(config.PROMPT_TIMEOUT_S, remaining()))
            disposition = (accepted or {}).get("disposition")
            if disposition == "handled":
                # An extension consumed the prompt, so no run will start.
                # Waiting would burn the whole budget for nothing.
                outcome = {
                    "settled": True,
                    "reason": None,
                    "aborted": False,
                    "text": "",
                    "tokens": {},
                    "tokens_run": {},
                    "tool_calls": 0,
                    "tool_calls_run": 0,
                    "stop_reason": "handled",
                    "error_message": None,
                    "dead": False,
                    "dead_reason": None,
                }
            else:
                outcome = lane.wait_run(generation, max(0.0, deadline - time.monotonic()))
            settled = bool(outcome.get("settled"))
            aborted = bool(outcome.get("aborted"))
            if not settled:
                # Leave nothing running behind a timed-out call. Abort first so
                # the session file lands cleanly, then stop the child.
                try:
                    lane.abort(timeout=10)
                except PiLaneError:
                    pass
        finally:
            try:
                store.stop(lane.lane_id)
            except PiLaneError:
                pass
        elapsed = round(time.monotonic() - started, 1)
        provider_failed = outcome.get("stop_reason") == "error" or bool(
            outcome.get("error_message")
        )
        if settled and provider_failed:
            status = "error"
        elif settled and aborted:
            status = "aborted"
        elif settled:
            status = "ok"
        elif outcome.get("dead"):
            status = "error"
        else:
            status = "timeout"
        payload = {
            "status": status,
            "text": outcome.get("text") or "",
            "session_id": session_id,
            "disposition": disposition,
            "stop_reason": outcome.get("stop_reason"),
            "tokens": outcome.get("tokens") or {},
            "tool_calls": outcome.get("tool_calls", 0),
            "exit_reason": "aborted" if aborted else ("settled" if settled else (outcome.get("reason") or "unknown")),
            "duration_s": elapsed,
            "lane_id": lane.lane_id,
            "log_path": lane.log_path,
            "pi": {"version": info.get("version"), "tested": info.get("tested")},
            "warnings": warnings,
        }
        if outcome.get("dead") and outcome.get("dead_reason"):
            payload["code"] = "lane_dead"
            payload["error"] = outcome["dead_reason"]
            payload["fix"] = "Read the lane log, then resume with the same session_id."
        elif status == "error":
            payload["code"] = "provider_error"
            payload["error"] = outcome.get("error_message") or (
                "pi ended the turn with stop reason %r." % (outcome.get("stop_reason"),)
            )
            payload["fix"] = (
                "Check the provider credentials with `pi auth check --provider <name> --json`, "
                f"then resume with session_id={session_id!r}."
            )
        if status == "timeout":
            payload["fix"] = (
                f"The budget of {budget:.0f} s expired. Resume with pi_delegate and "
                f"session_id={session_id!r}, or start a lane with pi_lane for a long run."
            )
        return _dumps(payload)
    except BaseException as exc:  # noqa: BLE001 - a tool must always answer
        payload = _error_payload(exc)
        if session_id:
            # The id is chosen before the child starts, so a fault still hands
            # back the handle that resumes this work.
            payload["session_id"] = session_id
        return _dumps(payload)


# ---------------------------------------------------------------------- pi_lane


def pi_lane(
    args: dict,
    store: LaneStore | None = None,
    default_cwd: str | None = None,
    ctx=None,
    owner: tuple[str, str] = ("", ""),
    share: bool = False,
) -> str:
    try:
        action = _text_arg(args, "action", required=True)
        action = action.strip().lower()
        if action not in LANE_ACTIONS:
            raise BadArgument(
                f"Unknown action {action!r}.",
                fix=f"Use one of: {', '.join(LANE_ACTIONS)}.",
                action=action,
            )
        store = store or _store()
        if action == "start":
            return _dumps(_lane_start(args, store, default_cwd, owner, ctx))
        if action == "status":
            return _dumps(_lane_status(args, store, owner, share))
        lane_id = _text_arg(args, "lane_id", required=True) or ""
        if action == "stop":
            # stop must reach an orphan, and store.get cannot resolve one.
            result = store.stop(lane_id, owner=owner)
            # A child that survived every signal is not a success, even though
            # the call itself returned. Reporting ok here let the caller say
            # "stopped" while the process was still alive.
            stopped = bool(result.get("stopped"))
            payload = {
                "status": "ok" if stopped else "error",
                "lane_id": lane_id,
                **result,
            }
            if not stopped:
                payload["code"] = "stop_failed"
            return _dumps(payload)
        # Reading another session's log is the one cross-session surface the
        # operator can enable. Driving a lane always needs ownership.
        view = None if (share and action == "logs") else owner
        lane = store.get(lane_id, view)
        if action == "send":
            return _dumps(_lane_send(args, lane))
        if action == "wait":
            timeout = _clamp(args.get("timeout_s"), 1.0, 300.0, 60.0)
            outcome = lane.wait_idle(timeout)
            if outcome["settled"]:
                status = "ok"
            elif outcome.get("dead"):
                status = "error"
            else:
                status = "timeout"
            payload = {"status": status, "lane_id": lane.lane_id, **outcome}
            if outcome.get("dead"):
                payload["code"] = "lane_dead"
            return _dumps(payload)
        if action == "logs":
            limit = int(_clamp(args.get("limit"), 1, config.LOG_TAIL_EVENTS, 20))
            recent = list(lane.events)[-limit:]
            payload = {
                "status": "ok",
                "lane_id": lane.lane_id,
                "events": recent,
            }
            if share and not store.is_owned(lane, owner):
                # The operator allowed reading another chat's log, not its file
                # path: the path reaches the whole run, past this limit.
                payload["note"] = (
                    "Another session's lane. Events only: the log path and the "
                    "stderr tail are withheld."
                )
            else:
                payload["log_path"] = lane.log_path
                payload["stderr_tail"] = list(lane.stderr_tail)[-20:]
                payload["dialogs_cancelled"] = list(lane.dialogs)[-10:]
            return _dumps(payload)
        if action == "abort":
            data = lane.abort()
            outcome = lane.wait_idle(10.0)
            return _dumps({
                "status": "ok",
                "lane_id": lane.lane_id,
                "abort_response": data,
                "settled": outcome["settled"],
                "text": outcome["text"],
                "tool_calls": outcome["tool_calls"],
            })
        raise BadArgument(f"Unhandled action {action!r}.", fix="Update the plugin.")
    except BaseException as exc:  # noqa: BLE001
        return _dumps(_error_payload(exc))


def _lane_start(
    args: dict,
    store: LaneStore,
    default_cwd: str | None = None,
    owner: tuple[str, str] = ("", ""),
    ctx=None,
) -> dict:
    spec = _spec_from_args(
        args, purpose="lane", default_cwd=default_cwd, owner=owner, ctx=ctx
    )
    info, warnings = _pi_info(spec.pi_path)
    lane = store.start(spec)
    snapshot = lane.snapshot()
    return {
        "status": "ok",
        "lane_id": lane.lane_id,
        "lane": snapshot,
        "pi": {"version": info.get("version"), "tested": info.get("tested")},
        "warnings": warnings,
        "note": "The lane holds an open pi RPC child. Call pi_lane with "
                "action=send, wait, status, logs, abort or stop.",
    }


def _lane_status(
    args: dict,
    store: LaneStore,
    owner: tuple[str, str] = ("", ""),
    share: bool = False,
) -> dict:
    lane_id = _text_arg(args, "lane_id")
    if lane_id:
        # Under sharing another session's lane is readable but reduced: no cwd,
        # session id, log path or pid. A session id is a resume token, so
        # handing it over would hand over the work, not just the status.
        lane = store.get(lane_id, None if share else owner)
        snap = lane.snapshot()
        if share and not store.is_owned(lane, owner):
            snap = store.reduce_snapshot(snap)
        return {"status": "ok", "lane_id": lane_id, "lane": snap}
    lanes = store.shared_snapshots(owner) if share else store.snapshots(owner)
    return {
        "status": "ok",
        "live": len([lane for lane in lanes if lane["state"] != "dead"]),
        "limits": {
            "conversation": config.MAX_LANES,
            "profile": config.MAX_LANES_TOTAL,
        },
        "lanes": lanes,
        # Orphans carry a cwd and a session id, so they are never shared.
        "orphans": store.orphans(owner),
    }


def _lane_send(args: dict, lane) -> dict:
    message = _text_arg(args, "message", required=True)
    mode = (_text_arg(args, "mode") or "prompt").strip().lower()
    if mode not in SEND_MODES:
        raise BadArgument(
            f"Unknown mode {mode!r}.",
            fix=f"Use one of: {', '.join(SEND_MODES)}.",
            mode=mode,
        )
    wait_s = _clamp(args.get("wait_s"), 0.0, 300.0, 0.0)
    if lane.dead:
        raise LaneDead(
            f"Lane {lane.lane_id} is dead: {lane.dead_reason or 'the child exited.'}",
            fix="Start a new lane, or resume the work with pi_delegate and this session id.",
            lane=lane.lane_id,
        )
    if mode == "prompt" and lane.is_running():
        raise BadArgument(
            "The lane is mid-run. A second prompt would be rejected.",
            fix="Use mode=steer to correct the run, mode=follow_up to queue work "
                "after it, or action=wait to block until it settles.",
            lane=lane.lane_id,
        )
    if mode != "prompt" and not lane.is_running():
        # pi accepts a steer or follow-up on an idle lane and then never runs
        # it. A silent no-op is worse than a clear refusal.
        raise BadArgument(
            f"Lane {lane.lane_id} is idle. pi queues a {mode} for a run that never starts.",
            fix="Use mode=prompt to start a run on an idle lane.",
            lane=lane.lane_id,
        )
    if not lane.run_lock.acquire(blocking=False):
        raise BadArgument(
            "Another send is already in flight for this lane.",
            fix="Wait for the run to settle, then call again.",
            lane=lane.lane_id,
        )
    generation: int | None = None
    try:
        if mode == "prompt":
            generation = lane.begin_run()
            data = lane.prompt(message)
        elif mode == "steer":
            # A steer joins the run in flight. Rebasing the counters here would
            # report only the part of the run after the steer.
            data = lane.steer(message)
        else:
            generation = lane.begin_run()
            data = lane.follow_up(message)
    finally:
        lane.run_lock.release()
    handled = isinstance(data, dict) and data.get("disposition") == "handled"
    payload = {
        "status": "ok",
        "lane_id": lane.lane_id,
        "mode": mode,
        "accepted": True,
        "disposition": (data or {}).get("disposition"),
    }
    if wait_s > 0 and handled:
        # An extension consumed the message, so no run starts and no settled
        # event arrives. Waiting would burn the whole budget and then advise a
        # longer wait that can never succeed.
        payload["waited"] = True
        payload["result"] = lane.settle_result(True, "handled")
    elif wait_s > 0:
        # A steer lands in the current run; a prompt or follow-up starts a new
        # one, so waiting for "idle" would return the previous answer.
        outcome = (
            lane.wait_idle(wait_s) if mode == "steer" else lane.wait_run(generation, wait_s)
        )
        payload["waited"] = True
        payload["result"] = outcome
        if not outcome.get("settled"):
            payload["status"] = "timeout"
            payload["fix"] = "Call pi_lane action=wait with a longer timeout, or action=status."
    else:
        payload["waited"] = False
        payload["note"] = (
            "The message is accepted, not finished. Call action=wait or action=status."
        )
    return payload


# ------------------------------------------------------------------ registration


DELEGATE_SCHEMA = {
    "name": "pi_delegate",
    "description": (
        "Run one coding task with the pi agent and return its final text. Synchronous. "
        "Starts a fresh pi session, or continues a named one when session_id is given, "
        "and blocks until pi settles or the budget expires. The session id is chosen "
        "before the child starts and comes back in the result, in a fault that "
        "follows, and on a timeout, so the work can be resumed. Use pi_lane "
        "instead when you need a long-lived child, live status, or mid-run steering. "
        "A lane is one live pi process, not a chat."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": "The task for pi. Include the file paths it needs, because "
                               "RPC and print modes reject @file arguments.",
            },
            "cwd": {
                "type": "string",
                "description": "Working directory for the run. Defaults to the current directory.",
            },
            "session_id": {
                "type": "string",
                "description": "Name of an existing pi session to continue. Omit to make a new "
                               "one. A new id is generated and returned when it is omitted.",
            },
            "model": {
                "type": "string",
                "description": "pi model pattern. Accepts provider/id and a :thinking suffix.",
            },
            "provider": {
                "type": "string",
                "description": "Provider to search for the model.",
            },
            "thinking": {
                "type": "string",
                "enum": list(THINKING),
                "description": "Thinking level for the run.",
            },
            "tools": {
                "type": "string",
                "description": "Comma-separated tool allowlist. Plain names replace the whole "
                               f"selection. Default {config.DEFAULT_TOOLS}.",
            },
            "timeout_s": {
                "type": "number",
                "description": f"Budget in seconds. Default {config.DEFAULT_DELEGATE_BUDGET_S:.0f}, "
                               f"maximum {config.MAX_DELEGATE_BUDGET_S:.0f}.",
            },
        },
        "required": ["prompt"],
        "additionalProperties": False,
    },
}


LANE_SCHEMA = {
    "name": "pi_lane",
    "description": (
        "Control a long-lived pi child that speaks the pi RPC protocol over a persistent "
        "subprocess. One action per call: start, send, wait, status, logs, stop, abort. "
        "A lane keeps stdin and stdout open, so it holds a session across agent turns and "
        "you can steer or follow up while it runs. Use pi_delegate for a single blocking task."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": list(LANE_ACTIONS),
                "description": "start a lane, send a message, wait for the run, read status, "
                               "read logs, stop the child, or abort the current run.",
            },
            "lane_id": {
                "type": "string",
                "description": "Target lane. Required for every action except start and status.",
            },
            "message": {
                "type": "string",
                "description": "Text for action=send.",
            },
            "mode": {
                "type": "string",
                "enum": list(SEND_MODES),
                "description": "prompt starts a run, steer corrects a run after its tool calls, "
                               "follow_up queues work for after the agent stops.",
            },
            "wait_s": {
                "type": "number",
                "description": "Seconds to block inside action=send. Zero returns at once. "
                               "Maximum 300.",
            },
            "timeout_s": {
                "type": "number",
                "description": "Seconds to block inside action=wait. Maximum 300.",
            },
            "limit": {
                "type": "integer",
                "description": "How many recent events action=logs returns. Maximum 50.",
            },
            "cwd": {
                "type": "string",
                "description": "Working directory for a new lane.",
            },
            "session_id": {
                "type": "string",
                "description": "Named pi session for a new lane. Omit for an ephemeral session.",
            },
            "model": {"type": "string", "description": "pi model pattern for a new lane."},
            "provider": {"type": "string", "description": "Provider for a new lane."},
            "thinking": {
                "type": "string",
                "enum": list(THINKING),
                "description": "Thinking level for a new lane.",
            },
            "tools": {
                "type": "string",
                "description": "Comma-separated tool allowlist for a new lane.",
            },
        },
        "required": ["action"],
        "additionalProperties": False,
    },
}


def register_tools(ctx) -> None:
    global _STORE, _STORE_KEY
    data_dir = _data_dir(ctx)
    share = _strict_bool(_config(ctx, "share_lanes", False), "share_lanes")
    # The idle timeout is an operator setting. A bad value must not stop the
    # plugin: fall back to the default and say so in the log.
    raw_timeout = _config(ctx, "idle_timeout_min", config.DEFAULT_IDLE_TIMEOUT_MIN)
    if raw_timeout is _UNREADABLE:
        raw_timeout = config.DEFAULT_IDLE_TIMEOUT_MIN
    try:
        idle_minutes = max(0, int(str(raw_timeout)))
    except (TypeError, ValueError):
        logger.warning(
            "hermes-pi-lane: invalid idle_timeout_min %r; using %s",
            raw_timeout,
            config.DEFAULT_IDLE_TIMEOUT_MIN,
        )
        idle_minutes = config.DEFAULT_IDLE_TIMEOUT_MIN
    store = LaneStore(data_dir, idle_timeout_s=idle_minutes * 60)
    with _STORE_LOCK:
        # Only a second registration for the same directory is a reload. A host
        # that serves several profiles must not have them stop each other.
        previous = _STORE if _STORE_KEY == data_dir else None
        _STORE = store
        _STORE_KEY = data_dir
    if previous is not None:
        # A reload must not orphan the lanes the old store owned.
        try:
            previous.stop_all()
        except Exception as exc:  # never block registration on cleanup
            logger.warning("hermes-pi-lane: could not stop the previous store (%s)", exc)

    # Bind the store to these handlers. Reaching for a module global would let
    # the last profile to register hijack every other profile.
    #
    # The identity and the directory are resolved inside each call. The host
    # forwards the calling session to any handler that names these keywords;
    # a value captured here would belong to whichever session loaded the
    # plugin, not to the session making the call.
    def delegate(
        args: dict, conversation_id: str = "", session_id: str = "", **kwargs
    ) -> str:
        return pi_delegate(
            args,
            store=store,
            default_cwd=_session_cwd(ctx),
            ctx=ctx,
            owner=_identity(
                ctx, {"conversation_id": conversation_id, "session_id": session_id}
            ),
        )

    def lane(
        args: dict, conversation_id: str = "", session_id: str = "", **kwargs
    ) -> str:
        return pi_lane(
            args,
            store=store,
            default_cwd=_session_cwd(ctx),
            ctx=ctx,
            owner=_identity(
                ctx, {"conversation_id": conversation_id, "session_id": session_id}
            ),
            share=share,
        )

    ctx.register_tool(
        name="pi_delegate",
        toolset="pi",
        schema=DELEGATE_SCHEMA,
        handler=delegate,
        description=DELEGATE_SCHEMA["description"],
        emoji="\U0001f9f1",
    )
    ctx.register_tool(
        name="pi_lane",
        toolset="pi",
        schema=LANE_SCHEMA,
        handler=lane,
        description=LANE_SCHEMA["description"],
        emoji="\U0001f517",
    )
    unload = getattr(ctx, "on_unload", None)
    if callable(unload):
        def _shutdown() -> None:
            store.stop_all()

        unload(_shutdown)
    skill = Path(__file__).resolve().parent.parent / "skills" / "pi-lane" / "SKILL.md"
    register_skill = getattr(ctx, "register_skill", None)
    if callable(register_skill) and skill.is_file():
        try:
            register_skill(
                name="pi-lane",
                path=str(skill),
                description="Delegate coding to pi: one-shot, resumable, live RPC lane.",
            )
        except Exception as exc:  # a skill fault must not take the tools down
            logger.warning("hermes-pi-lane: could not register the bundled skill (%s)", exc)
