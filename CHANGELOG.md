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
