---
name: pi-lane
description: "Delegate coding to pi: one-shot, resumable, live RPC lane."
version: 0.2.2
author: Akshxdev
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [Coding-Agent, Pi, Delegation, RPC, Lane]
    category: autonomous-ai-agents
---

# Delegate coding work to pi

Use the two tools that this plugin registers. Do not drive `pi` through
`terminal`. A shell cannot match a response to a command, cannot wait for
`agent_settled`, and cannot steer a run.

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
4. Read `pi.tested`. A warning means pi is outside the tested 1.x line. It is
   not a fault.
5. If `status` is `timeout`, the session id is still in the result. Call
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
pi_lane(action="logs", lane_id="<id>", limit=20)
pi_lane(action="abort", lane_id="<id>")
pi_lane(action="stop", lane_id="<id>")
```

Rules:

1. `action="start"` returns in about two seconds. It does not wait for work.
2. A `send` response means accepted, not finished. `disposition` says how pi
   took the message.
3. Use `mode="steer"` to correct a run. The correction lands after the current
   tool call and before the next model call, so the same run uses it.
4. Use `mode="follow_up"` to queue work for after the agent stops.
5. A steer or a follow-up needs a run in flight. On an idle lane, pi takes the
   message and never runs it, so the call is refused. Use `mode="prompt"`.
6. A second `prompt` during a run is refused. That refusal is correct. Use
   `steer`, `follow_up`, or `wait`.
7. Always `stop` a lane when the work is done. A lane holds a pi process, a log
   and a session lock.

## Lane lifetime

A lane is not a chat. It is one live pi process.

- A lane belongs to the conversation that started it. Another chat cannot see
  it or drive it. With the `share_lanes` setting on, another chat can read its
  status and its log, and still cannot drive it.
- The profile holds at most 16 lanes. One conversation holds at most 4.
  A delegation does not count toward the 4.
- A lane stops after 60 minutes with no activity. The operator can change this
  with the `idle_timeout_min` setting. `0` disables the limit.
- `status` reports `idle_s` for each lane. Use it to see the time left.
- If a lane is gone after a long pause, start a new one with the same
  `session_id`. The session file is still on disk.
- A stopped lane frees its session lock. A process that dies does not: the next
  Hermes process ends its lanes at startup.

## Failures

| Code | What it means | What to do |
| --- | --- | --- |
| `pi_not_found` | pi is not on `PATH`. | Run the install command in `fix`. |
| `pi_not_runnable` | pi exists and cannot print a version. | Run `pi --version` by hand. |
| `command_timeout` | pi did not answer a command. | Read `action="logs"`. Then `action="abort"`. |
| `command_rejected` | pi refused the command. | Read `error`. Check `pi --help`. |
| `bad_argument` | A run is in flight, or an argument failed. | Read `fix`. Use `steer` or `wait`. |
| `lane_busy` | Another caller drives this lane. | Wait, then retry. |
| `lane_dead` | The child exited. | Read the log. Start a new lane. |
| `lane_not_found` | No lane with this id in this conversation. | Call `action="status"`. Do not retry the id. |
| `session_locked` | Another lane owns this session file. | Use that lane, or a new session id. |
| `lane_limit_reached` | A cap is full. | Read `error`. It names the conversation or the profile. |
| `data_dir_unavailable` | The host gives the plugin no data directory. | Report the problem. Do not retry. |
| `protocol_error` | pi sent a line the plugin cannot read. | Read the log. Report the problem. |

## One lane, one working tree

Two lanes in one git repository fight over the index and the working tree. Give
each lane its own `git worktree`.

```bash
git worktree add ../repo-lane-b -b lane-b
```

## Safety

- pi has no sandbox. It runs with your permissions.
- `trust` is a plugin setting, not an argument. The operator enables it once,
  and only for a repository whose pi config is read.
- The operator also selects the pi binary. The `pi_path` setting holds it.
- Narrow `tools` for review work: `read,grep,find,ls`. The default is
  `read,bash,edit,write`.
- pi loads the user's global extensions. An extension runs inside the pi
  process with the same permissions.
- Do not hand over Hermes-only work. pi has no memory, kanban, cron, or browser
  tools.
