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

You ask Hermes for a coding job. Hermes gives the job to pi, and pi works in your
repository.

You do not have to type a command. Ask in your own words, and Hermes chooses
the shape and calls the tool for you.

You can also call pi yourself:

| You type | What happens |
| :--- | :--- |
| `/pi fix the failing test in tests/test_api.py` | pi runs that one task and returns the result. |
| `/pi` | Shows the command help and the live lanes. Nothing runs. |

Both ways reach the same engine. The command is for the times when you want to
start pi yourself, without a model in between.

The plugin registers one skill, `pi-lane`. The skill teaches Hermes which of the
two tools to use, so both shapes come from one place.

## What you can ask for

| You say to Hermes | What happens |
| :--- | :--- |
| "Have pi fix the failing test in `tests/test_api.py`." | pi does the job and returns the result. |
| "Ask pi to finish that tomorrow." | pi continues the same session. The context is kept. |
| "Put pi on the settings migration. Tell me if it drifts." | pi works in a live lane. You can correct it while it runs. |

Three things follow from that:

- **The answer comes back with evidence.** You get the final text, the tool count
  and the token count.
- **A long job does not hold up the chat.** For a live lane, Hermes starts the
  run, then reports status when you ask. `/pi` waits for the task to finish, so
  use a lane when you want to watch the work.
- **You can stop a run that goes off course.** A correction reaches pi before its
  next step, so the work in flight is not lost.

## Install

1. Install the plugin.

   ```bash
   hermes plugins install Akshxdev/hermes-pi-lane
   ```

2. To install from a local clone, use a `file://` URL.

   ```bash
   hermes plugins install "file:///absolute/path/to/hermes-pi-lane"
   ```

   A bare filesystem path is read as `owner/repo`, so it tries GitHub and
   fails. For development, symlink the directory into `$HERMES_HOME/plugins/`
   and enable it instead.

3. Make sure that the install is complete.

   ```bash
   hermes plugins doctor hermes-pi-lane
   ```

The doctor command reports two tools. The tools appear in a new session, not in
the current one. The same session also gains the `/pi` command and the `pi-lane`
skill.

## Requirements

Make sure that these items are ready before you start:

- Hermes 0.22.0 or later.
- `pi` on `PATH`, or a path in the `pi_path` argument.
- A pi provider with valid credentials.
- Python 3.10 or later. The plugin needs no third-party Python package.

Windows has code paths for process groups, but no automated test covers it
yet. Linux and macOS are tested.

Make sure that the provider answers:

```bash
pi auth check --provider <name> --json
```

### Tested range

| Component | Tested |
| :--- | :--- |
| pi | 0.85.1 to 1.7.0 |
| Hermes | 0.23.4 |

A version outside this range gives a warning. It does not stop the install.

## How it works

The plugin starts pi as a child process. Hermes talks to that process over its
own control channel, so a command and its answer stay matched.

For one task, the plugin closes the child when the work is done. For a long job,
it keeps the child open. That open child is the live lane, and it is what lets
you correct a run in flight.

Read [`docs/design.md`](docs/design.md) if you want the details.

## Safety

> **CAUTION:** pi has no sandbox. Every pi tool call and every `bash` command
> runs with the permissions of the user who started Hermes.

- **Trust is off by default.** pi ignores project-local files until you allow
  them for one call.
- **The tool list is short by default.** For review work, ask for a read-only
  list.
- **An approval dialog is cancelled and logged.** RPC mode has no place to ask
  you, so the plugin never approves in silence.
- **A repository can lie to the model.** Treat the output as untrusted.
- **For untrusted work, use a container or a separate user account.**

## Learn more

| Document | Contents |
| :--- | :--- |
| [`docs/tools.md`](docs/tools.md) | Every argument, action, return field, limit and fault code. |
| [`docs/design.md`](docs/design.md) | Why a plugin, the engine rules, the timeouts, the locks, the ledger. |
| [`docs/protocol.md`](docs/protocol.md) | The pi RPC subset, the framing rules, the event map. |
| [`skills/pi-lane/SKILL.md`](skills/pi-lane/SKILL.md) | The bundled skill: which shape to use, how to steer, how to read a fault. |
| [`CHANGELOG.md`](CHANGELOG.md) | Release history. |

## Development

If you change the code, run these commands:

```bash
python -m pytest -q                    # 40 tests, no model call
hermes plugins validate .              # manifest and safety checks
hermes plugins doctor .                # import and registration
```

The test suite drives a fake `pi`. The fake speaks the real framing, so a test
makes no model call. The suite covers a steer, a dialog, a crash in the middle of
a run and a malformed line.

## License

MIT. The banner uses [Press Start 2P](https://fonts.google.com/specimen/Press+Start+2P)
under the SIL Open Font License. See [`assets/fonts/OFL.txt`](assets/fonts/OFL.txt).
