"""The WebSocket that a spindle sends the log of a run over."""
import socket
import struct
import unittest
from unittest import mock

from suede import tangled_stream
from tests.tangled import stand_in

TEXT, LAST = 1, 128


def frame(kind, data=b"", last=True):
    size = bytes([len(data)]) if len(data) < 126 else b"\x7e" + struct.pack(">H", len(data))
    return bytes([kind | (LAST if last else 0)]) + size + data


class ReceivedTest(unittest.TestCase):
    def setUp(self):
        self.spindle, self.ours = socket.socketpair()
        self.addCleanup(self.spindle.close)
        self.addCleanup(self.ours.close)
        self.reading = self.ours.makefile("rb")
        self.addCleanup(self.reading.close)

    def receives(self, *frames):
        self.spindle.sendall(b"".join(frames))
        return list(tangled_stream.received(self.reading, self.ours))

    def said(self):
        """The kind and the data of each frame that went back."""
        data, found = self.spindle.recv(4096), []
        while data:
            size, mask = data[1] & 127, data[2:6]
            self.assertTrue(data[1] & 128, "a client has to mask what it sends")
            found.append((data[0] & 15, bytes(byte ^ mask[at % 4] for at, byte in enumerate(data[6:6 + size]))))
            data = data[6 + size:]
        return found

    def test_messages_of_every_length_come_whole_until_the_spindle_ends_it(self):
        long = b"x" * 300
        self.assertEqual(self.receives(
            frame(2, b"one"), frame(2, long[:200], last=False), frame(tangled_stream.PING, b"still there?"),
            frame(0, long[200:]), frame(8, struct.pack(">H", 1000) + b"done"), frame(2, b"after the end")),
            [b"one", long])
        self.assertEqual(self.said(), [(tangled_stream.PONG, b"still there?"),
                                       (tangled_stream.CLOSE, struct.pack(">H", 1000))])

    def test_a_spindle_that_goes_on_waiting_gives_what_there_is(self):
        with mock.patch.object(tangled_stream, "SECONDS", 0.05):
            self.assertEqual(self.receives(frame(2, b"one")), [b"one"])

    def test_one_that_breaks_off_gives_no_log(self):
        self.spindle.sendall(b"\x82\x09cut")
        self.spindle.close()
        with self.assertRaisesRegex(ConnectionError, "broke off"):
            list(tangled_stream.received(self.reading, self.ours))

    def test_what_a_spindle_writes_is_read_and_what_is_garbled_is_refused(self):
        event = {"kind": "line", "content": "\u2717 1 failed", "exit": -1, "size": 70000}
        self.assertEqual(tangled_stream.decoded(stand_in.cbor({"t": "#log"}) + stand_in.cbor(event) + b"\x83\xf4\xf6\x41x"),
                         [{"t": "#log"}, event, [False, None, b"x"]])
        for garbled in (b"\x62a", b"\x19\x01", b"\xa1\x61a", b"\xfb0", b"\xc1\x00"):
            with self.subTest(garbled), self.assertRaises((ValueError, IndexError, KeyError)):
                tangled_stream.decoded(garbled)


if __name__ == "__main__":
    unittest.main()
