# Security policy

## What this plugin does with your machine

`hermes-pi-lane` starts the `pi` coding agent as a child process. pi runs with
your user permissions and has no sandbox of its own. It can read and write files
in the working directory and run commands.

The plugin does not make pi safe. It makes pi addressable from Hermes, with a
session, a log and an error code.

## Report a vulnerability

Do not open a public issue for a security problem.

Use the private reporting form on this repository. Include:

- the version from `plugin.yaml`
- the pi version from `pi --version`
- the Hermes version
- the steps to reproduce, and what an attacker gains

You will get an answer within seven days.

## Trust boundaries this plugin tries to hold

- **The agent is not trusted with operator settings.** `pi_path` and `trust` are
  plugin settings, not tool arguments. A tool call that sets `trust` is refused,
  and so is a `pi_path` that differs from the operator's binary. The reason is
  that the agent's context can contain text from the repository under review.
- **A lane belongs to the session that started it.** Every lane records its
  owner. `status` lists only your lanes, and any action on another session's
  lane answers `lane_not_found`, exactly like a missing id. The operator can set
  `share_lanes` to let other sessions read a lane's status and log. Driving a
  lane always needs its owner.
- **The log is private and redacted.** It is created `0600` with `O_NOFOLLOW`,
  and common credential shapes are replaced before a record reaches disk. It
  still holds the full run, so treat it as sensitive.
- **One writer per session.** A lane locks its `(cwd, session_id)` pair, so two
  pi processes cannot write one session file.
- **An orphan is never signalled on a guess.** After a restart, a recorded pid is
  signalled only when `/proc/<pid>/cmdline` still names a pi binary, and never
  when it shares the plugin's process group.

## Known limits

- pi has no sandbox. Use a container or a separate user account for untrusted
  repositories.
- The child inherits the environment of Hermes, because pi needs its provider
  credentials. Anything that pi runs can read those variables.
- Windows is untested.
