"""Limits, defaults and the tested range.

Every number the plugin enforces lives here, so a reader can audit the
behaviour without following code paths.
"""

from __future__ import annotations

# Default tool selection. `--tools` with plain names replaces the whole
# selection, so every wanted tool must be named.
DEFAULT_TOOLS = "read,bash,edit,write"
REVIEW_TOOLS = "read,grep,find,ls"

# A synchronous delegation must finish well below the host tool deadline.
# The host default is 420 s. We stay below it and always return a resumable
# session id, so a host kill still leaves the caller a way forward.
DEFAULT_DELEGATE_BUDGET_S = 240.0
MAX_DELEGATE_BUDGET_S = 360.0

# Command round trips.
PROMPT_TIMEOUT_S = 30.0
QUERY_TIMEOUT_S = 20.0
ABORT_TIMEOUT_S = 90.0
STOP_GRACE_S = 5.0
TERM_GRACE_S = 3.0

# Output caps. The full stream stays on disk.
MAX_RETURN_CHARS = 20_000
EVENT_RING = 500
LOG_TAIL_EVENTS = 50
# Bound what a child can make the host keep: a single stderr line, the
# buffered fallback text, and one lane log.
STDERR_LINE_CHARS = 400
MAX_BUFFERED_TEXT_CHARS = 400_000
MAX_LOG_BYTES = 64 * 1024 * 1024

# Live lane limit, per owning session and across the whole profile. One chat
# must not be able to take every slot, and no number of chats can fork the
# machine to a halt.
MAX_LANES = 4
MAX_LANES_TOTAL = 16

# A lane that sits idle holds memory and its session file. The store stops a
# lane after this long with no activity, and reaps a crashed lane at startup.
# The operator can change the value with the idle_timeout_min setting; zero
# disables the idle sweep.
IDLE_LANE_TIMEOUT_S = 3600.0
DEFAULT_IDLE_TIMEOUT_MIN = 60

# How long a crashed lane gets to exit on SIGTERM during the startup sweep
# before SIGKILL reaches its process group.
ORPHAN_REAP_GRACE_S = 0.3

# The pi version this build was tested against. A different major line gets a
# warning, never a refusal: the RPC protocol is stable inside one major line,
# and pi ships minor releases often. A newer 1.x is accepted without a warning.
TESTED_PI = ("1.7.0",)
TESTED_PI_MAJOR = 1
PI_PROBE_TIMEOUT_S = 15.0

# A protocol line larger than this is treated as a fault, not buffered.
MAX_LINE_BYTES = 8 * 1024 * 1024
