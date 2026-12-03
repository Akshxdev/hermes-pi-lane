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
| `trust` | — | — | Removed. Project trust is an operator setting, not a tool argument. |
| `timeout_s` | number | 240 | Budget. Clamped to 1 to 360. |
| `pi_path` | — | — | Not a tool argument. Set `HERMES_PI_LANE_PI`; a supplied `pi_path` is accepted only when it matches that binary. |

### Operator settings

Four settings belong to the person who installs the plugin, not to the model.
They are plugin settings, so they are per profile. Set them from the Desktop
Plugins tab, or with `hermes config set`.

| Setting | Effect |
| :--- | :--- |
| `pi_path` | Absolute path to the pi binary. Leave it empty when pi is on `PATH`. |
| `trust` | `true` passes `--approve` and lets pi load project-local config and extensions. Default is `false`. |
| `share_lanes` | `true` lets another session read the status and the log of a lane. Driving a lane always needs its owner. Default is `false`. |
| `idle_timeout_min` | Stop a lane after this many minutes with no activity. Default is `60`. `0` disables the idle sweep. |

The old `HERMES_PI_LANE_PI` and `HERMES_PI_LANE_TRUST` environment variables
still work and log a deprecation warning. They are process-wide, so they cannot
differ per profile.

A tool call that sets `trust` is refused, and so is a `pi_path` that differs
from the operator's binary. Neither can choose something the operator did not
already choose.

Every lane records the session that started it. `status` lists only your lanes.
Any action on another session's lane answers `lane_not_found`, exactly like a
missing id, so it cannot be used to enumerate.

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
| `pi` | `version`, and `tested` (the pi version this build was tested against). |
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
| `stop` | `lane_id` | Closes stdin, waits, then clears the process group. An orphan is signalled only when its pid still names a pi binary and is outside the plugin's process group. A record that fails that check is cleared without a signal, so it stops holding the session. |
| `abort` | `lane_id` | Stops the current run and waits for idle. |

A `send` with `wait_s` above zero carries the run outcome under `result`:
`text`, `settled`, `stop_reason`, `dead`/`dead_reason`, `tokens`/`tokens_run`
and `tool_calls`/`tool_calls_run`. The `_run` fields are the deltas for that
run; the others are lane-lifetime totals.

Each lane in `status` carries `idle_s`: the seconds since its last activity.
A lane that is running is never idle.

### Lane lifetime

- A lane stops after `idle_timeout_min` minutes with no activity. The sweep
  runs at `start` and at `status`. It adds no background thread.
- A store ends every lane whose owning Hermes process is gone. A lane owned by
  another live Hermes process on the same profile is left alone.
- A lane belongs to the conversation that started it. Another chat cannot see
  it or drive it.

### Arguments

| Argument | Type | Used by | Meaning |
| :--- | :--- | :--- | :--- |
| `action` | enum | all | Required. One of the seven above. |
| `lane_id` | string | all except `start` and `status` | Target lane. |
| `message` | string | `send` | The text to send. |
| `mode` | enum | `send` | `prompt`, `steer` or `follow_up`. Default `prompt`. `steer` and `follow_up` need a run in flight. |
| `wait_s` | number | `send` | Block inside the send for this many seconds. Maximum 300. |
| `timeout_s` | number | `wait` | Block for this many seconds. Maximum 300. |
| `limit` | integer | `logs` | How many recent events. Maximum 50. |
| `cwd` | string | `start` | Working directory. Defaults to the session directory. |
| `session_id` | string | `start` | Named session, or an ephemeral one. |
| `model`, `provider`, `thinking` | string | `start` | Model selection. |
| `tools` | string | `start` | Tool allowlist. |
| `trust` | — | `start` | Removed. Project trust is an operator setting. |
| `pi_path` | — | `start` | Not a tool argument. Set the plugin setting `pi_path`; a supplied `pi_path` is accepted only when it matches that binary. |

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
| Live lanes | 4 per session, 16 per profile | Caps long-lived lanes. A delegation does not count against the per-session cap. |
| Idle lane | 60 minutes, setting | Frees memory and the session file. `0` disables the sweep. |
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
| `provider_error` | pi ended the turn with a provider error. | Read `error`. Check the credentials. |
| `command_rejected` | pi refused the command. | Read `error`. Check `pi --help`. |
| `lane_dead` | The child exited. | Read the log. Start a new lane. |
| `stop_failed` | The child is still alive after every signal. | Read the log, then end the process by hand. |
| `lane_not_found` | No lane with that id. | Call `status`. |
| `lane_limit_reached` | Four lanes are open. | Stop one. |
| `session_locked` | Another lane owns the session file. | Use that lane, or a new id. |
| `bad_argument` | An argument failed validation. | Read `fix`. |
| `protocol_error` | A protocol fault. | Report it with the log path. |
| `internal_error` | An unexpected fault. | Report it with the log path. |

## Logs

A lane writes every RPC record to a JSONL file under the plugin's data
directory (`<data-dir>/logs/`). When the host does not supply a data directory,
that is `$HERMES_HOME/plugin-data/hermes-pi-lane/logs/`. The location is
outside the plugin's install tree, so a plugin update or removal does not erase
the ledger or the logs. The file is created with owner-only permissions. Common token shapes
are replaced before a record reaches the disk, including a value nested inside
JSON text. The log still holds the full run, so treat it as sensitive.

`pi_lane` with `action="logs"` returns the path.

## Recovery after a crash

The plugin writes every lane to a ledger with its pid, its process start time,
the kernel boot id and the process that owns it. The next load checks each
record:

- A record from an earlier boot is cleared. Its pid means nothing now.
- A record whose process is gone is cleared.
- A record whose process is alive and belongs to another live Hermes process is
  left alone. That process owns the lane.
- Every other live record is a crash leftover. The plugin sends SIGTERM, waits
  0.3 s, then sends SIGKILL to its process group. No pipe can drive that lane
  again.

The plugin never adopts an orphan. It has no pipe to that process.

## Version policy

The plugin is tested against pi 1.7.0. A newer 1.x is accepted without a
warning. A different major line gets one warning per process, not a refusal. It refuses only when pi cannot run. A number alone never blocks the plugin.
