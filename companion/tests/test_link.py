"""The control link's bytes, against the web app's generated code (host/core/src/gen): each vector
is what host/core/src/link.ts sends for the same message."""
from __future__ import annotations

import pytest

from opendj.platform import link as l


def test_messages_match_the_web_apps():
    assert l.hello("rotorlink 0.6.0").hex() == (
        "54010000170000000a15080210021a0f726f746f726c696e6b20302e362e30")
    setting = b"".join(l.f_bytes(2, l.f_str(1, k) + l.f_str(2, v)) for k, v in (("psk", ""), ("ssid", "a b")))
    launch = l.f_str(1, "pcdisplay") + l.f_str(2, "-1") + l.f_varint(3, True) + l.f_varint(4, 30000)
    for req_id, field_no, body, expected in (
        (1, l.R_LAUNCH, launch,
         "540100001b0000001219080112150a097063646973706c617912022d31180120b0ea01"),
        (2, l.R_STREAM_OPEN, l.f_str(1, "pcdisplay") + l.f_varint(2, 77),
         "540100001400000012120802aa020d0a097063646973706c6179104d"),
        (3, l.R_STREAM_CLOSE, l.f_varint(1, 3), "540100000900000012070803b202020803"),
        (4, l.R_BOOT, l.f_varint(1, l.BOOT_MODES["never"]), "54010000080000001206080472020803"),
        (5, l.R_START, b"", "5401000006000000120408056200"),
        (6, l.R_STOP, b"", "5401000006000000120408066a00"),
        (7, l.R_RELOAD, b"", "5401000006000000120408074a00"),
        (8, l.R_GET_CONFIG, l.f_str(1, "network"), "540100000f000000120d080822090a076e6574776f726b"),
        (9, l.R_SET_CONFIG, l.f_str(1, "network") + setting,
         "5401000023000000122108092a1d0a076e6574776f726b12050a0370736b120b0a04737369641203612062"),
    ):
        assert l.request(req_id, field_no, body).hex() == expected, field_no


def test_frames_join_and_what_is_not_one_is_dropped():
    r = l.FrameReader()
    data = l.frame(b"one") + l.frame(b"two", 3)
    assert r.feed(data[:5]) == []
    assert r.feed(data[5:]) == [(0, b"one"), (3, b"two")]
    assert r.feed(b"X" * 20) == [] and r.feed(l.frame(b"after")) == [(0, b"after")]
    with pytest.raises(l.LinkError, match="too long"):
        l.frame(b"x" * (l.PAYLOAD_MAX + 1))


class _Script:
    """A pipe that answers from a list and records what was written."""

    def __init__(self, *reads):
        self.reads, self.sent, self.closed = list(reads), [], False

    def write(self, data, timeout_ms):
        self.sent.append(data)

    def read(self, size, timeout_ms):
        return self.reads.pop(0) if self.reads else b""

    def close(self):
        self.closed = True


def _welcome(protocol=l.PROTOCOL):
    return l.frame(l.f_bytes(1, l.f_varint(1, protocol) + l.f_str(2, "0.5.0")))


def test_an_answer_to_an_earlier_client_is_not_ours():
    old = l.frame(l.f_bytes(2, l.f_varint(1, 1) + l.f_varint(2, 6)))
    ok = l.frame(l.f_bytes(2, l.f_varint(1, 1)))
    link = l.Link(_Script(old + _welcome(), ok))
    link.hello("x")
    assert link.version == "0.5.0"
    link.request(l.R_STOP, b"", "stop", 1)


def test_another_protocol_and_silence_are_errors():
    with pytest.raises(l.ProtocolMismatch, match="update the goggles"):
        l.Link(_Script(_welcome(1))).hello("x")
    with pytest.raises(l.LinkError, match="did not answer"):
        l.Link(_Script()).hello("x", 0.01)


def test_a_stream_gives_what_came_before_it_ended_and_then_says_why():
    opened = l.frame(l.f_bytes(2, l.f_varint(1, 1) + l.f_bytes(20, l.f_varint(1, 3))))
    closed = l.frame(l.f_bytes(3, l.f_bytes(7, l.f_varint(1, 3) + l.f_str(2, "the mod stopped reading"))))
    pipe = _Script(_welcome(), opened + l.frame(b"first", 3), l.frame(b"last", 3) + closed)
    link = l.Link(pipe)
    link.hello("x")
    s = link.open_stream("pcdisplay", 77)
    assert s.read(100, 10) == b"first" and s.read(2, 10) == b"la" and s.read(100, 10) == b"st"
    with pytest.raises(l.LinkError, match="stopped reading"):
        s.read(100, 10)
    with pytest.raises(l.LinkError, match="stopped reading"):
        s.write(b"x", 10)
    link.close()
    assert pipe.closed and len(pipe.sent) == 2, "a stream the goggles ended is not closed again"
