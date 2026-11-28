"""Framing for the pi RPC channel.

One JSON object per line, terminated by LF. The split happens on the byte
``\\n`` only. Node's ``readline`` also splits on U+2028 and U+2029, and both
are legal inside a JSON string, so a text-mode line reader loses data that
this module keeps.
"""

from __future__ import annotations

import json

from . import config


def encode(obj: dict) -> bytes:
    """Serialize one command as a single LF-terminated line."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def decode(line: bytes):
    """Decode one line. Return None when the line is not a JSON object."""
    try:
        value = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return None
    return value if isinstance(value, dict) else None


class LineSplitter:
    """Incremental LF-only splitter over a byte stream.

    A trailing partial line stays buffered. At end of stream, ``finish``
    returns it once and discards it, so a half-written record never reaches
    the parser as data.
    """

    __slots__ = ("_buf", "_overflowed")

    def __init__(self) -> None:
        self._buf = bytearray()
        self._overflowed = False

    def feed(self, chunk: bytes) -> list[bytes]:
        buf = self._buf
        buf += chunk
        if len(buf) > config.MAX_LINE_BYTES:
            # A record this large is a fault. Drop the buffer rather than
            # grow without bound, and report the overflow through finish().
            buf.clear()
            self._overflowed = True
            return []
        out: list[bytes] = []
        start = 0
        while True:
            index = buf.find(b"\n", start)
            if index < 0:
                break
            line = bytes(buf[start:index])
            start = index + 1
            if line.endswith(b"\r"):
                line = line[:-1]
            if line:
                out.append(line)
        if start:
            del buf[:start]
        return out

    def finish(self) -> bytes | None:
        """Return the trailing partial line, if any, then reset."""
        rest = bytes(self._buf)
        self._buf.clear()
        if rest.endswith(b"\r"):
            rest = rest[:-1]
        return rest or None

    @property
    def overflowed(self) -> bool:
        return self._overflowed
