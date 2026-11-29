---
name: pi-lane
description: "Delegate coding to pi: one-shot, resumable, live RPC lane."
version: 0.1.0
author: Akshxdev
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [Coding-Agent, Pi, Delegation, RPC, Lane]
    category: autonomous-ai-agents
---

# Delegate coding work to pi

Use the two tools that this plugin registers. Do not drive `pi` through
`terminal`. The shell cannot match a response to a command, cannot wait for
`agent_settled`, and cannot steer a run.

A person can also type `/pi <task>` to run one task directly. `/pi` with no
task prints the help and the live lanes. Do not call the command yourself: it
is the human's way in, and the tools are your way in.

## Pick the shape

| Situation | Tool |
| --- | --- |
| One bounded task, and you want the answer now | `pi_delegate` |
| Work you will continue in a later call | `pi_delegate` with `session_id` |
| A run that lasts longer than one tool call | `pi_lane` |
| A run you must correct while it works | `pi_lane` and `mode="steer"` |
| A run whose progress you want to watch | `pi_lane` and `action="status"` |

## One task

```
pi_delegate(prompt="The test in tests/test_api.py fails. Fix the cause. Run the test.",
            cwd="/repo")
```

1. Read `status` first. `ok` means the run settled.
2. Read `text`. It is the final assistant text only.
3. Read `tool_calls` and `tokens`. The work is not visible in `text`.
4. If `status` is `timeout`, the session id is still in the result. Call
   `pi_delegate` again with that `session_id`.

Make the prompt carry its own evidence. pi in RPC and print mode rejects `@file`
arguments, so name the paths in the prompt.

## A live lane

```
pi_lane(action="start", cwd="/repo", session_id="feature-a")
pi_lane(action="send", lane_id="<id>", message="Add retry to the client")
pi_lane(action="send", lane_id="<id>", mode="steer", message="Keep the old timeouts.")
pi_lane(action="wait", lane_id="<id>", timeout_s=120)
pi_lane(action="status", lane_id="<id>")
pi_lane(action="stop", lane_id="<id>")
```

Rules:

1. `action="start"` returns in about two seconds. It does not wait for work.
2. A `send` response means accepted, not finished. `disposition` says how pi
   took it.
3. Use `mode="steer"` to correct a run. The correction lands after the current
   tool calls and before the next model call, so the same run uses it.
4. Use `mode="follow_up"` to queue work for after the agent stops.
5. A steer or a follow-up needs a run in flight. On an idle lane, pi takes the
   message and never runs it, so the call is refused. Use `mode="prompt"`.
5. A second `prompt` during a run is refused. That refusal is correct. Use
   `steer`, `follow_up`, or `wait`.
6. Always `stop` a lane when the work is done. A lane holds a pi process and a
   session lock.

## Failures

| Code | What it means | What to do |
| --- | --- | --- |
| `pi_not_found` | pi is not on `PATH`. | Run the install command in `fix`. |
| `pi_not_runnable` | pi exists and cannot print a version. | Run `pi --version` by hand. |
| `command_timeout` | pi did not answer a command. | Read `action="logs"`. Then `action="abort"`. |
| `command_rejected` | pi refused the command. | Read `error`. Check `pi --help`. |
| `bad_argument` | A run is in flight, or an argument failed. | Read `fix`. Use `steer` or `wait`. |
| `lane_dead` | The child exited. | Read the log. Start a new lane. |
| `session_locked` | Another lane owns this session file. | Use that lane, or a new session id. |
| `lane_limit_reached` | Four lanes are open. | Stop one. |

## One lane, one working tree

Two lanes in one git repository fight over the index and the working tree. Give
each lane its own `git worktree`.

```bash
git worktree add ../repo-lane-b -b lane-b
```

## Safety

- pi has no sandbox. It runs with your permissions.
- `trust` is false by default. Set it true only for a repository whose pi
  config you have read.
- Narrow `tools` for review work: `read,grep,find,ls`.
- Do not hand over Hermes-only work. pi has no memory, kanban, cron, or browser
  tools.
