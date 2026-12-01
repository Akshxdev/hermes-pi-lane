"""Named faults.

Every fault renders to a JSON payload with three fields the caller can act
on: a stable ``code``, a one-sentence ``error``, and a ``fix`` that names
the next command or the next argument. A traceback never reaches a tool
result.
"""

from __future__ import annotations


class PiLaneError(Exception):
    """Base class. Carries a stable code and an actionable fix."""

    code = "pi_lane_error"

    def __init__(self, message: str, *, fix: str = "", **context):
        super().__init__(message)
        self.message = message
        self.fix = fix
        self.context = context

    def payload(self) -> dict:
        out: dict = {"status": "error", "code": self.code, "error": self.message}
        if self.fix:
            out["fix"] = self.fix
        if self.context:
            out["context"] = self.context
        return out


class PiNotFound(PiLaneError):
    code = "pi_not_found"


class PiNotRunnable(PiLaneError):
    code = "pi_not_runnable"


class PiAuthFailed(PiLaneError):
    code = "pi_auth_failed"


class ProtocolError(PiLaneError):
    code = "protocol_error"


class CommandTimeout(PiLaneError):
    code = "command_timeout"


class CommandRejected(PiLaneError):
    code = "command_rejected"


class LaneNotFound(PiLaneError):
    code = "lane_not_found"


class LaneLimitReached(PiLaneError):
    code = "lane_limit_reached"


class LaneBusy(PiLaneError):
    code = "lane_busy"


class LaneDead(PiLaneError):
    code = "lane_dead"


class SessionLocked(PiLaneError):
    code = "session_locked"


class BadArgument(PiLaneError):
    code = "bad_argument"


class DataDirUnavailable(PiLaneError):
    code = "data_dir_unavailable"
