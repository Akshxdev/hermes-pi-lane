# Tool reference

The plugin registers two tools. This page is the exact contract. For when to
use which tool, read [`../skills/pi-lane/SKILL.md`](../skills/pi-lane/SKILL.md).

Both tools return a JSON string. A fault returns an object with `status`,
`code`, `error` and `fix`, and it never returns a traceback.

## `pi_delegate`

One task, one answer. The call blocks until pi settles or the budget expires.

### Arguments

| Argument | Type | Default | Meaning |
| :--- | :--- | :--- | :--- |
| `prompt` | string | required | The task. Name the files inside the text, because pi rejects `@file` arguments in RPC mode. |
| `cwd` | string | the session directory | Working directory for the run. |
| `session_id` | string | generated | Continue a named session, or start one with this name. |
| `model` | string | pi default | Model pattern. Accepts `provider/id` and a `:thinking` suffix. |
| `provider` | string | pi default | Provider to search for the model. |
| `thinking` | enum | pi default | `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`. |
| `tools` | string | `read,bash,edit,write` | Tool allowlist. Plain names replace the whole selection. |
| `trust` | boolean | `false` | `true` passes `--approve`, `false` passes `--no-approve`. |
| `timeout_s` | number | 240 | Budget. Clamped to 1 to 360. |
| `pi_path` | string | `PATH` | Path to the pi executable. |

### Result

| Field | Meaning |
| :--- | :--- |
| `status` | `ok`, `aborted`, `timeout` or `error`. |
| `text` | Final assistant text, capped at 20,000 characters. |
| `session_id` | Always present once the call starts. Resumes the same work. |
| `tokens` | Lane-lifetime totals for `input`, `output`, `total`, `cache_read`, `cost`. |
| `tool_calls` | Lane-lifetime count of tool calls. |
| `exit_reason` | `settled`, `aborted`, `timeout` or `dead`. |
| `duration_s` | Wall time. |
| `lane_id` | The internal lane that ran the task. |
| `log_path` | Full JSONL event log. |
| `pi` | `version` and `tested` range. |
| `warnings` | Version warnings, if any. |

On a timeout the plugin aborts the run, stops the child, and returns the
`session_id` with a `fix` that names the resume call.

## `pi_lane`

One long-lived pi child in RPC mode. One action per call.

### Actions

| Action | Needs | Does |
| :--- | :--- | :--- |
| `start` | — | Starts a lane. Returns in about two seconds. |
| `send` | `lane_id`, `message` | Sends a `prompt`, a `steer` or a `follow_up`. |
| `wait` | `lane_id` | Blocks until the run settles, up to `timeout_s`. |
| `status` | optional `lane_id` | One lane, or every lane plus orphans. |
| `logs` | `lane_id` | Recent events, the log path, the stderr tail, cancelled dialogs. |
| `stop` | `lane_id` | Closes stdin, waits, then clears the process group. An orphan id is killed and cleared. |
| `abort` | `lane_id` | Stops the current run and waits for idle. |

A `send` result carries the same run fields as a delegate result.
`tokens_run` and `tool_calls_run` are the deltas for that run. `tokens` and
`tool_calls` are lane-lifetime totals.

### Arguments

| Argument | Type | Used by | Meaning |
| :--- | :--- | :--- | :--- |
| `action` | enum | all | Required. One of the seven above. |
| `lane_id` | string | all except `start` | Target lane. |
| `message` | string | `send` | The text to send. |
| `mode` | enum | `send` | `prompt`, `steer` or `follow_up`. Default `prompt`. `steer` and `follow_up` need a run in flight. |
| `wait_s` | number | `send` | Block inside the send for this many seconds. Maximum 300. |
| `timeout_s` | number | `wait` | Block for this many seconds. Maximum 300. |
| `limit` | integer | `logs` | How many recent events. Maximum 50. |
| `cwd` | string | `start` | Working directory. Defaults to the session directory. |
| `session_id` | string | `start` | Named session, or an ephemeral one. |
| `model`, `provider`, `thinking` | string | `start` | Model selection. |
| `tools` | string | `start` | Tool allowlist. |
| `trust` | boolean | `start` | Project trust for this run. |
| `pi_path` | string | `start` | Path to the pi executable. |

### Sending rules

- A `send` with `mode="prompt"` is refused while the lane is mid-run. That
  refusal is correct: use `steer`, `follow_up` or `wait`.
- A `steer` lands after the current tool calls and before the next model call.
  The same run uses it.
- A `follow_up` waits until the agent stops.
- A prompt response means accepted. It does not mean finished.

## Limits

| Limit | Value | Reason |
| :--- | :--- | :--- |
| Live lanes | 4 | Caps long-lived lanes. A delegation does not count against this cap. |
| Writers per session | 1 | Two pi processes on one session file corrupt it. |
| Delegate budget | 240 s default, 360 s maximum | Stays below the Hermes tool deadline of 420 s. |
| Returned text | 20,000 characters | The full stream stays in the log. |
| `wait` per call | 300 s | Long work belongs in a lane. |

A second start on a live `(working directory, session id)` pair is refused, and
the refusal names the lane that holds it.

## Fault codes

| Code | Meaning | What to do |
| :--- | :--- | :--- |
| `pi_not_found` | pi is not on `PATH`. | Run the install command in `fix`. |
| `pi_not_runnable` | pi cannot print a version. | Run `pi --version` by hand. |
| `command_timeout` | pi did not answer a command. | Read `logs`, then `abort`. |
| `provider_error` | pi ended the turn with a provider error. | Read `error_message`. Check the credentials. |
| `command_rejected` | pi refused the command. | Read `error`. Check `pi --help`. |
| `lane_dead` | The child exited. | Read the log. Start a new lane. |
| `lane_not_found` | No lane with that id. | Call `status`. |
| `lane_limit_reached` | Four lanes are open. | Stop one. |
| `session_locked` | Another lane owns the session file. | Use that lane, or a new id. |
| `bad_argument` | An argument failed validation. | Read `fix`. |
| `protocol_error` | A protocol fault. | Report it with the log path. |
| `internal_error` | An unexpected fault. | Report it with the log path. |

## Slash command

The plugin registers one in-session command, `/pi`.

| Input | Result |
| :--- | :--- |
| `/pi <task>` | Runs one task through `pi_delegate` and returns the text, the time and the session id. |
| `/pi` | Prints the help and the live lanes. It starts nothing. |

`/pi` blocks until the task settles, because a command has no place to report
later. For a run you must watch or correct, use `pi_lane` instead. The command
and the tools share one store, so a lane started by the tool appears in `/pi`
and the other way round.

The command is registered only when the host provides `register_command`. On a
host without it, the plugin still loads and the two tools still work.

## Logs

A lane writes every RPC record to a JSONL file under
`$HERMES_HOME/plugin-data/hermes-pi-lane/logs/`. The location is outside the
plugin's install tree, so a plugin update or removal does not erase the ledger
or the logs. The file is created with owner-only permissions. Common token shapes
are replaced before a record reaches the disk, including a value nested inside
JSON text. The log still holds the full run, so treat it as sensitive.

`pi_lane` with `action="logs"` returns the path.

## Recovery after a crash

The plugin writes every lane to a ledger with its pid. The next load checks each
pid. A lane whose process is still alive becomes an **orphan**.

The plugin never adopts an orphan. It has no pipe to that process. Call `status`
to list orphans.

## Version policy

The plugin reads the pi version and warns when it is outside the tested range.
It refuses only when pi cannot run. A number alone never blocks the plugin.
