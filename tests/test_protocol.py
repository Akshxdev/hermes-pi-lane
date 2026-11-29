"""Framing rules. A fault here corrupts every record that follows."""

from __future__ import annotations

import json


def test_split_on_lf_only(protocol):
    splitter = protocol.LineSplitter()
    lines = splitter.feed(b'{"a":1}\n{"b":2}\n')
    assert [json.loads(line) for line in lines] == [{"a": 1}, {"b": 2}]


def test_one_optional_cr_is_stripped(protocol):
    splitter = protocol.LineSplitter()
    lines = splitter.feed(b'{"a":1}\r\n')
    assert lines == [b'{"a":1}']


def test_u2028_inside_a_string_is_not_a_line_break(protocol):
    payload = json.dumps({"text": "one\u2028two\u2029three"}, ensure_ascii=False).encode()
    splitter = protocol.LineSplitter()
    lines = splitter.feed(payload + b"\n")
    assert len(lines) == 1
    assert json.loads(lines[0])["text"] == "one\u2028two\u2029three"


def test_partial_line_survives_until_finish(protocol):
    splitter = protocol.LineSplitter()
    assert splitter.feed(b'{"a":') == []
    assert splitter.feed(b"1}\n") == [b'{"a":1}']


def test_partial_line_is_discarded_at_eof(protocol):
    splitter = protocol.LineSplitter()
    splitter.feed(b'{"half":')
    assert splitter.finish() == b'{"half":'
    assert splitter.finish() is None


def test_blank_lines_are_skipped(protocol):
    splitter = protocol.LineSplitter()
    assert splitter.feed(b"\n\n") == []


def test_bad_json_decodes_to_none(protocol):
    assert protocol.decode(b"{not json") is None
    assert protocol.decode(b"[1,2]") is None
    assert protocol.decode(b'{"ok":true}') == {"ok": True}


def test_encode_is_one_line_with_a_trailing_lf(protocol):
    data = protocol.encode({"type": "get_state"})
    assert data.endswith(b"\n")
    assert data.count(b"\n") == 1


def test_an_oversized_line_is_discarded_whole(protocol, monkeypatch):
    monkeypatch.setattr(protocol.config, "MAX_LINE_BYTES", 32)
    splitter = protocol.LineSplitter()
    assert splitter.feed(b'{"a":"' + b"x" * 100) == []
    assert splitter.take_overflow() is True
    # The tail of the huge line must not come back as a record of its own.
    out = splitter.feed(b'end"}\n{"b":2}\n')
    assert [json.loads(line) for line in out] == [{"b": 2}]
    assert splitter.take_overflow() is False


def test_overflow_finish_drops_the_partial(protocol, monkeypatch):
    monkeypatch.setattr(protocol.config, "MAX_LINE_BYTES", 16)
    splitter = protocol.LineSplitter()
    splitter.feed(b'{"a":"' + b"y" * 40)
    assert splitter.finish() is None
