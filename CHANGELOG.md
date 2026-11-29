# Changelog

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
- Tested against pi 0.85.1 to 1.7.0 and Hermes 0.23.4.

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
