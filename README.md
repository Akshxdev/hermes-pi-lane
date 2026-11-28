# hermes-pi-lane

A Hermes native plugin. It runs the `pi` coding agent as a delegated worker.

Hermes keeps the plan, the judgement and the budget. pi does the repository work.

## The two tools

| Tool | Shape | When to use it |
| --- | --- | --- |
| `pi_delegate` | One task, one answer. Synchronous. | A bounded job: fix this test, review this diff, add this function. |
| `pi_lane` | One long-lived pi child in **RPC mode** over a persistent subprocess. | A long job, or a job you must steer while it runs. |

`pi_delegate` starts a fresh session, or continues a named one. It returns the
session id on every path. If the budget expires, you get the id back and resume
the same work with one more call.

`pi_lane` keeps stdin and stdout open. The lane holds a session across agent
turns. You can send a prompt, steer a run, follow up, read status, read logs,
abort the run, or stop the child. The live lane is an RPC subprocess, not a
thread and not an HTTP service.

## Install

```bash
hermes plugins install Akshxdev/hermes-pi-lane
```

Or from a local clone:

```bash
hermes plugins install /path/to/hermes-pi-lane
```

Then check the plugin:

```bash
hermes plugins doctor hermes-pi-lane
```

## Requirements

- Hermes 0.22.0 or later. The plugin uses the documented plugin API only.
- `pi` on `PATH`, or a path in the `pi_path` argument.
- A working pi provider. Check it with `pi auth check --provider <name> --json`.
- Python 3.10 or later. No third-party Python package is required.

## Tested range

| Component | Tested |
| --- | --- |
| pi | 0.85.1 to 1.7.0 |
| Hermes | 0.23.4 |

A version outside this range gets a warning, not a refusal. The plugin probes
what it needs and reports a fault with a named fix. A number alone never blocks
an install.

## Use

One task:

```
pi_delegate(prompt="The test in tests/test_api.py fails. Fix the cause and run the test.",
            cwd="/repo")
```

Resume that work later:

```
pi_delegate(prompt="Now add a test for the 401 path.", cwd="/repo", session_id="<id from above>")
```

A live lane:

```
pi_lane(action="start", cwd="/repo", session_id="feature-a")
pi_lane(action="send", lane_id="<id>", message="Add retry to the client")
pi_lane(action="send", lane_id="<id>", mode="steer", message="Keep the existing timeouts.")
pi_lane(action="wait", lane_id="<id>", timeout_s=120)
pi_lane(action="status", lane_id="<id>")
pi_lane(action="stop", lane_id="<id>")
```

A prompt response means accepted, not finished. Call `wait` or read `status` to
learn when the run settles.

## Safety

CAUTION: pi has no sandbox. Every pi tool call and every `bash` command runs
with the permissions of the user who started Hermes.

- `trust` is false by default. The plugin passes `--no-approve`, so project-local
  pi files are ignored.
- `tools` defaults to `read,bash,edit,write`. Pass a smaller list for review work,
  for example `read,grep,find,ls`.
- An extension dialog is cancelled by default and logged. RPC mode has no user
  surface, so a silent approval would change what the run did.
- The plugin never reads `~/.pi/agent/auth.json`. It never logs a key or a token.
- A repository can lie to the model. Prompt injection is an open problem. Treat
  the output as untrusted.
- For untrusted work, use a container or a dedicated user account. That decision
  sits outside Hermes and outside pi.

## Limits

- Four live lanes at a time.
- One writer per `(working directory, session id)`. Two pi processes on one
  session file corrupt it, so the second start is refused with the holder named.
- `pi_delegate` budget: 240 s by default, 360 s maximum. This stays below the
  Hermes tool deadline of 420 s.
- Returned text is capped at 20,000 characters. The full event stream is on
  disk. Call `pi_lane action=logs` to find the path.
- Cost can read `0` when the provider publishes no price. Token counts are
  reported as pi gives them.

## After a crash

Every lane is written to a ledger with its pid. On the next load, a lane whose
process is still alive is reported as an orphan. It is never adopted silently,
because the pipes that could drive it are gone. `pi_lane action=status` lists
orphans.

## Prior art

These plugins already put coding agents under Hermes:

- `bmcszk/hermes-pi-delegation` — `pi_launch` and `pi_manage`, a detached client
  plus a file registry.
- `capthvnsen/hermes-conductor` — one captain over many coding agents.
- `chiwangtw/hermes-plugin-call-me-back` — dispatch a job and wake the
  conversation when it stops.

This plugin adds one thing: a live in-process lane with streaming status and
mid-run steering, behind the same two-tool surface as the one-shot path. The
prior art is not less capable. It is a different cut.

## Scope

Not in this version: a dashboard tab, a `hermes pi` command, and catalog entry.
A dashboard tab belongs to the host agent. The catalog pull request comes after
the local build is verified.

## License

MIT.
