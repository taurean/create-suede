"""The log of a CI run as Tangled's spindles send it: over a WebSocket, each message two values of DAG-CBOR in a row."""
import base64
import http.client
import os
import socket
import struct
import time
import urllib.parse
from typing import Any, BinaryIO, Dict, Iterator, List, Tuple

# A spindle keeps the connection open for as long as the machine of a failed run waits for someone to look at it.
SECONDS = 30
CONTINUED, CLOSE, PING, PONG = 0, 8, 9, 10


class Refused(Exception):
    """The spindle answered, and opened no stream."""

    def __init__(self, status: int, body: bytes):
        super().__init__(status)
        self.status, self.body = status, body


def messages(url: str, headers: Dict[str, str], user_agent: str) -> List[bytes]:
    """Every message until the spindle ends the stream, or those that came in SECONDS. Raises OSError or HTTPException
    when it does not answer."""
    place = urllib.parse.urlsplit(url)
    connection = http.client.HTTPSConnection(place.netloc, timeout=SECONDS)
    try:
        connection.request("GET", "%s?%s" % (place.path, place.query), headers=dict(headers, **{
            "Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13", "User-Agent": user_agent,
            "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode()}))
        answer = connection.getresponse()
        if answer.status != http.client.SWITCHING_PROTOCOLS:
            raise Refused(answer.status, answer.read())
        return list(received(answer.fp, connection.sock))
    finally:
        connection.close()


def received(reading: BinaryIO, connection) -> Iterator[bytes]:
    """The messages that come on `reading`. What a client says goes to `connection`."""
    until, parts = time.monotonic() + SECONDS, []
    while time.monotonic() < until:
        connection.settimeout(max(0.1, until - time.monotonic()))
        try:
            kind, is_last, data = _frame(reading)
        except socket.timeout:
            return
        if kind == CLOSE:
            connection.sendall(_from_client(CLOSE, data[:2]))
            return
        if kind == PING:
            connection.sendall(_from_client(PONG, data))
        elif kind != PONG:
            parts.append(data)
            if is_last:
                yield b"".join(parts)
                parts = []


def _frame(reading: BinaryIO) -> Tuple[int, bool, bytes]:
    first, length = _exactly(reading, 2)
    if length == 126:
        length, = struct.unpack(">H", _exactly(reading, 2))
    elif length == 127:
        length, = struct.unpack(">Q", _exactly(reading, 8))
    return first & 15, bool(first & 128), _exactly(reading, length)


def _exactly(reading: BinaryIO, size: int) -> bytes:
    data = reading.read(size)
    if len(data) < size:
        raise ConnectionError("the stream broke off")
    return data


def _from_client(kind: int, data: bytes) -> bytes:
    """A client's frames are masked. The data of these is never longer than 125 bytes."""
    mask = os.urandom(4)
    return bytes([128 | kind, 128 | len(data)]) + mask + bytes(byte ^ mask[at % 4] for at, byte in enumerate(data))


def decoded(message: bytes) -> List[Any]:
    """The values in a message. Raises ValueError, IndexError or KeyError for what is no DAG-CBOR that a spindle writes."""
    values, at = [], 0
    while at < len(message):
        value, at = _value(message, at)
        values.append(value)
    return values


def _value(data: bytes, at: int) -> Tuple[Any, int]:
    kind, number, at = data[at] >> 5, data[at] & 31, at + 1
    if kind == 7:
        return {20: False, 21: True, 22: None}[number], at
    if number >= 24:
        size = 1 << (number - 24)
        if len(data) < at + size or size > 8:
            raise ValueError("a length that is cut off")
        number, at = int.from_bytes(data[at:at + size], "big"), at + size
    if kind == 0:
        return number, at
    if kind == 1:
        return -1 - number, at
    if kind in (2, 3):
        if len(data) < at + number:
            raise ValueError("a text that is cut off")
        found = data[at:at + number]
        return (found.decode() if kind == 3 else found), at + number
    if kind not in (4, 5):
        raise ValueError("a value of kind %d" % kind)
    values = []
    for _ in range(number * (kind - 3)):
        value, at = _value(data, at)
        values.append(value)
    return (values if kind == 4 else dict(zip(values[::2], values[1::2]))), at
