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
