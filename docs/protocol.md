# Protocol

This plugin speaks the pi RPC channel. One child process. JSONL on both pipes.

## Start

```bash
pi --mode rpc --session-id work-a --tools read,bash,edit,write --no-approve
pi --mode rpc --no-session --no-approve
```

The working directory is set on the child process, not with `--dir`. One source
of truth for the session binding is enough.

## Framing

- One JSON object per line, terminated by LF.
- Split on the byte LF only. Strip one optional CR.
- Do not split on U+2028 or U+2029. They are legal inside a JSON string, and a
  text-mode line reader loses data on them.
- stdout carries protocol records only. stderr carries diagnostics. The plugin
  keeps the last 200 stderr lines for diagnosis and never parses them as data.
- Read stdout without pause. pi honours backpressure.
- At end of stream, discard a trailing partial line.

## Records

| Direction | Record | Use here |
| --- | --- | --- |
| stdin | `prompt` | Start a run. |
| stdin | `steer` | Correct a run after its current tool calls. |
| stdin | `follow_up` | Queue work for after the agent stops. |
| stdin | `abort` | Stop the run and wait for idle. |
| stdin | `clear_queue` | Drop queued steer and follow-up text. |
| stdin | `get_state` | Model, thinking level, session id, `isStreaming`. |
| stdin | `get_session_stats` | Tokens and cost. |
| stdout | `response` | `{type, command, success, data?, error?, id?}`. |
| stdout | `agent_start` | One low-level run started. |
| stdout | `message_update` | `assistantMessageEvent`; `text_delta` carries text. |
| stdout | `message_end` | `message` is authoritative. Usage lives here. |
| stdout | `tool_execution_start` / `_end` | Tool lifecycle, keyed by `toolCallId`. |
| stdout | `agent_end` | One low-level run ended. Not completion. |
| stdout | `agent_settled` | No automatic work remains. This is completion. |
| both | `extension_ui_request` / `extension_ui_response` | Dialogs. |

## Command ids

Every command carries an id. The matching response repeats it. Command handling
is asynchronous, so the plugin correlates by id and never by order.

A response without an id is matched by command name, but only when exactly one
pending command has that name. Otherwise it is dropped.

## Completion

`agent_settled` is the only completion signal.

`agent_end` closes one low-level run. A retry, a compaction, a queued follow-up
or a steer can still follow it. A caller that stops at `agent_end` reads a
partial answer.

A prompt response means accepted, queued, or handled. It never means finished.
`data.disposition` says which.

## Dialogs

An `extension_ui_request` blocks the run until the client answers. The answer is:

```json
{"type": "extension_ui_response", "id": "<dialog id>", "cancelled": true}
```

The plugin logs every dialog it cancels. RPC mode has no user surface, so this
is the only safe default.

## Files

RPC mode rejects `@file` arguments. A file path goes inside the prompt text.

## Differences from print mode

`pi -p` writes the final text and exits. It carries no event stream, so it has
no token counts, no tool call count and no steering.

The plugin uses RPC mode for both tools. One protocol implementation, one event
model, two lifecycles. The one-shot path closes stdin as soon as the run
settles, so it pays one process start and nothing else.

## Version drift

The plugin is tested against pi 1.7.0. A different version gets a warning, not a
refusal. The protocol is stable across every version tested so far.
