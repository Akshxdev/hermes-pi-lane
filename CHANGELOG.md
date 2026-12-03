# Changelog

## 0.2.3 — 2026-12-03

- The plugin no longer warns on any pi version. pi ships often, and a real
  protocol mismatch already appears as a named `command_rejected` or
  `protocol_error` with pi's own message. `pi.version` remains in every result.
- No other behaviour changes.

## 0.2.2 — 2026-12-03

- A newer pi 1.x no longer produces a warning. Minor releases keep the RPC
  protocol, so the check is on the major line: only a different major version
  warns.
- A version warning is reported once per process, not in every result. The
  version still travels in every result as `pi.version`.

## 0.2.1 — 2026-12-02

- The plugin now requires Hermes 0.22.3 or later. The per-call `cwd` fix calls
  `ctx.session_cwd()`, and that method first appears in 0.22.3. On an older host
  the call has no session directory to read, so the default folder is wrong.
- No behaviour changes.

## 0.2.0 — 2026-12-01

A lane now has a lifetime. The store stops a lane that sits idle, and it ends
the lanes of a Hermes process that is gone.

- New `idle_timeout_min` setting (default 60). A lane with no activity for that
  long is stopped. The sweep runs at `start` and `status`, so it needs no
  background thread.
- At load, the store ends every lane whose owning Hermes process no longer
  runs. A lane kept by another live Hermes process on the same profile is left
  alone.
- One liveness predicate for the cap, the orphan list, the startup sweep and
  `stop`. It uses the pid, the process start time and the kernel boot id, so a
  reused pid is never signalled.
- Ledger entries now record `owner_pid`, `owner_start`, `boot` and
  `last_active_at`.
- `status` reports `idle_s` for each lane.
- Version 0.2.0.

## 0.1.0 — 2026-11-29

First version.

- `pi_delegate`: one-shot and resumable delegation. Chooses the session id
  before the child starts, so a fault or a timeout still returns the handle that
  resumes the work.
- `pi_lane`: a long-lived pi child in RPC mode, with `start`, `send`, `wait`,
  `status`, `logs`, `stop` and `abort`.
- Mid-run steering. A steer sent during a tool call changes the answer of the
  same run.
- Extension dialogs are cancelled by default and logged.
- Lane ledger with pid checks. A lane that outlives the plugin is reported as an
  orphan.
- One writer per `(working directory, session id)`.
- Lane logs are owner-only, and common token shapes are redacted before a record
  reaches the disk.
- Tested against pi 1.7.0 and Hermes 0.23.4.

### Fixed after an external audit

- `trust: "false"` arrived as the string "false", and `bool("false")` is True, so
  the trust guard switched on. Booleans are now read strictly.
- Redaction ran over the serialized line. A secret nested inside a JSON string is
  escaped there, so it reached the disk in clear text. Redaction now walks the
  parsed record.
- A crashed lane kept its `(cwd, session id)` lock until someone called `stop`.
  The lock is released as soon as the holder dies.
- Orphans were dropped from the ledger on the second restart. Both blocks are
  read now, and every pid is checked again.
- A later run could report the previous run's text if it died before
  `message_end`. A new run clears the buffer.
- `wait` on a lane that had never run blocked for the full timeout.
- A command sent to a dead lane waited for its timeout instead of failing at once.
- An oversized line was cut mid-record, and the tail was parsed as a new record.
- The lane log was never closed, so each run leaked a file descriptor.
- `pi_path: "pi"` failed, because the bare name was used as a filesystem path.
- Four open lanes blocked every `pi_delegate` call. The cap is now on lanes only.
- The delegate budget was per step, so the steps could add up past the Hermes
  deadline. One deadline now covers the whole call.
- A plugin reload left the previous store's lanes running.
- Dead code removed: `check_auth`, `clear_queue`, `get_stats`, `drop_orphan`.
- `pyproject.toml` replaced with `pytest.ini`, matching the official plugin
  layout.

### Second audit round

Six independent reviews (four Hermes subagents and two Antigravity models)
found these. Test count is now 63.

- Commands are written by a dedicated thread. A child that stops reading stdin
  blocks a direct write forever, and an abort queued behind it never arrives.
  A blocked write now fails and kills the lane.
- The graceful stop path now clears the whole process group. pi can leave a
  background child holding the pipes, which kept the reader threads alive.
- A prompt that pi accepted but never started left the lane looking busy
  forever. It is released on settle and on death.
- `follow_up` and `steer` with `wait_s` returned the previous run's answer.
  A steer waits for idle. A prompt or follow-up waits for its own run.
- A provider failure is reported as `provider_error`, not `ok` with empty text.
- A prompt that an extension consumed (`disposition: handled`) returns at once
  instead of waiting out the whole budget.
- `stop` reaches an orphan lane. A live orphan also reserves its session, so a
  resume cannot open a second writer on one session file.
- Runtime data moved to `$HERMES_HOME/plugin-data/hermes-pi-lane`, outside the
  install tree that `hermes plugins remove` deletes.
- One-way UI notices are no longer answered or counted as cancelled dialogs.
- Token and tool-call counts report per-run deltas as `tokens_run` and
  `tool_calls_run`.
- Bounds added: stderr lines, buffered text, and a 64 MB log cap.
- A deeply nested JSON record no longer kills the reader thread.
- The log opens with `O_NOFOLLOW` and is `fchmod`-ed to 0600. Lane ids are a
  full UUID.
- `pi_path` must resolve to a pi binary, and `session_id` is restricted to a
  safe character set.
- The local install command in the README used a bare path, which Hermes reads
  as `owner/repo`. It is now a `file://` URL.
- The manifest declares the licence, platforms and tags, and a test asserts the
  version agrees across the manifest, the package, the skill and the changelog.

### Third audit round

Two external models reviewed the merged tree. Six of their findings were
already fixed by the second round. Four were real, and the test count is 67.

- An omitted `cwd` resolved to `os.getcwd()`, which is the Hermes home on the
  gateway and desktop surfaces. pi then ran in the install tree, and a session
  lookup missed the project's own sessions. It now uses `ctx.session_cwd()`.
- Each registration now binds its own store to its handlers. Without this, a
  host that serves several profiles in one process lets the last profile to
  register take over every other profile's tools.
- A dead lane reported `is_running()` as true, so a send called it "mid-run"
  instead of naming the death.
- A steer or follow-up on an idle lane was accepted and silently dropped by pi.
  It is now refused, with a fix that names `prompt`.
- A non-numeric `timeout_s` silently became the default. It is now refused.

### One way in

- A `/pi` command was added and then removed before release. A command handler
  gets the raw text and returns text. It never reaches the model, so it cannot
  pick between one-shot, resume and lane. The command covers only one of the
  three shapes, which makes two doors with unequal power.
- The skill is the single entry point. It covers all three shapes because the
  agent is the router, and the agent is the only part that can judge which one
  fits.
- `pi-coding-agent`, the earlier standalone skill that drove pi through the
  terminal, was deleted. Two skills with the same trigger pointed at different
  mechanisms, and the old one bypassed session locking, steering and the log.

### Security audit before release

Three independent reviews plus a privacy scan, run before the repository went
public. Then a second review round: four reviewers, every finding fixed. 84
tests.

- `pi_path` and `trust` are no longer tool arguments. The version probe used to
  execute any file named `pi` that a tool call named, so prompt-injected text
  from a repository runs its own script before a lane starts. The binary
  and project trust are now environment settings: `HERMES_PI_LANE_PI` and
  `HERMES_PI_LANE_TRUST`. A tool call that sets `trust` is refused, and so is a
  `pi_path` that differs from the operator's binary.
- The redactor now catches private key blocks, `KEY=value` dumps, credentials in
  a URL, Google, Slack, GitLab, npm, Hugging Face and GitHub App tokens, JWTs,
  and OAuth key names such as `access_token` and `client_secret`. Before this,
  15 of 17 tested shapes reached disk in clear text.
- A provider error message is redacted at capture. It used to be redacted in the
  log and verbatim in the tool result.
- A prompt answered `disposition: handled` now releases the lane. It used to
  leave the lane looking busy forever.
- `agent_settled` releases one admitted prompt instead of zeroing the counter,
  so a second admitted prompt is not lost.
- A malformed record no longer kills the reader thread. A deeply nested record
  raised `RecursionError` outside the handler, which left a running child with
  no reader.
- `stop` checks that the child is gone before it reports success, and the store
  keeps a lane that is still alive instead of dropping the only handle to it.
- An orphan is signalled only when `/proc/<pid>/cmdline` still names a pi
  binary, and never when it shares the plugin's process group. The ledger
  outlives a reboot, so a reused pid otherwise receives SIGKILL.
- The ledger is written `0600` in a `0700` directory, with `fsync` before the
  rename.
- An empty `tools` value is refused. It used to fall through to the default
  `read,bash,edit,write`, so a caller trying to restrict tools got the widest
  set.

### Second review round before release

Four reviewers: an end-to-end run on real pi, an adversarial read of the
security changes, a check of every public claim, and a clean install.

- A private key block is redacted in one linear pass. The regex was quadratic:
  128 KiB of markers cost 11 s, so one hostile record could hold the reader
  thread for hours. 1 MiB now costs 1.9 ms.
- The redactor also catches a quoted `KEY="value"`, `AWS_SECRET_ACCESS_KEY`,
  `x-api-key`, a password-only DSN and an uppercase URL scheme.
- An orphan is identified by pid and process start time. A recycled pid no
  longer locks a session for the rest of the uptime, and a pid that cannot be
  proved to be pi is cleared instead of signalled.
- A lane whose child survives every signal is marked dead, so its slot and its
  session key are released.
- `stop` reports `status: error` with `code: stop_failed` when the process is
  still alive.
- A steer no longer rebases the run counters. The deltas measure from
  `agent_start`.
- A follow-up reserves its run, so a `wait` cannot return the previous answer.
- A prompt answered `disposition: handled` returns at once instead of burning
  the wait budget.
- The ledger directory is fsynced after the rename, and the temp name is
  unique.
- User docs name one tested pi version, 1.7.0, and the probe warns on any
  other.
- The README install command passes `--enable`. Without it the plugin installs
  disabled, and the tools never load.

### Catalog review

The first catalog review asked for two changes, both about a gateway that
serves more than one session.

- The default working directory is resolved on every call. It was read once at
  load, so every later session inherited the directory of whichever session
  loaded the plugin.
- A lane records the session that started it. `status` lists only that
  session's lanes, and any action on another session's lane answers
  `lane_not_found`, like a missing id. `share_lanes` lets the operator open a
  lane's status and log to other sessions; driving a lane always needs its
  owner.
- Two caps replace one: 4 lanes per session and 16 per profile, so one chat
  cannot take every slot.
- `pi_path` and `trust` are plugin settings (`config_schema`), not environment
  variables. The old variables still work and log a deprecation warning.
- `_data_dir` no longer guesses at `HERMES_HOME`. A host that supplies no data
  directory gets `data_dir_unavailable`.
