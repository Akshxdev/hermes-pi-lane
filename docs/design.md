# Design

## Why a plugin

Hermes can run a shell command. It cannot keep one child alive across agent
turns, match a response to a command, and steer a run. Those three needs decide
the shape: a Hermes native plugin that owns the process.

The Hermes delegation provider is not an option. It routes a task to a model,
a provider or a profile. It cannot start an external runtime.

ACP is not an option either. pi speaks text, JSON and RPC. It has no native ACP
support.

## Two tools

`pi_delegate` runs one task and blocks. `pi_lane` runs a child that stays open.

One combined tool was rejected. A single schema would hold a 360-second
blocking call and a 2-second start call. The caller would pick the wrong shape.

## The engine

One lane is one child process plus four things:

1. A reader thread. It drains stdout without pause, because pi honours
   backpressure and stalls when the reader stops.
2. A writer lock. Commands are serialized on stdin.
3. A pending map. Every command carries an id. The response with that id
   resolves the caller. A response without an id falls back to a command-name
   match, but only when that match is unambiguous. A missing response raises
   `command_timeout`. The lane never hangs.
4. A ring buffer and a log file. The ring holds the last 500 events for
   `action="logs"`. The log holds every record, byte for byte.

Framing splits on the byte LF and strips one optional CR. A text-mode line
reader would also split on U+2028 and U+2029, and both are legal inside a JSON
string.

Completion is `agent_settled`. `agent_end` closes one low-level run only.
Retries, compaction, steering and follow-ups can follow it.

Run generation makes settling unambiguous. `agent_start` increments the
generation. `agent_settled` records the settled generation. A caller takes a
snapshot before it sends a prompt, then waits for a start after that snapshot,
then waits for that generation to settle. A late event from an older run cannot
wake it early.

## Timeout arithmetic

The Hermes tool deadline defaults to 420 seconds. `ctx.register_tool` does not
expose `deadline_floor`, so a plugin cannot raise the deadline for one tool.

So `pi_delegate` uses a budget of 240 seconds and a hard cap of 360 seconds. Both
sit below the default deadline.

A host kill is still possible, for example when an operator lowers the deadline
in `config.yaml`. Two measures keep that safe:

1. The session id is chosen before the child starts. It is in the result, and it
   is in the ledger. A caller that loses the result can still resume.
2. The lane is written to the ledger before the first prompt. The work is never
   invisible.

Long work belongs in a lane. A lane start returns in about two seconds, and
`wait` clamps to 300 seconds per call.

## Locks

pi binds a session to a working directory, and two pi processes on one session
file corrupt it. The store holds one reservation per
`(realpath(cwd), session_id)`. A second start is refused with the holder named.

The lock lives in the plugin process. The ledger covers the case where the
plugin dies: a live pid from an older run is reported as an orphan, never
adopted.

## Process groups

Each child starts with `start_new_session=True` on POSIX, which makes it a
process-group leader. A stop reaches the `bash` children that pi started.
Windows uses `CREATE_NEW_PROCESS_GROUP` plus `taskkill /T /F`.

Shutdown order is: close stdin, wait for the grace period, send SIGTERM to the
group, wait, then SIGKILL. A close of stdin is pi's own orderly shutdown, so it
is always tried first.

## Dialogs

In RPC mode an extension dialog blocks the run until the client answers. A tool
call has no user surface, so the default answer is `cancelled: true`. Every
dialog is logged with a warning. A silent approval would change what the run
did, and an ignored dialog would hang the lane.

## Safety defaults

- `--no-approve` unless the operator enabled trust for the host.
- `tools` defaults to `read,bash,edit,write`.
- The plugin never reads `~/.pi/agent/auth.json`.
- Errors carry a code and a fix, never a traceback.

## Version policy

A version number is a claim, not a fact. The plugin is tested against pi 1.7.0.
A newer 1.x is accepted without a warning, because minor releases keep the RPC
protocol. A different major line gets one warning per process, never a refusal.
It refuses only when pi cannot run. The tested version is recorded as evidence,
not used as a gate.

## What was cut

- A dashboard tab. It belongs to the host agent.
- A `hermes pi` command. The tools cover the need.
- A catalog pull request in the first commit. It comes after the local build is
  verified.
- Capability rows. The registry has no subprocess capability, so spawning pi
  needs no consent row.
