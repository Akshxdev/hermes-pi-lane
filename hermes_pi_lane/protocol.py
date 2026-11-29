"""Framing for the pi RPC channel.

One JSON object per line, terminated by LF. The split happens on the byte
``\\n`` only. Node's ``readline`` also splits on U+2028 and U+2029, and both
are legal inside a JSON string, so a text-mode line reader loses data that
this module keeps.
"""

from __future__ import annotations

import json

from . import config


def encode(obj) -> bytes:
    """Serialize one command as a single LF-terminated line."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def decode(line: bytes):
    """Decode one line. Return None when the line is not a JSON object."""
    try:
        value = json.loads(line)
    except (ValueError, UnicodeDecodeError, RecursionError):
        # RecursionError: a deeply nested record must not kill the reader.
        return None
    return value if isinstance(value, dict) else None


class LineSplitter:
    """Incremental LF-only splitter over a byte stream.

    A trailing partial line stays buffered. At end of stream, ``finish``
    returns it once and discards it, so a half-written record never reaches
    the parser as data.
    """

    __slots__ = ("_buf", "_overflowed", "_discarding")

    def __init__(self) -> None:
        self._buf = bytearray()
        self._overflowed = False
        self._discarding = False

    def feed(self, chunk: bytes) -> list[bytes]:
        data = bytes(self._buf) + chunk
        self._buf.clear()
        out: list[bytes] = []
        start = 0
        while True:
            if self._discarding:
                # Inside an oversized line: skip to its terminator, so the tail
                # of a huge record is never parsed as a record of its own.
                index = data.find(b"\n", start)
                if index < 0:
                    return out
                self._discarding = False
                start = index + 1
                continue
            index = data.find(b"\n", start)
            if index < 0:
                break
            line = data[start:index]
            start = index + 1
            if line.endswith(b"\r"):
                line = line[:-1]
            if line:
                out.append(line)
        tail = data[start:]
        if len(tail) > config.MAX_LINE_BYTES:
            # Start discarding and record the loss. The caller reports it.
            self._discarding = True
            self._overflowed = True
            return out
        self._buf += tail
        return out

    def finish(self) -> bytes | None:
        """Return the trailing partial line, if any, then reset."""
        rest = b"" if self._discarding else bytes(self._buf)
        self._buf.clear()
        self._discarding = False
        if rest.endswith(b"\r"):
            rest = rest[:-1]
        return rest or None

    def take_overflow(self) -> bool:
        """Return the overflow flag once and clear it."""
        seen = self._overflowed
        self._overflowed = False
        return seen

    @property
    def overflowed(self) -> bool:
        return self._overflowed
