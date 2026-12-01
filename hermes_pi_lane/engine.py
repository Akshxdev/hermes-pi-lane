"""One pi child in RPC mode, with command correlation and settle detection.

Design rules that this file follows, and why:

* Every command carries an id. The response is matched by id, never by
  order, because pi handles commands asynchronously. A missing response
  raises CommandTimeout. The lane never hangs.
* Completion is ``agent_settled``, never ``agent_end``. Retries,
  compaction, steering and follow-ups can all follow ``agent_end``.
* stdout is drained without pause. pi honours backpressure, so a reader
  that stops stalls the child.
* stdout is data only. stderr is kept in a small tail for diagnosis and is
  never parsed.
* Every child starts in its own process group, so a stop also reaches the
  bash children that pi started.
* An extension dialog is cancelled by default. A dialog that is ignored
  stalls the run, and a silent approval would change what the run did.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field

from . import config, protocol
from .errors import (
    CommandRejected,
    CommandTimeout,
    LaneDead,
    ProtocolError,
)

_IS_WINDOWS = os.name == "nt"

# Extension UI records that expect an answer. pi also sends one-way notices
# (notify, setStatus, setWidget, setTitle), which need no response.
DIALOG_METHODS = ("select", "confirm", "input", "editor")

# A lane log holds the full run, so it can hold whatever a tool printed. These
# patterns catch the common token shapes before the record reaches disk. The
# match is deliberately narrow: a false positive costs one redacted string in a
# debug log, and a false negative costs a leaked credential.

# A private key block can span many lines inside one JSON string. A lazy dot
# regex is quadratic: a body that never closes makes the engine retry the scan
# at every BEGIN marker, so an 8 MiB line of markers holds the reader thread
# for hours and the lane stops draining. Two searches per block stay linear.
_PEM_HEAD = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_PEM_END = re.compile(rb"-----END [A-Z ]*PRIVATE KEY-----")

_SECRET_PATTERNS = (
    (re.compile(rb"sk-[A-Za-z0-9_\-]{16,}"), b"[redacted]"),
    (re.compile(rb"ghp_[A-Za-z0-9]{20,}"), b"[redacted]"),
    (re.compile(rb"gho_[A-Za-z0-9]{20,}"), b"[redacted]"),
    (re.compile(rb"github_pat_[A-Za-z0-9_]{20,}"), b"[redacted]"),
    (re.compile(rb"AKIA[0-9A-Z]{16}"), b"[redacted]"),
    (re.compile(rb"AIza[0-9A-Za-z_\-]{35}"), b"[redacted]"),
    (re.compile(rb"xox[baprs]-[0-9A-Za-z\-]{10,}"), b"[redacted]"),
    (re.compile(rb"glpat-[0-9A-Za-z_\-]{20,}"), b"[redacted]"),
    (re.compile(rb"npm_[A-Za-z0-9]{30,}"), b"[redacted]"),
    (re.compile(rb"hf_[A-Za-z0-9]{20,}"), b"[redacted]"),
    (re.compile(rb"gh[usr]_[A-Za-z0-9]{20,}"), b"[redacted]"),
    (re.compile(rb"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), b"[redacted]"),
    # An env dump or a dotenv line: AWS_SECRET_ACCESS_KEY=..., OPENAI_API_KEY="..."
    (
        re.compile(
            rb"(?i)\b[A-Z0-9_]*(?:API_?KEY|ACCESS_KEY|PRIVATE_KEY|SECRET|TOKEN|PASSWORD|CREDENTIALS?)"
            rb"\s*=\s*(?:\"[^\"]{6,}\"|'[^']{6,}'|[^\s\"']{6,})"
        ),
        b"[redacted]",
    ),
    # Credentials in a URL: postgres://user:***@host, and the password-only form.
    (re.compile(rb"(?i)([a-z][a-z0-9+.\-]*://[^/\s:@]*:)[^/\s@]+(@)"), rb"\1[redacted]\2"),
    (re.compile(rb"(?i)(bearer\s+)[A-Za-z0-9._~+/=\-]{16,}"), rb"\1[redacted]"),
    (
        # A JSON or RPC field. The key can carry a prefix (AWS_SECRET_ACCESS_KEY)
        # and a hyphen (x-api-key), and the value can be any string.
        re.compile(
            rb'(?i)("[A-Za-z0-9_\-]*(?:api[_-]?key|access[_-]?key|private[_-]?key|token'
            rb'|secret|passw(?:or)?d|authorization|credentials?)"\s*:\s*")[^"]{8,}(")'
        ),
        rb"\1[redacted]\2",
    ),
)


def _redact_pem(data: bytes) -> bytes:
    """Replace every private key block in one linear pass."""
    out = bytearray()
    pos = 0
    while True:
        head = _PEM_HEAD.search(data, pos)
        if head is None:
            break
        out += data[pos : head.start()]
        out += b"[redacted]"
        end = _PEM_END.search(data, head.end())
        # An unterminated block runs to the end of the record. A lost tail is
        # better than a leaked key.
        pos = end.end() if end is not None else len(data)
    out += data[pos:]
    return bytes(out)


def redact(data: bytes) -> bytes:
    """Replace the common credential shapes in one log line."""
    data = _redact_pem(data)
    for pattern, replacement in _SECRET_PATTERNS:
        data = pattern.sub(replacement, data)
    return data


def _redact_obj(obj):
    """Redact string values inside a parsed record, before serialization.

    A secret inside a nested JSON string is escaped on the wire, so a regex
    over the serialized bytes misses it. Walking the parsed value catches it.
    """
    if isinstance(obj, str):
        return redact(obj.encode("utf-8", "replace")).decode("utf-8", "replace")
    if isinstance(obj, dict):
        return {key: _redact_obj(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_redact_obj(value) for value in obj]
    return obj



def new_lane_id() -> str:
    # The full uuid: a short prefix can collide, and two lanes would then share
    # a log file and a ledger key.
    return "pi-" + uuid.uuid4().hex


def _cap(text: str, limit: int = config.MAX_RETURN_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-limit // 2 :]
    omitted = len(text) - len(head) - len(tail)
    return f"{head}\n\n... [{omitted} characters omitted] ...\n\n{tail}"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _kill_tree(pid: int, sig: int) -> None:
    """Signal the whole process group, or the whole tree on Windows."""
    if _IS_WINDOWS:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
        return
    try:
        os.killpg(os.getpgid(pid), sig)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if _IS_WINDOWS:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        return str(pid) in (result.stdout or "")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@dataclass
class LaneSpec:
    cwd: str
    session_id: str | None = None
    model: str | None = None
    provider: str | None = None
    thinking: str | None = None
    tools: str | None = None
    trust: bool = False
    pi_path: str | None = None
    purpose: str = "lane"
    # The session that started the lane: the conversation id, plus the host's
    # session id as a second handle. Some hosts rotate one of them (and a
    # per-response run id changes every turn), so a lane answers to either.
    owner: str = ""
    owner_session: str = ""
    extra_args: tuple[str, ...] = field(default_factory=tuple)

    def argv(self, pi_path: str) -> list[str]:
        args = [pi_path, "--mode", "rpc"]
        if self.session_id:
            args.extend(["--session-id", self.session_id])
        else:
            args.append("--no-session")
        if self.provider:
            args.extend(["--provider", self.provider])
        if self.model:
            args.extend(["--model", self.model])
        if self.thinking:
            args.extend(["--thinking", self.thinking])
        if self.tools:
            args.extend(["--tools", self.tools])
        args.append("--approve" if self.trust else "--no-approve")
        args.extend(self.extra_args)
        return args


_USAGE_KEYS = {
    "input": ("input", "input_tokens", "inputTokens", "promptTokens", "prompt_tokens"),
    "output": ("output", "output_tokens", "outputTokens", "completionTokens", "completion_tokens"),
    "total": ("total", "total_tokens", "totalTokens"),
    "cache_read": ("cacheRead", "cache_read", "cacheReadTokens"),
    "cost": ("cost", "totalCost", "total_cost"),
}


def _read_int(block: dict, names: tuple[str, ...]) -> int:
    for name in names:
        value = block.get(name)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            return int(value)
    return 0


def _collect_usage(message: dict) -> dict:
    """Pull token counts out of an assistant message, tolerantly."""
    out = {"input": 0, "output": 0, "total": 0, "cache_read": 0, "cost": 0.0}
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return out
    for key, names in _USAGE_KEYS.items():
        if key == "cost":
            raw = None
            for name in names:
                if name in usage:
                    raw = usage[name]
                    break
            if isinstance(raw, dict):
                raw = raw.get("total", raw.get("totalCost"))
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                out["cost"] = float(raw)
            continue
        out[key] = _read_int(usage, names)
    if not out["total"]:
        out["total"] = out["input"] + out["output"]
    return out


def _message_text(message: dict) -> str | None:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts) if parts else None


class Lane:
    """A single long-lived pi RPC child."""

    def __init__(self, lane_id: str, spec: LaneSpec, log_path: str | None = None):
        self.lane_id = lane_id
        self.spec = spec
        self.log_path = log_path

        self.proc: subprocess.Popen | None = None
        self.pid: int = 0
        self.pgid: int = 0
        self.started_at: str = _now()
        # Wall-clock time of the last sign of life. The store reads this to
        # stop a lane that nobody has used for too long. It is deliberately
        # wall clock, not monotonic: the ledger outlives a process.
        self.last_active: float = time.time()

        self._write_q: queue.Queue = queue.Queue(maxsize=64)
        self._writer: threading.Thread | None = None
        self._cond = threading.Condition()
        self._pending: dict[str, threading.Event] = {}
        self._pending_commands: dict[str, str] = {}
        self._results: dict[str, dict] = {}
        self._pending_lock = threading.Lock()
        # One driver at a time. A parent and its delegated children share one
        # identity, so two concurrent sends could both pass the "is running"
        # check and rebase the counters twice.
        self.run_lock = threading.Lock()
        self._counter = 0
        self._pending_runs = 0

        self._splitter = protocol.LineSplitter()
        self._log = None
        self._reader: threading.Thread | None = None
        self._stderr_reader: threading.Thread | None = None
        self.stderr_tail: deque = deque(maxlen=200)

        # Run tracking.
        self.run_gen = 0
        self.settled_gen = 0
        self.starting = True
        self.dead = False
        self.dead_reason: str | None = None
        self.last_aborted = False
        self.last_stop_reason: str | None = None
        self.last_error_message: str | None = None
        self.tool_calls = 0
        self.last_tool: str | None = None
        self.last_error: str | None = None
        self.tokens = {"input": 0, "output": 0, "total": 0, "cache_read": 0, "cost": 0.0}
        self._text_parts: list[str] = []
        self._text_chars = 0
        self._last_text = ""
        self._base_tokens: dict = {}
        self._base_tool_calls = 0
        self._log_bytes = 0
        self._log_capped = False

        self.events: deque = deque(maxlen=config.EVENT_RING)
        self.dialogs: deque = deque(maxlen=50)
        self.state_info: dict = {}

    # ------------------------------------------------------------------ start

    def start(self, timeout: float = config.QUERY_TIMEOUT_S) -> dict:
        from .capabilities import find_pi

        pi_path = find_pi(self.spec.pi_path)
        argv = self.spec.argv(pi_path)
        if self.log_path:
            try:
                os.makedirs(os.path.dirname(self.log_path), mode=0o700, exist_ok=True)
                # 0600: the log holds the full run, which can include tool output.
                # O_NOFOLLOW refuses a pre-planted symlink; fchmod corrects a
                # wider mode on a file that already exists.
                flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
                descriptor = os.open(self.log_path, flags, 0o600)
                try:
                    os.fchmod(descriptor, 0o600)
                except (AttributeError, OSError):
                    pass
                self._log = os.fdopen(descriptor, "ab", buffering=0)
            except OSError:
                self._log = None
        kwargs: dict = {}
        if _IS_WINDOWS:
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            self.proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self.spec.cwd,
                **kwargs,
            )
        except OSError as exc:
            self._mark_dead(f"Could not start pi: {exc}")
            raise LaneDead(
                f"Could not start pi at {pi_path!r}.",
                fix="Run `pi --version` by hand and check that the working directory exists.",
                cwd=self.spec.cwd,
            ) from exc
        self.pid = self.proc.pid
        # With start_new_session the child is its own group leader, so the
        # group id is the pid and stays valid after the leader is reaped.
        if not _IS_WINDOWS:
            try:
                self.pgid = os.getpgid(self.pid)
            except OSError:
                self.pgid = self.pid
        self._writer = threading.Thread(
            target=self._write_loop, name=f"{self.lane_id}-in", daemon=True
        )
        self._writer.start()
        self._reader = threading.Thread(
            target=self._read_stdout, name=f"{self.lane_id}-out", daemon=True
        )
        self._reader.start()
        self._stderr_reader = threading.Thread(
            target=self._read_stderr, name=f"{self.lane_id}-err", daemon=True
        )
        self._stderr_reader.start()
        try:
            data = self.command({"type": "get_state"}, timeout)
        except Exception:
            self.kill()
            raise
        self.state_info = data if isinstance(data, dict) else {}
        self.starting = False
        return self.state_info

    # --------------------------------------------------------------- plumbing

    def _next_id(self) -> str:
        # Two threads can command one lane at once (a status poll during a
        # prompt). An unsynchronised counter can hand both the same id, and one
        # pending event would overwrite the other.
        with self._pending_lock:
            self._counter += 1
            return f"{self.lane_id}-{self._counter}"

    def _write(self, obj: dict, timeout: float | None = None, wait: bool = True) -> None:
        """Queue one command for the writer thread.

        The write happens off the caller's thread. A child that stops reading
        stdin fills the pipe, and a direct write would then block the caller
        while it held the lock, so an abort could never reach the child.
        """
        payload = protocol.encode(obj)
        done = threading.Event()
        errors: list = []
        try:
            self._write_q.put_nowait((payload, done, errors))
        except queue.Full:
            raise LaneDead(
                f"Lane {self.lane_id} has a full command queue.",
                fix="The pi child stopped reading stdin. Start a new lane.",
                lane=self.lane_id,
            )
        if not wait:
            return
        limit = 30.0 if timeout is None else timeout
        if not done.wait(limit):
            self._mark_dead(f"stdin write blocked for {limit:.0f} s")
            self.kill()
            raise LaneDead(
                f"Lane {self.lane_id} stopped reading commands.",
                fix="The child is stuck or gone. Start a new lane, or resume the session.",
                lane=self.lane_id,
            )
        if errors:
            exc = errors[0]
            self._mark_dead(f"stdin write failed: {exc}")
            raise LaneDead(
                f"Lane {self.lane_id} lost its stdin.",
                fix="The pi child exited. Start a new lane, or resume the session with pi_delegate.",
                lane=self.lane_id,
            ) from exc

    def _write_loop(self) -> None:
        while True:
            item = self._write_q.get()
            if item is None:
                proc = self.proc
                if proc is not None and proc.stdin is not None and not proc.stdin.closed:
                    try:
                        proc.stdin.close()
                    except (OSError, ValueError):
                        pass
                return
            payload, done, errors = item
            try:
                proc = self.proc
                if proc is None or proc.stdin is None or proc.stdin.closed:
                    raise ValueError("stdin is closed")
                proc.stdin.write(payload)
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as exc:
                errors.append(exc)
            finally:
                done.set()

    def command(self, obj: dict, timeout: float = config.QUERY_TIMEOUT_S) -> dict:
        """Send one command and return its response data, matched by id."""
        command_name = str(obj.get("type") or "")
        payload = dict(obj)
        command_id = payload.get("id") or self._next_id()
        payload["id"] = command_id
        event = threading.Event()
        with self._pending_lock:
            if self.dead:
                # A dead child would otherwise cost the caller a full timeout.
                raise LaneDead(
                    f"Lane {self.lane_id} is dead and cannot take {command_name!r}.",
                    fix="Read the lane logs, then start a new lane.",
                    lane=self.lane_id,
                    reason=self.dead_reason,
                )
            self._pending[command_id] = event
            self._pending_commands[command_id] = command_name
            self._results.pop(command_id, None)
        try:
            self._write(payload, timeout=timeout)
            if not event.wait(timeout):
                raise CommandTimeout(
                    f"pi did not answer the {command_name!r} command within {timeout:.0f} s.",
                    fix="Read the lane logs. If the child is stuck, call pi_lane with action=abort.",
                    lane=self.lane_id,
                    command=command_name,
                    timeout_s=timeout,
                )
            with self._pending_lock:
                record = self._results.pop(command_id, None)
        finally:
            with self._pending_lock:
                self._pending.pop(command_id, None)
                self._pending_commands.pop(command_id, None)
                self._results.pop(command_id, None)
        if record is None:
            if self.dead:
                # Without the child's own last words, "died before it answered"
                # hides the real cause: an unknown provider, a bad key, a
                # missing model. stderr is already redacted at capture.
                tail = " ".join(list(self.stderr_tail)[-3:]).strip()
                detail = f" pi said: {tail}" if tail else ""
                raise LaneDead(
                    f"Lane {self.lane_id} died before it answered {command_name!r}.{detail}",
                    fix="If this is a provider or credential fault, run "
                        "`pi auth check --provider <name> --json`. Then start a "
                        "new lane, or resume the session with pi_delegate.",
                    lane=self.lane_id,
                    reason=self.dead_reason,
                )
            raise ProtocolError(
                f"The {command_name!r} command was resolved without a record.",
                fix="This is a plugin fault. Report it with the lane log path.",
                lane=self.lane_id,
            )
        if record.get("success") is False or record.get("error"):
            detail = record.get("error") or "the command reported failure"
            if isinstance(detail, dict):
                detail = detail.get("message") or json.dumps(detail, ensure_ascii=False)
            raise CommandRejected(
                f"pi rejected the {command_name!r} command: {detail}",
                fix="Check the argument against `pi --help`. The run was not started.",
                lane=self.lane_id,
                command=command_name,
            )
        data = record.get("data")
        return data if isinstance(data, dict) else {}

    # ----------------------------------------------------------------- reader

    def _read_stdout(self) -> None:
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        read = getattr(proc.stdout, "read1", None) or proc.stdout.read
        try:
            while True:
                chunk = read(65536)
                if not chunk:
                    break
                for line in self._splitter.feed(chunk):
                    record = protocol.decode(line)
                    if record is None:
                        self._log_raw(line, kind="unparsed")
                        continue
                    try:
                        self._handle(record)
                    except Exception as exc:  # a garbage record must not kill the reader
                        self._log_raw(
                            f"record skipped: {type(exc).__name__}: {exc}".encode(
                                "utf-8", "replace"
                            ),
                            kind="unparsed",
                        )
                if self._splitter.take_overflow():
                    self._record_event(
                        {
                            "type": "lane_output_truncated",
                            "limit_bytes": config.MAX_LINE_BYTES,
                            "note": "One oversized record was discarded. The run continued.",
                        }
                    )
        except (ValueError, OSError) as exc:
            self._mark_dead(f"stdout read failed: {exc}")
        finally:
            tail = self._splitter.finish()
            if tail:
                self._log_raw(tail, kind="partial")
            self._on_eof()

    def _read_stderr(self) -> None:
        proc = self.proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                # A bounded read keeps one LF-free line from growing in memory.
                raw = proc.stderr.readline(8192)
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line:
                    line = line[: config.STDERR_LINE_CHARS]
                    # stderr can carry a token from a failing command.
                    self.stderr_tail.append(
                        redact(line.encode("utf-8", "replace")).decode("utf-8", "replace")
                    )
        except (ValueError, OSError):
            pass

    def _on_eof(self) -> None:
        code = None
        if self.proc is not None:
            try:
                code = self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                code = None
        reason = f"pi exited with code {code}." if code is not None else "pi closed stdout."
        with self._cond:
            if not self.dead:
                self.dead = True
                self.dead_reason = reason
            self._pending_runs = 0
            self._cond.notify_all()
        with self._pending_lock:
            for event in self._pending.values():
                event.set()
        # Let the writer thread finish and close the log. The pipes are closed
        # by stop(), after the threads are joined: closing a stream that
        # another thread is blocked in deadlocks on its buffer lock.
        try:
            self._write_q.put_nowait(None)
        except queue.Full:
            pass
        self.close_log()

    def _handle(self, record: dict) -> None:
        kind = record.get("type")
        if kind == "response":
            self._resolve(record)
            return
        if kind == "extension_ui_request":
            self._answer_dialog(record)
            return
        self._record_event(record)

    def _resolve(self, record: dict) -> None:
        command_id = record.get("id")
        if not isinstance(command_id, str):
            command_id = None
        with self._pending_lock:
            event = self._pending.get(command_id) if command_id else None
            if event is None:
                # A build may omit the id. Match by command name when the
                # answer is unambiguous; otherwise drop it.
                command = record.get("command")
                candidates = [
                    key
                    for key, name in self._pending_commands.items()
                    if name == command
                ]
                if len(candidates) == 1:
                    command_id = candidates[0]
                    event = self._pending.get(command_id)
            if event is None or command_id is None:
                return
            self._results[command_id] = record
        event.set()

    def _answer_dialog(self, record: dict) -> None:
        dialog_id = record.get("id")
        method = record.get("method") or record.get("kind") or "unknown"
        if method not in DIALOG_METHODS:
            # pi also sends one-way notices (notify, setStatus, setWidget).
            # They need no answer and must not count as cancelled dialogs.
            self._record_event({"type": "lane_ui_notice", "method": method})
            return
        with self._cond:
            self.dialogs.append({"at": _now(), "method": method, "id": dialog_id})
            self._cond.notify_all()
        try:
            self._write(
                {
                    "type": "extension_ui_response",
                    "id": dialog_id,
                    "cancelled": True,
                },
                wait=False,
            )
        except LaneDead:
            return
        self._record_event(
            {
                "type": "lane_dialog_cancelled",
                "method": method,
                "note": "RPC mode has no user surface here, so the dialog was cancelled.",
            }
        )

    def _record_event(self, record: dict) -> None:
        # Any event is proof of life, even a dialog that is about to be
        # cancelled. The idle sweep must never stop a lane that is working.
        self.touch()
        kind = record.get("type") or ""
        summary = {"at": _now(), "type": kind}
        with self._cond:
            if kind == "agent_start":
                self.run_gen += 1
                # The run starts here, so the per-run deltas are measured from
                # here. A follow-up queued mid-run then reports its own run,
                # not the tail of the one before it.
                self._base_tokens = dict(self.tokens)
                self._base_tool_calls = self.tool_calls
                self._text_parts = []
                self._text_chars = 0
                self._last_text = ""
                self.last_aborted = False
                self.last_stop_reason = None
                self.last_error_message = None
                self._pending_runs = max(0, self._pending_runs - 1)
            elif kind == "message_update":
                delta = record.get("assistantMessageEvent")
                if isinstance(delta, dict) and delta.get("type") == "text_delta":
                    text = delta.get("delta")
                    if isinstance(text, str):
                        # A child can stream without limit. Keep the fallback
                        # bounded; message_end still supplies the full text.
                        if self._text_chars < config.MAX_BUFFERED_TEXT_CHARS:
                            self._text_parts.append(text)
                            self._text_chars += len(text)
                        summary["delta_chars"] = len(text)
            elif kind == "message_end":
                message = record.get("message")
                if isinstance(message, dict):
                    if message.get("role") == "assistant":
                        authoritative = _message_text(message)
                        if authoritative is not None:
                            self._last_text = authoritative
                        # pi reports a provider failure on the message, not as
                        # a command error. Without this, a 401 reads as ok.
                        stop_reason = message.get("stopReason")
                        if isinstance(stop_reason, str):
                            self.last_stop_reason = stop_reason
                        error_message = message.get("errorMessage")
                        if isinstance(error_message, str) and error_message:
                            # Redact at capture: the same string reaches the
                            # tool result, and that reaches the transcript.
                            self.last_error_message = redact(
                                error_message[:2000].encode("utf-8", "replace")
                            ).decode("utf-8", "replace")
                        usage = _collect_usage(message)
                        for key in self.tokens:
                            self.tokens[key] += usage.get(key, 0)
                        summary["tokens"] = usage.get("total", 0)
                        if stop_reason:
                            summary["stop_reason"] = stop_reason
            elif kind == "tool_execution_start":
                self.tool_calls += 1
                self.last_tool = record.get("toolName") or record.get("name") or "tool"
                summary["tool"] = self.last_tool
            elif kind == "tool_execution_end":
                failed = record.get("isError") or record.get("error")
                if failed:
                    self.last_error = f"tool {record.get('toolName') or 'tool'} failed"
            elif kind == "agent_settled":
                self.settled_gen = max(self.run_gen, self.settled_gen)
                self.last_aborted = bool(record.get("aborted"))
                # Release only the prompt that this settle closes. Zeroing the
                # counter would drop a second admitted prompt on the floor.
                self._pending_runs = max(0, self._pending_runs - 1)
                if self._text_parts and not self._last_text:
                    self._last_text = "".join(self._text_parts)
                summary["aborted"] = self.last_aborted
            self.events.append(summary)
            self._cond.notify_all()
        # Redact the parsed values, not the serialized line: a secret inside a
        # nested JSON string is escaped on the wire, and a regex over the bytes
        # would miss it.
        self._log_raw(protocol.encode(_redact_obj(record))[:-1])

    def _log_raw(self, line: bytes, kind: str = "record") -> None:
        log = self._log
        if log is None or self._log_capped:
            return
        if kind == "record":
            payload = redact(line)
        else:
            # Keep the file valid JSONL even when the child emitted rubbish.
            wrapper = {
                "type": f"lane_{kind}",
                "at": _now(),
                "raw": line.decode("utf-8", "replace")[:4000],
            }
            payload = protocol.encode(_redact_obj(wrapper))[:-1]
        record = payload + b"\n"
        if self._log_bytes + len(record) > config.MAX_LOG_BYTES:
            # A child that loops output must not fill the disk.
            self._log_capped = True
            marker = protocol.encode(
                {"type": "lane_log_truncated", "limit_bytes": config.MAX_LOG_BYTES}
            )[:-1]
            try:
                log.write(marker + b"\n")
            except OSError:
                self._log = None
            return
        self._log_bytes += len(record)
        try:
            log.write(record)
        except OSError:
            self._log = None

    def close_log(self) -> None:
        log = self._log
        self._log = None
        if log is not None:
            try:
                log.close()
            except OSError:
                pass

    def _mark_dead(self, reason: str) -> None:
        with self._cond:
            self.dead = True
            self.dead_reason = reason
            self._pending_runs = 0
            self._cond.notify_all()
        with self._pending_lock:
            for event in self._pending.values():
                event.set()

    # --------------------------------------------------------------- commands

    def prompt(self, message: str, *, behavior: str | None = None,
               timeout: float = config.PROMPT_TIMEOUT_S) -> dict:
        self.touch()
        command: dict = {"type": "prompt", "message": message}
        if behavior:
            command["streamingBehavior"] = behavior
        # Count the prompt before it leaves, so a wait that arrives in the gap
        # before agent_start does not read the lane as idle.
        with self._cond:
            self._pending_runs += 1
            self._cond.notify_all()
        try:
            data = self.command(command, timeout)
        except BaseException:
            with self._cond:
                self._pending_runs = max(0, self._pending_runs - 1)
                self._cond.notify_all()
            raise
        if isinstance(data, dict) and data.get("disposition") == "handled":
            # An extension consumed the prompt, so no run starts and no
            # agent_settled arrives. Without this, the lane looks busy forever.
            with self._cond:
                self._pending_runs = max(0, self._pending_runs - 1)
                self._cond.notify_all()
        return data

    def steer(self, message: str, timeout: float = config.QUERY_TIMEOUT_S) -> dict:
        self.touch()
        return self.command({"type": "steer", "message": message}, timeout)

    def follow_up(self, message: str, timeout: float = config.QUERY_TIMEOUT_S) -> dict:
        self.touch()
        # Same reservation as prompt. Until agent_start arrives the queued run
        # does not exist, and a wait that lands in that gap would read the lane
        # as idle and return the previous answer.
        with self._cond:
            self._pending_runs += 1
            self._cond.notify_all()
        try:
            return self.command({"type": "follow_up", "message": message}, timeout)
        except BaseException:
            with self._cond:
                self._pending_runs = max(0, self._pending_runs - 1)
                self._cond.notify_all()
            raise

    def abort(self, timeout: float = config.ABORT_TIMEOUT_S) -> dict:
        return self.command({"type": "abort"}, timeout)

    def get_state(self, timeout: float = config.QUERY_TIMEOUT_S) -> dict:
        return self.command({"type": "get_state"}, timeout)

    # ---------------------------------------------------------------- waiting

    def begin_run(self) -> int:
        with self._cond:
            self._base_tokens = dict(self.tokens)
            self._base_tool_calls = self.tool_calls
            return self.run_gen

    def wait_run(self, generation: int, timeout: float) -> dict:
        """Wait until a run that started after ``generation`` settles."""
        deadline = time.monotonic() + max(0.0, timeout)
        target: int | None = None
        with self._cond:
            while target is None:
                if self.dead:
                    return self._settle_result(False, "dead")
                if self.run_gen > generation:
                    target = self.run_gen
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self._settle_result(False, "timeout")
                self._cond.wait(min(remaining, 1.0))
            while self.settled_gen < target:
                if self.dead:
                    return self._settle_result(False, "dead")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self._settle_result(False, "timeout")
                self._cond.wait(min(remaining, 1.0))
            return self._settle_result(True, None)

    def _settle_result(self, settled: bool, reason: str | None) -> dict:
        run_tokens = {
            key: self.tokens.get(key, 0) - self._base_tokens.get(key, 0)
            for key in self.tokens
        }
        return {
            "settled": settled,
            "reason": reason,
            "aborted": self.last_aborted,
            "stop_reason": self.last_stop_reason,
            "error_message": self.last_error_message,
            "text": _cap(self._last_text),
            "tokens": dict(self.tokens),
            "tokens_run": run_tokens,
            "tool_calls": self.tool_calls,
            "tool_calls_run": self.tool_calls - self._base_tool_calls,
            "dead": self.dead,
            "dead_reason": self.dead_reason,
        }

    def wait_idle(self, timeout: float) -> dict:
        """Wait until the lane has no run in flight."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cond:
            while self.run_gen > self.settled_gen or self._pending_runs:
                if self.dead:
                    return self._settle_result(False, "dead")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self._settle_result(False, "timeout")
                self._cond.wait(min(remaining, 1.0))
            return self._settle_result(True, None)

    def settle_result(self, settled: bool = True, reason: str | None = None) -> dict:
        """The settle payload for a run that will never start.

        A prompt consumed by an extension is answered without a run, so no
        agent_settled arrives. The caller needs a result shape it can return
        without waiting for one.
        """
        with self._cond:
            return self._settle_result(settled, reason)

    # -------------------------------------------------------------- lifecycle

    def is_running(self) -> bool:
        with self._cond:
            # A dead lane is not running. Reporting it as running made a send
            # say "mid-run" instead of naming the death.
            return not self.dead and (
                self.run_gen > self.settled_gen or self._pending_runs > 0
            )

    def touch(self) -> None:
        """Record activity. The idle sweep reads this value."""
        self.last_active = time.time()

    def snapshot(self) -> dict:
        with self._cond:
            if self.dead:
                state = "dead"
            elif self.starting:
                state = "starting"
            elif self.run_gen > self.settled_gen or self._pending_runs:
                state = "running"
            else:
                state = "idle"
            info_model = (
                self.state_info.get("model") if isinstance(self.state_info, dict) else None
            )
            live_model = info_model.get("id") if isinstance(info_model, dict) else None
            live_provider = info_model.get("provider") if isinstance(info_model, dict) else None
            return {
                "lane_id": self.lane_id,
                "state": state,
                "purpose": self.spec.purpose,
                "pid": self.pid,
                "cwd": self.spec.cwd,
                "session_id": self.spec.session_id,
                "model": self.spec.model or live_model,
                "provider": self.spec.provider or live_provider,
                "thinking": self.spec.thinking,
                "tools": self.spec.tools,
                "trust": self.spec.trust,
                "started_at": self.started_at,
                "last_active_at": int(self.last_active),
                "idle_s": max(0, int(time.time() - self.last_active)),
                "tool_calls": self.tool_calls,
                "last_tool": self.last_tool,
                "last_error": self.last_error,
                "tokens": dict(self.tokens),
                "last_text": _cap(self._last_text),
                "dead_reason": self.dead_reason,
                "log_path": self.log_path,
                "dialogs_cancelled": len(self.dialogs),
            }

    def close_input(self) -> None:
        """Ask the writer thread to close stdin, then let it drain.

        Never close the pipe from another thread: a close() racing a blocked
        write deadlocks on the buffer's internal lock.
        """
        try:
            self._write_q.put_nowait(None)
        except queue.Full:
            proc = self.proc
            if proc is not None and proc.stdin is not None:
                try:
                    proc.stdin.close()
                except (OSError, ValueError):
                    pass

    def terminate(self) -> None:
        if self.proc is None:
            return
        if _IS_WINDOWS:
            _kill_tree(self.pid, 0)
            return
        _kill_tree(self.pid, 15)

    def kill(self) -> None:
        try:
            self._write_q.put_nowait(None)
        except queue.Full:
            pass
        if self.proc is None:
            self.close_log()
            return
        _kill_tree(self.pid, 9)
        self.close_log()

    def _reap_group(self, hard: bool) -> None:
        """Signal the whole process group, including children pi left behind.

        A background child keeps the inherited pipes open, so the reader
        threads never see EOF. Signalling the group is what actually ends it.
        """
        if _IS_WINDOWS or not self.pgid:
            return
        try:
            os.killpg(self.pgid, 0)
        except (ProcessLookupError, PermissionError):
            return
        for sig in ((9,) if hard else (15, 9)):
            try:
                os.killpg(self.pgid, sig)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.2)

    def _join_threads(self) -> None:
        me = threading.current_thread()
        for thread in (self._writer, self._reader, self._stderr_reader):
            if thread is not None and thread is not me and thread.is_alive():
                thread.join(timeout=2.0)

    def close_pipes(self) -> None:
        if self.proc is None:
            return
        for stream in (self.proc.stdout, self.proc.stderr, self.proc.stdin):
            try:
                if stream is not None and not stream.closed:
                    stream.close()
            except (OSError, ValueError):
                pass

    def stop(self, grace: float = config.STOP_GRACE_S) -> dict:
        """Orderly shutdown: close stdin, wait, then clear the process group."""
        if self.proc is None:
            self.close_log()
            return {"stopped": True, "exit_code": None}
        self.close_input()
        forced = False
        killed = False
        code = None
        try:
            code = self.proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            forced = True
            self.terminate()
            try:
                code = self.proc.wait(timeout=config.TERM_GRACE_S)
            except subprocess.TimeoutExpired:
                killed = True
                self.kill()
                try:
                    code = self.proc.wait(timeout=config.TERM_GRACE_S)
                except subprocess.TimeoutExpired:
                    code = None
        # Even when the direct child exited on its own, it may have left a
        # background child that still holds the pipes.
        self._reap_group(forced or killed)
        self._join_threads()
        self.close_pipes()
        self.close_log()
        alive = self.proc.poll() is None
        result = {"stopped": not alive, "exit_code": code, "forced": forced}
        if alive:
            # Every signal was ignored or refused. Saying "stopped" here would
            # let the store drop the only handle to a live child. Marking the
            # lane dead is what releases its slot and its session key; without
            # it the husk keeps counting against the limit and holds a session
            # that can never be resumed.
            self._mark_dead("the child is still alive after every signal")
            result["alive"] = True
            result["pid"] = self.pid
            result["note"] = "The child is still alive after every signal."
        if killed:
            result["killed"] = True
        return result
