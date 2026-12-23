# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""A fake HLink module behind a fake ``serial.Serial``.

It parses the request bytes itself, so a framing mistake in the client shows up
as no answer, as it would on the wire.
"""

from __future__ import annotations

import binascii
import struct


def frame(cmd: int, flags: int, payload: bytes) -> bytes:
    """Written independently of the client: binascii's CRC, not its own."""
    head = struct.pack("<BBH", cmd, flags, len(payload))
    return b"\xa5\xc3" + head + payload + struct.pack("<H", binascii.crc_hqx(head + payload, 0xFFFF))


def text(s: str, n: int) -> bytes:
    return s.encode().ljust(n, b"\0")


def tensor(dtype: int, dims, scale: float, zp: int) -> bytes:
    dims = list(dims)
    return (struct.pack("<BBH", dtype, len(dims), 0)
            + struct.pack("<6I", *(dims + [0] * (6 - len(dims))))
            + struct.pack("<fi", scale, zp))


class FakeModule:
    """One model, ``beats``: 8 int8 in, 3 out; it answers with the input's first
    three values, so a test decides the result through the input."""

    LABELS = ("N", "S", "V")

    def __init__(self, active="beats"):
        self.active = active
        self.tensor = b""
        self.requests: list[tuple[int, bytes]] = []
        self.pending = 0  # PENDING replies before a result
        self.pushed = 0
        self.events: list[int] = []

    def result(self, run_id: int, raw: bytes, t_ms: int = 0, off: int = 0) -> tuple[int, bytes]:
        vals = [b - 256 if b > 127 else b for b in raw]
        best = vals.index(max(vals))
        page = raw[off : off + 2]  # two bytes a frame, to exercise paging
        head = struct.pack("<HBBBBBB", run_id, 0, 0, best, 90, 0, len(page))
        body = (head + text(self.LABELS[best], 8)
                + struct.pack("<IIQHH", 1000, 250, t_ms, len(raw), off) + page)
        return (0x05 if off + 2 < len(raw) else 0x01), body

    def handle(self, cmd: int, p: bytes) -> tuple[int, bytes]:
        ok, err = 0x01, 0x03
        if cmd == 0x01:
            return ok, p
        if cmd == 0x02:
            return ok, struct.pack("<BBHBBBBHI", 2, 0, 5, 2, 0, 2, 0, 256, 0x0F)
        if cmd == 0x03:
            return ok, (struct.pack("<BBBB", 1, 1, 0 if self.active else 0xFF, 0x0B)
                        + text(self.active, 32)
                        + struct.pack("<BBHHIIIIII", 1, 8, 10, 2, 3, 4, 5, 1000, 2000, 123456))
        if cmd == 0x04:
            return ok, b""
        if cmd == 0x10:  # two models, one per frame
            i = p[0]
            name = ("beats", "other")[i]
            row = text(name, 32) + text("1.0.0", 16) + struct.pack("<IBBH", 5000 + i, i, name == self.active, 0)
            return (0x05 if i == 0 else ok), bytes([2, i, 1, 0]) + row
        if cmd == 0x11:
            if p[32] == 1:
                return ok, bytes([1, 0, 3, 0]) + b"".join(text(x, 8) for x in self.LABELS)
            return ok, (text("beats", 32) + text("1.0.0", 16) + bytes([1, 1, 1, 1])
                        + tensor(1, [1, 8, 1], 0.5, -3) + tensor(1, [1, 3], 0.25, 4)
                        + struct.pack("<III", 125, 187, 0) + struct.pack("<BBH", 1, 1, 94)
                        + text("ecg", 16) + struct.pack("<fB", 0.5, 3))
        if cmd == 0x12:
            self.active = p.rstrip(b"\0").decode()
            return ok, b""
        if cmd == 0x13:
            self.active = ""
            return ok, b""
        if cmd == 0x20:
            off = struct.unpack_from("<H", p, 2)[0]
            self.tensor = self.tensor[:off] + p[4:]
            return ok, struct.pack("<BBHHH", 0, 0, off, len(p) - 4, 8)
        if cmd == 0x21:
            return ok, struct.pack("<BBH", 0, 0, 7)
        if cmd == 0x22:
            if self.pending:
                self.pending -= 1
                return err, b"\x09"
            run_id, off = struct.unpack("<HH", p)
            return self.result(7, self.tensor[:3], off=off)
        if cmd == 0x30:
            n = struct.unpack_from("<H", p, 2)[0]
            self.pushed += n
            return ok, struct.pack("<BBHI", p[0], 0, n, 0)
        if cmd == 0x31:
            self.events.append(struct.unpack_from("<Q", p, 4)[0])
            return ok, b"\0\0\0\0"
        if cmd == 0x32:
            off = struct.unpack("<H", p)[0]
            if not self.events:
                return err, b"\x0a"
            flags, body = self.result(9, b"\x01\x02\x7f", self.events[0], off)
            if not flags & 0x04:
                self.events.pop(0)
            return flags, body
        return err, b"\x01"


class FakeSerial:
    """The part of ``serial.Serial`` the client uses."""

    def __init__(self, module, noise: bytes = b""):
        self.module = module
        self.written = bytearray()
        self._in = bytearray()
        self._out = bytearray(noise)
        self.closed = False

    def write(self, data: bytes) -> int:
        self.written += data
        self._in += data
        while len(self._in) >= 8:
            assert self._in[:2] == b"\xa5\xc3"
            cmd, flags, n = struct.unpack_from("<BBH", self._in, 2)
            if len(self._in) < 8 + n:
                break
            raw = bytes(self._in[: 8 + n])
            del self._in[: 8 + n]
            assert raw == frame(cmd, flags, raw[6 : 6 + n]), "bad request CRC"
            payload = raw[6 : 6 + n]
            self.module.requests.append((cmd, payload))
            reply = self.module.handle(cmd, payload)
            if reply is not None:
                self._out += frame(cmd, *reply)
        return len(data)

    def flush(self):
        pass

    def read(self, n: int = 1) -> bytes:
        out = bytes(self._out[:n])
        del self._out[:n]
        return out

    def close(self):
        self.closed = True
