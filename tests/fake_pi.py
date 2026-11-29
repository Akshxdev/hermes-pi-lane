#!/usr/bin/env python3
"""A stand-in for pi.

It speaks the real RPC framing: one JSON object per LF-terminated line on
stdin and stdout, responses that echo the command id, and the
``agent_settled`` completion event. It does not call a model, so the engine
can be tested for timing, framing, steering and failure without a network.

Scenario selection: ``FAKE_PI_SCENARIO``
    echo     immediate reply, no tool call (default)
    tool     one tool call, then a reply
    steer    one tool call that waits for a steer, then replies STEERED_OK
    dialog   asks for a confirm and waits for the client to answer
    crash    exits in the middle of a run
    reject   rejects the prompt command
    badjson  emits one malformed line, then a normal reply
    slow     a reply delayed by FAKE_PI_DELAY seconds
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time

SCENARIO = os.environ.get("FAKE_PI_SCENARIO", "echo")
DELAY = float(os.environ.get("FAKE_PI_DELAY", "0.05"))
STEER_WINDOW = float(os.environ.get("FAKE_PI_STEER_WINDOW", "1.0"))


def out(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def emit(kind: str, **fields) -> None:
    record = {"type": kind}
    record.update(fields)
    out(record)


def respond(command_id, command: str, data=None, success: bool = True, error=None) -> None:
    record = {"type": "response", "command": command, "success": success, "id": command_id}
    if data is not None:
        record["data"] = data
    if error is not None:
        record["error"] = error
    out(record)


def main() -> int:
    if "--version" in sys.argv:
        print("1.7.0")
        return 0

    queue_in: queue.Queue = queue.Queue()

    def read_stdin() -> None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                queue_in.put(json.loads(line))
            except ValueError:
                continue
        queue_in.put(None)  # EOF: the client closed stdin, so shut down

    threading.Thread(target=read_stdin, daemon=True).start()

    streaming = False
    session_id = "fake-session"
    steered: list[str] = []
    aborted = False
    dialog_answered = False

    def state() -> dict:
        return {
            "model": {"id": "fake/model", "provider": "fake"},
            "thinkingLevel": "off",
            "sessionId": session_id,
            "isStreaming": streaming,
        }

    def stats() -> dict:
        return {"userMessages": 1, "toolCalls": 1, "cost": 0, "tokens": {"total": 42}}

    def inline(cmd: dict) -> None:
        nonlocal aborted, dialog_answered
        kind = cmd.get("type")
        cid = cmd.get("id")
        if kind == "get_state":
            respond(cid, kind, state())
        elif kind == "get_session_stats":
            respond(cid, kind, stats())
        elif kind == "steer":
            steered.append(cmd.get("message", ""))
            respond(cid, kind, {"disposition": "steer"})
        elif kind == "follow_up":
            steered.append(cmd.get("message", ""))
            respond(cid, kind, {"disposition": "follow_up"})
        elif kind == "abort":
            aborted = True
            respond(cid, kind, {"disposition": "abort"})
        elif kind == "extension_ui_response":
            dialog_answered = True
        elif isinstance(kind, str) and kind.startswith("silent"):
            return  # never answer, so the client's timeout path can be tested
        else:
            respond(cid, kind, {})

    def pump(seconds: float) -> None:
        end = time.monotonic() + seconds
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            try:
                inline(queue_in.get(timeout=remaining))
            except queue.Empty:
                return

    def run_prompt(cmd: dict) -> None:
        nonlocal streaming, aborted
        cid = cmd.get("id")
        streaming = True
        if SCENARIO == "reject":
            streaming = False
            respond(cid, "prompt", success=False, error="prompt rejected for the test")
            return
        if SCENARIO == "handled":
            streaming = False
            respond(cid, "prompt", {"disposition": "handled"})
            return
        respond(cid, "prompt", {"disposition": "started"})
        emit("agent_start")
        if SCENARIO == "crash":
            os._exit(3)
        if SCENARIO == "provider_error":
            emit("message_end", message={
                "role": "assistant",
                "content": [],
                "stopReason": "error",
                "errorMessage": "401 unauthorized: invalid api key",
            })
            emit("agent_end", messages=1)
            emit("agent_settled", aborted=False)
            streaming = False
            return
        if SCENARIO == "badjson":
            sys.stdout.write("{not json at all\n")
            sys.stdout.flush()
        if SCENARIO == "tool":
            emit("tool_execution_start", toolName="bash", toolCallId="t1")
            emit("tool_execution_end", toolName="bash", toolCallId="t1", isError=False)
        if SCENARIO == "steer":
            emit("tool_execution_start", toolName="bash", toolCallId="t1")
            pump(STEER_WINDOW)
            emit("tool_execution_end", toolName="bash", toolCallId="t1", isError=False)
        if SCENARIO == "dialog":
            emit("extension_ui_request", id="d1", method="confirm",
                 title="Allow this?", message="Proceed?")
            end = time.monotonic() + 2.0
            while not dialog_answered and time.monotonic() < end:
                try:
                    inline(queue_in.get(timeout=max(0.0, end - time.monotonic())))
                except queue.Empty:
                    break
        if SCENARIO == "slow":
            pump(DELAY)
        text = "STEERED_OK" if (SCENARIO == "steer" and steered) else "FAKE_OK"
        if aborted:
            text = "ABORTED"
        emit("message_update", assistantMessageEvent={"type": "text_delta", "delta": text})
        emit("message_end", message={
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
            "usage": {"input": 10, "output": 5, "total": 15, "cost": {"total": 0}},
        })
        emit("agent_end", messages=1)
        emit("agent_settled", aborted=aborted)
        streaming = False
        aborted = False

    while True:
        try:
            cmd = queue_in.get()
        except KeyboardInterrupt:
            return 0
        if cmd is None:
            return 0
        kind = cmd.get("type")
        if kind == "prompt":
            run_prompt(cmd)
        elif kind in ("steer", "follow_up") and not streaming:
            respond(cmd.get("id"), kind, success=False,
                    error=f"{kind} is not valid while idle")
        else:
            inline(cmd)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
