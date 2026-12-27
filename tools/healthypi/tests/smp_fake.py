# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Fake SMP devices at the *byte* level, under a real ``SMPClient``.

Each device is given a request's (op, group, command, CBOR map) and returns a
CBOR map. Everything above that -- request encoding, and which of the success,
v1-error and v2-error classes a reply parses as -- is the real client's, which
is the point: whether a reply reads as an error is exactly what telling two
devices apart depends on.
"""

from __future__ import annotations

import cbor2
from smp.header import OP, Flag, Header, Version
from smpclient import SMPClient

from healthypi.transport.serial_smp import Connection

ENOTSUP = 8
READ, WRITE = int(OP.READ), int(OP.WRITE)


class Silence(Exception):
    """Raised by a fake device to leave a request unanswered."""


class FakeSMPDevice:
    """Answers nothing but ENOTSUP, as MCUmgr does for a group it lacks."""

    max_unencoded_size = 256

    def __init__(self):
        self.log: list[tuple[int, int, int, dict]] = []

    def handle(self, op: int, group: int, cmd: int, body: dict) -> dict:
        return {"rc": ENOTSUP}

    # -- SMPTransport, as far as SMPClient uses it --
    async def connect(self, address, timeout_s):
        pass

    async def disconnect(self):
        pass

    def initialize(self, size):
        pass

    async def send_and_receive(self, data: bytes) -> bytes:
        hdr = Header.loads(data[: Header.SIZE])
        body = cbor2.loads(data[Header.SIZE :]) if hdr.length else {}
        op, group, cmd = int(hdr.op), int(hdr.group_id), int(hdr.command_id)
        self.log.append((op, group, cmd, body))
        try:
            reply = self.handle(op, group, cmd, body)
        except Silence:
            raise TimeoutError("no reply") from None
        payload = cbor2.dumps(reply)
        return bytes(
            Header(
                op=OP(op + 1),
                version=Version.V2,
                flags=Flag(0),
                length=len(payload),
                group_id=group,
                sequence=hdr.sequence,
                command_id=cmd,
            )
        ) + payload

    # -- helpers --
    def connection(self, port: str = "/dev/fake") -> Connection:
        return Connection(client=SMPClient(self, port), port=port, transport=self)

    @property
    def uploads(self) -> list[dict]:
        return [b for op, g, c, b in self.log if (op, g, c) == (WRITE, 1, 1)]


class FakeMcubootRecovery(FakeSMPDevice):
    """boot_serial.c: echo, reset, the img group, and ``{"rc": 8}`` for the rest."""

    def __init__(self):
        super().__init__()
        self.image = bytearray()

    def handle(self, op, group, cmd, body):
        if (group, cmd) == (0, 0):
            return {"r": body["d"]}
        if (group, cmd) == (0, 5):
            return {"rc": 0}
        if (op, group, cmd) == (WRITE, 1, 1):
            if body["off"] == 0:
                self.image.clear()
            self.image += body["data"]
            return {"rc": 0, "off": len(self.image)}
        return {"rc": ENOTSUP}
