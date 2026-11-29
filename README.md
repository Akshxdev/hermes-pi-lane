<p align="center">
  <img src="assets/banner.png" alt="hermes-pi-lane: delegate coding to pi" width="100%">
</p>

<h1 align="center">hermes-pi-lane ☤</h1>

<p align="center">
  <a href="https://github.com/Akshxdev/hermes-pi-lane/releases"><img src="https://img.shields.io/badge/version-0.1.0-FFC531?style=for-the-badge" alt="Version 0.1.0"></a>
  <a href="#requirements"><img src="https://img.shields.io/badge/pi-0.85.1%20to%201.7.0-A8542E?style=for-the-badge" alt="Tested with pi 0.85.1 to 1.7.0"></a>
  <a href="#requirements"><img src="https://img.shields.io/badge/hermes-%E2%89%A50.22.0-8B7A5A?style=for-the-badge" alt="Hermes 0.22.0 or later"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-3D1E0D?style=for-the-badge" alt="MIT license"></a>
</p>

<p align="center">
  A Hermes plugin that runs the <b>pi</b> coding agent as a delegated worker.<br>
  Hermes keeps the plan, the judgement and the budget. pi does the repository work.
</p>

---

## What it does

This plugin gives a Hermes agent two tools. Each tool starts a `pi` process and
returns a result to the agent.

| Tool | Shape | Use it for |
| :--- | :--- | :--- |
| **`pi_delegate`** | One task, one answer. Synchronous. | A bounded job: fix this test, review this diff, add this function. |
| **`pi_lane`** | One long-lived pi child in **RPC mode**, held open across agent turns. | Long work, or work that you must correct while it runs. |

`pi_delegate` starts a fresh session, or continues a named session. It chooses
the session id before it starts the child. The result carries that id. A fault
after that point carries it too, and the timeout path returns it.

`pi_lane` keeps stdin and stdout open. The lane holds a session across agent
turns. Call the tool with one action at a time:

```
start   begin a lane and return its id in about two seconds
send    send a prompt, a steer, or a follow-up
wait    block until the run settles
status  show state, model, tokens, last tool and last text
logs    show recent events and the path of the full event log
abort   stop the current run and wait for idle
stop    shut down in order, then kill the process group after a grace period
```

The live lane is an RPC subprocess. It is not a thread and not an HTTP service.

## Why this exists

Hermes can run a shell command. It cannot hold one child process across agent
turns. It cannot match a response to a command. It cannot steer a run that is in
flight.

`pi` speaks RPC over JSONL. One child process holds one control channel. The
channel reports real completion events.

This plugin turns that protocol into two tools. An agent calls the tools without
a shell. The agent gets a session id on every path, token counts, and a way to
correct a run that is already in flight.

## Install

1. Install the plugin.

   ```bash
   hermes plugins install Akshxdev/hermes-pi-lane
   ```

2. If you work from a local clone, install from the path.

   ```bash
   hermes plugins install /path/to/hermes-pi-lane
   ```

3. Make sure that the install is complete.

   ```bash
   hermes plugins doctor hermes-pi-lane
   ```

The doctor command reports two tools. The tools appear in a new session, not in
the current one.

## Requirements

Make sure that these items are ready before you start:

- Hermes 0.22.0 or later. The plugin uses the documented plugin API only.
- `pi` on `PATH`, or a path in the `pi_path` argument.
- A pi provider with valid credentials.
- Python 3.10 or later. The plugin needs no third-party Python package.

Make sure that the provider answers:

```bash
pi auth check --provider <name> --json
```

### Tested range

| Component | Tested |
| :--- | :--- |
| pi | 0.85.1 to 1.7.0 |
| Hermes | 0.23.4 |

A version outside this range gives a warning. It does not stop the install. The
plugin probes the features that it needs. A fault names the fix.

## Quick start

**One task.** Run the delegate tool.

```
pi_delegate(
  prompt="The test in tests/test_api.py fails. Fix the cause. Run the test.",
  cwd="/repo"
)
```

**Continue the work.** Pass the same session id in a later call.

```
pi_delegate(
  prompt="Now add a test for the 401 path.",
  cwd="/repo",
  session_id="<id from the first call>"
)
```

**A live lane.** Start a lane, then send to it.

```
pi_lane(action="start",  cwd="/repo", session_id="feature-a")
pi_lane(action="send",   lane_id="<id>", message="Add retry to the client")
pi_lane(action="send",   lane_id="<id>", mode="steer",
        message="Keep the existing timeouts.")
pi_lane(action="wait",   lane_id="<id>", timeout_s=120)
pi_lane(action="stop",   lane_id="<id>")
```

A prompt response means accepted. It does not mean finished. Call `wait` or read
`status` to learn when the run settles.

## How it works

One lane is one pi child process. Four parts drive it.

1. **A reader thread** drains stdout without pause. pi applies backpressure, and
   a reader that stops stalls the child.
2. **A writer lock** sends one command at a time on stdin.
3. **A pending map** matches each response to its command id. A missing response
   raises a timeout. The lane never hangs.
4. **A ring buffer** holds the last 500 events in memory. **A log file** holds
   every record on disk, byte for byte.

Completion is `agent_settled`. Do not use `agent_end`. A retry, a compaction, a
steer or a follow-up can follow `agent_end`.

The frame split uses the byte LF only. A text-mode reader also splits on U+2028
and U+2029. Both are legal inside a JSON string.

Read [`docs/design.md`](docs/design.md) for the timeout arithmetic, the locking
rule and the ledger. Read [`docs/protocol.md`](docs/protocol.md) for the RPC
subset.

## Safety

> **CAUTION:** pi has no sandbox. Every pi tool call and every `bash` command
> runs with the permissions of the user who started Hermes.

- **Trust is off by default.** The plugin passes `--no-approve`, so pi ignores
  project-local files. Set `trust: true` for one call, and only after you read
  that repository's pi configuration.
- **The tool list defaults to `read,bash,edit,write`.** Pass a smaller list for
  review work, for example `read,grep,find,ls`.
- **The plugin cancels an extension dialog and logs it.** RPC mode has no user
  surface. A silent approval changes what the run did.
- **Credentials stay out of reach.** The plugin never reads
  `~/.pi/agent/auth.json`. It replaces common token shapes before it writes a
  lane log, and it creates that log with owner-only permissions. The log still
  holds the full run, so treat it as sensitive.
- **A repository can lie to the model.** Prompt injection is an open problem.
  Treat the output as untrusted.
- **For untrusted work, use a container or a dedicated user account.** That
  decision sits outside Hermes and outside pi.

## Limits

| Limit | Value | Reason |
| :--- | :--- | :--- |
| Live lanes | 4 | This limit caps the number of processes and sessions. |
| Writers per session | 1 | Two pi processes on one session file corrupt it. |
| `pi_delegate` budget | 240 s default, 360 s maximum | The budget stays below the Hermes tool deadline of 420 s. |
| Returned text | 20,000 characters | The full stream stays in the log file. |
| `wait` per call | 300 s | Long work belongs in a lane, not in one tool call. |

The plugin refuses a second start on a live `(working directory, session id)`
pair. The refusal names the lane that holds it.

## After a crash

The plugin writes every lane to a ledger with its pid. The next load checks each
pid. A lane whose process is still alive becomes an **orphan**.

The plugin never adopts an orphan. It has no pipe to that process.

```
pi_lane(action="status")     # lists live lanes and orphans
```

## Development

If you change the code, run these commands:

```bash
python -m pytest -q                    # 40 tests, no model call
hermes plugins validate .              # 15 manifest and safety checks
hermes plugins doctor .                # import and registration
```

The test suite drives a fake `pi`. The fake speaks the real framing. A test
makes no model call. The suite covers a steer, a dialog, a crash in the middle
of a run and a malformed line.

## Documentation

| Document | Contents |
| :--- | :--- |
| [`docs/design.md`](docs/design.md) | Why a plugin, the engine rules, the timeouts, the locks, the ledger. |
| [`docs/protocol.md`](docs/protocol.md) | The pi RPC subset, the framing rules, the event map. |
| [`skills/pi-lane/SKILL.md`](skills/pi-lane/SKILL.md) | The bundled skill: choose a shape, steer a run, read a fault code. |
| [`CHANGELOG.md`](CHANGELOG.md) | Release history. |

## License

MIT. The banner uses [Press Start 2P](https://fonts.google.com/specimen/Press+Start+2P)
under the SIL Open Font License. See [`assets/fonts/OFL.txt`](assets/fonts/OFL.txt).
