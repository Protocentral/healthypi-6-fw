# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""HLink v2 host: drive a HealthyLink Compute module over its first USB port.

This is the module's data link: load a tensor, run the model, read the result,
or push samples and poll for results. Managing the module (models, firmware) is
:mod:`healthypi.compute.device`, on the second port.

Framing on the USB port::

    A5 C3 cmd flags len_lo len_hi payload... crc_lo crc_hi

CRC16-CCITT (poly 0x1021, init 0xFFFF, no reflection, no final xor) over
cmd..payload. The other half of this contract is the module firmware's
``app/src/link/hlink_proto.h``; ``tests/test_compute_drift.py`` compares the
command and status numbers. A change on one side only fails on the wire, not at
import time.
"""

from __future__ import annotations

import struct
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .errors import ComputeError

SOF1 = 0xA5
SOF2 = 0xC3

# Commands. May be added to, never renumbered.
CMD_NOP = 0x00
CMD_PING = 0x01
CMD_GET_INFO = 0x02
CMD_STATUS = 0x03
CMD_RESET = 0x04
CMD_MODEL_LIST = 0x10
CMD_MODEL_INFO = 0x11
CMD_MODEL_ACTIVATE = 0x12
CMD_MODEL_DEACTIVATE = 0x13
CMD_TENSOR_LOAD = 0x20
CMD_RUN = 0x21
CMD_READ_RESULT = 0x22
CMD_STREAM_PUSH = 0x30
CMD_STREAM_EVENT = 0x31
CMD_RESULT_POLL = 0x32

CMD_NAMES = {
    CMD_NOP: "NOP",
    CMD_PING: "PING",
    CMD_GET_INFO: "GET_INFO",
    CMD_STATUS: "STATUS",
    CMD_RESET: "RESET",
    CMD_MODEL_LIST: "MODEL_LIST",
    CMD_MODEL_INFO: "MODEL_INFO",
    CMD_MODEL_ACTIVATE: "MODEL_ACTIVATE",
    CMD_MODEL_DEACTIVATE: "MODEL_DEACTIVATE",
    CMD_TENSOR_LOAD: "TENSOR_LOAD",
    CMD_RUN: "RUN",
    CMD_READ_RESULT: "READ_RESULT",
    CMD_STREAM_PUSH: "STREAM_PUSH",
    CMD_STREAM_EVENT: "STREAM_EVENT",
    CMD_RESULT_POLL: "RESULT_POLL",
}

FLAG_REPLY = 0x01
FLAG_ERROR = 0x02
FLAG_MORE = 0x04

STATUS_NAMES = {
    0: "OK",
    1: "BAD_CMD",
    2: "BAD_LEN",
    3: "BAD_CRC",
    4: "NOT_READY",
    5: "NO_MODEL",
    6: "BUSY",
    7: "UNSUPPORTED",
    8: "INTERNAL",
    9: "PENDING",
    10: "NO_RESULT",
    11: "RANGE",
}

#: A write the OS has not completed in this long is a stalled endpoint.
WRITE_TIMEOUT_S = 5.0

ST_PENDING = 9
ST_NO_RESULT = 10

# Sample encodings STREAM_PUSH accepts.
FMT_I32 = 0
FMT_I16 = 1
FMT_I8 = 2

# Stream channels. "ecg" in a manifest
# means lead II -- channel 0 is respiration, and pushing a beat classifier's
# input there would classify a respiration waveform.
CH_ECG_RESP = 0
CH_ECG_LEAD_I = 1
CH_ECG_LEAD_II = 2
CH_ECG_V1 = 3
CH_PPG_RED = 4
CH_PPG_IR = 5
CH_EEG_BASE = 8

EVENT_BEAT = 1
EVENT_LEAD_OFF = 2
EVENT_RESET = 3


class HlinkError(ComputeError):
    """The module answered, and the answer was an error frame."""

    code = 2

    def __init__(self, cmd: int, status: int):
        self.cmd = cmd
        self.status = status
        name = STATUS_NAMES.get(status, f"status {status}")
        super().__init__(f"{CMD_NAMES.get(cmd, hex(cmd))} -> {name}")


class HlinkTimeout(ComputeError):
    """No reply arrived inside the timeout."""

    code = 3


def _write_timeout_error() -> type[Exception]:
    """pyserial's write-timeout exception, without importing it at the top."""
    from serial import SerialTimeoutException

    return SerialTimeoutException


def crc16(data: bytes, crc: int = 0xFFFF) -> int:
    """CRC16-CCITT / IBM-3740. Check value 0x29B1 over b"123456789"."""
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


@dataclass
class Reply:
    cmd: int
    flags: int
    payload: bytes

    @property
    def is_error(self) -> bool:
        return bool(self.flags & FLAG_ERROR)

    @property
    def status(self) -> int:
        return self.payload[0] if self.is_error and self.payload else 0

    @property
    def more(self) -> bool:
        return bool(self.flags & FLAG_MORE)


# --------------------------------------------------------------------------- #
# Decoded reply structures                                                    #
# --------------------------------------------------------------------------- #


@dataclass
class Info:
    proto_major: int
    proto_minor: int
    module_id: int
    fw: tuple[int, int, int]
    frame_size: int
    caps: int

    CAP_ENGINE = 0x01
    CAP_STREAM = 0x02
    CAP_REGISTRY = 0x04
    CAP_RESULTS = 0x08

    def cap_names(self) -> list[str]:
        names = []
        for bit, name in (
            (self.CAP_ENGINE, "engine"),
            (self.CAP_STREAM, "stream"),
            (self.CAP_REGISTRY, "registry"),
            (self.CAP_RESULTS, "results"),
        ):
            if self.caps & bit:
                names.append(name)
        return names


@dataclass
class Status:
    engine_state: int
    n_models: int
    active_idx: int
    flags: int
    active_name: str
    pending_results: int
    result_q_depth: int
    runs_ok: int
    runs_failed: int
    err_crc: int
    err_dispatch: int
    err_overrun: int
    model_ram_used: int
    model_ram_total: int
    uptime_ms: int

    ENGINE = {0: "down", 1: "idle", 2: "busy"}

    def flag_names(self) -> list[str]:
        names = []
        for bit, name in ((1, "stream"), (2, "scheduler"), (4, "tensor-partial"),
                          (8, "model-active")):
            if self.flags & bit:
                names.append(name)
        return names


@dataclass
class ModelEntry:
    name: str
    version: str
    size: int
    ok: int
    active: bool


@dataclass
class TensorInfo:
    dtype: int
    dims: list[int]
    scale: float
    zero_point: int

    DTYPES = {0: "?", 1: "s8", 2: "u8", 3: "s16", 4: "f32"}

    def __str__(self) -> str:
        shape = "x".join(str(d) for d in self.dims)
        return (
            f"{self.DTYPES.get(self.dtype, '?')} [{shape}] "
            f"scale {self.scale:g} zp {self.zero_point}"
        )


@dataclass
class ModelInfo:
    name: str
    version: str
    active: bool
    n_inputs: int
    n_outputs: int
    post_kind: int
    inp: TensorInfo
    out: TensorInfo
    rate_hz: int
    window: int
    hop: int
    window_mode: int
    trigger_kind: int
    pre_trigger: int
    channel: str
    threshold: float
    n_labels: int
    labels: list[str] = field(default_factory=list)


@dataclass
class Result:
    run_id: int
    model_idx: int
    run_status: int
    argmax: int
    confidence: int
    flags: int
    label: str
    cycles: int
    us: int
    t_ms: int
    out_total: int
    raw: bytes

    RES_LOW_CONF = 0x01
    RES_STREAM = 0x02

    @property
    def low_confidence(self) -> bool:
        return bool(self.flags & self.RES_LOW_CONF)

    @property
    def streaming(self) -> bool:
        return bool(self.flags & self.RES_STREAM)

    def scores_int8(self) -> list[int]:
        return [b - 256 if b > 127 else b for b in self.raw]


def _cstr(blob: bytes) -> str:
    """A NUL-padded fixed field, as a string.

    The field is not guaranteed to be terminated when the name exactly fills
    it, which is why this splits rather than assuming a NUL is there.
    """
    return blob.split(b"\x00", 1)[0].decode("utf-8", "replace")


# --------------------------------------------------------------------------- #
# The link                                                                    #
# --------------------------------------------------------------------------- #


class HlinkHost:
    """A framed HLink v2 connection to a module."""

    def __init__(self, port: str, timeout: float = 2.0,
                 trace: Callable[[str], None] | None = None):
        try:
            import serial
        except ImportError as exc:
            raise ComputeError(
                "the device stack is not installed. "
                "Run: pip install 'protocentral-healthypi[compute]'",
                4,
            ) from exc

        # USB CDC ignores the baud rate, but pyserial insists on one.
        self.ser = serial.Serial(port, 115200, timeout=timeout,
                                 write_timeout=WRITE_TIMEOUT_S)
        self.port = port
        self.timeout = timeout
        #: called with one line per frame, for debugging
        self.trace = trace
        self.frames_sent = 0
        self.crc_errors = 0

    def close(self) -> None:
        self.ser.close()

    def __enter__(self) -> HlinkHost:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- framing ---------------------------------------------------------- #

    def _encode(self, cmd: int, payload: bytes) -> bytes:
        head = bytes([cmd, 0x00, len(payload) & 0xFF, (len(payload) >> 8) & 0xFF])
        crc = crc16(head + payload)
        return bytes([SOF1, SOF2]) + head + payload + struct.pack("<H", crc)

    def _read_exact(self, n: int, deadline: float) -> bytes:
        buf = b""
        while len(buf) < n:
            if time.monotonic() > deadline:
                raise HlinkTimeout(f"wanted {n} bytes, got {len(buf)}")
            chunk = self.ser.read(n - len(buf))
            if chunk:
                buf += chunk
        return buf

    def _read_frame(self, deadline: float) -> Reply:
        # Resynchronise on the two-byte preamble. Anything before it is noise,
        # such as a partial frame from a previous run.
        while True:
            if time.monotonic() > deadline:
                raise HlinkTimeout("no SOF")

            b = self.ser.read(1)
            if not b:
                continue
            if b[0] != SOF1:
                continue

            b2 = self.ser.read(1)
            if not b2:
                continue
            if b2[0] == SOF1:
                # 0xA5 0xA5: the second one may still start a frame.
                continue
            if b2[0] != SOF2:
                continue

            head = self._read_exact(4, deadline)
            cmd, flags, lo, hi = head
            length = lo | (hi << 8)
            payload = self._read_exact(length, deadline) if length else b""
            crc_rx = struct.unpack("<H", self._read_exact(2, deadline))[0]
            crc_calc = crc16(head + payload)

            if crc_rx != crc_calc:
                self.crc_errors += 1
                if self.trace:
                    self.trace(f"! CRC {crc_rx:#06x} != {crc_calc:#06x} on cmd {cmd:#04x}")
                continue

            return Reply(cmd=cmd, flags=flags, payload=payload)

    def command(self, cmd: int, payload: bytes = b"", *, timeout: float | None = None,
                allow_error: bool = False) -> Reply:
        """Send one command and wait for its reply.

        Replies are matched by command code. That is enough on a byte-stream
        transport with one outstanding command at a time, which is all this
        class allows.
        """
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)

        frame = self._encode(cmd, payload)
        try:
            self.ser.write(frame)
            self.ser.flush()
        except _write_timeout_error() as exc:
            raise HlinkTimeout("the port accepted no data") from exc
        self.frames_sent += 1

        if self.trace:
            self.trace(f"-> {CMD_NAMES.get(cmd, hex(cmd))} {len(payload)} B")

        while True:
            reply = self._read_frame(deadline)

            if reply.cmd != cmd:
                # A late reply to something else. Discard it rather than
                # returning it as this command's answer.
                if self.trace:
                    self.trace(f"?  stray reply to {CMD_NAMES.get(reply.cmd, hex(reply.cmd))}")
                continue

            if self.trace:
                kind = "ERR " + STATUS_NAMES.get(reply.status, "?") if reply.is_error else "ok"
                self.trace(f"<- {CMD_NAMES.get(cmd, hex(cmd))} {len(reply.payload)} B  {kind}")

            if reply.is_error and not allow_error:
                raise HlinkError(cmd, reply.status)

            return reply

    # -- commands --------------------------------------------------------- #

    def ping(self, payload: bytes = b"hlc") -> bytes:
        return self.command(CMD_PING, payload).payload

    def info(self) -> Info:
        p = self.command(CMD_GET_INFO).payload
        if len(p) < 14:
            raise HlinkError(CMD_GET_INFO, 2)
        return Info(
            proto_major=p[0],
            proto_minor=p[1],
            module_id=struct.unpack_from("<H", p, 2)[0],
            fw=(p[4], p[5], p[6]),
            frame_size=struct.unpack_from("<H", p, 8)[0],
            caps=struct.unpack_from("<I", p, 10)[0],
        )

    def status(self) -> Status:
        p = self.command(CMD_STATUS).payload
        if len(p) < 66:
            raise HlinkError(CMD_STATUS, 2)
        return Status(
            engine_state=p[0],
            n_models=p[1],
            active_idx=p[2],
            flags=p[3],
            active_name=_cstr(p[4:36]),
            pending_results=p[36],
            result_q_depth=p[37],
            runs_ok=struct.unpack_from("<H", p, 38)[0],
            runs_failed=struct.unpack_from("<H", p, 40)[0],
            err_crc=struct.unpack_from("<I", p, 42)[0],
            err_dispatch=struct.unpack_from("<I", p, 46)[0],
            err_overrun=struct.unpack_from("<I", p, 50)[0],
            model_ram_used=struct.unpack_from("<I", p, 54)[0],
            model_ram_total=struct.unpack_from("<I", p, 58)[0],
            uptime_ms=struct.unpack_from("<I", p, 62)[0],
        )

    def reset(self) -> None:
        self.command(CMD_RESET)

    def models(self) -> list[ModelEntry]:
        """Every installed package, following MORE across frames."""
        out: list[ModelEntry] = []
        start = 0

        while True:
            reply = self.command(CMD_MODEL_LIST, bytes([start]))
            p = reply.payload
            if len(p) < 4:
                break

            total, echo, count = p[0], p[1], p[2]

            for i in range(count):
                off = 4 + i * 56
                row = p[off : off + 56]
                if len(row) < 56:
                    break
                out.append(
                    ModelEntry(
                        name=_cstr(row[0:32]),
                        version=_cstr(row[32:48]),
                        size=struct.unpack_from("<I", row, 48)[0],
                        ok=row[52],
                        active=bool(row[53]),
                    )
                )

            start = echo + count
            if not reply.more or count == 0 or start >= total:
                break

        return out

    def model_info(self, name: str) -> ModelInfo:
        raw = name.encode("utf-8")[:32].ljust(32, b"\x00")

        p = self.command(CMD_MODEL_INFO, raw + b"\x00").payload
        if len(p) < 161:
            raise HlinkError(CMD_MODEL_INFO, 2)

        def tensor(base: int) -> TensorInfo:
            n_dims = p[base + 1]
            dims = [struct.unpack_from("<I", p, base + 4 + 4 * i)[0] for i in range(n_dims)]
            return TensorInfo(
                dtype=p[base],
                dims=dims,
                scale=struct.unpack_from("<f", p, base + 28)[0],
                zero_point=struct.unpack_from("<i", p, base + 32)[0],
            )

        mi = ModelInfo(
            name=_cstr(p[0:32]),
            version=_cstr(p[32:48]),
            active=bool(p[48]),
            n_inputs=p[49],
            n_outputs=p[50],
            post_kind=p[51],
            inp=tensor(52),
            out=tensor(88),
            rate_hz=struct.unpack_from("<I", p, 124)[0],
            window=struct.unpack_from("<I", p, 128)[0],
            hop=struct.unpack_from("<I", p, 132)[0],
            window_mode=p[136],
            trigger_kind=p[137],
            pre_trigger=struct.unpack_from("<H", p, 138)[0],
            channel=_cstr(p[140:156]),
            threshold=struct.unpack_from("<f", p, 156)[0],
            n_labels=p[160],
        )

        if mi.n_labels:
            lp = self.command(CMD_MODEL_INFO, raw + b"\x01").payload
            if len(lp) >= 4:
                count = lp[2]
                mi.labels = [_cstr(lp[4 + i * 8 : 12 + i * 8]) for i in range(count)]

        return mi

    def activate(self, name: str, *, wait: float = 20.0) -> Status:
        """Activate a model and wait for STATUS to show it live.

        The reply to MODEL_ACTIVATE means QUEUED, not ACTIVE: installing reads a
        whole .hlm out of LittleFS into model RAM and runs
        ll_aton_reloc_install(), which cannot happen on a link thread without
        the next host frame going unanswered. So the module hands it to the
        scheduler and the host watches for it to land.
        """
        self.command(CMD_MODEL_ACTIVATE, name.encode("utf-8")[:32])

        deadline = time.monotonic() + wait
        last = None

        while time.monotonic() < deadline:
            last = self.status()
            if last.active_name == name:
                return last
            time.sleep(0.2)

        raise HlinkTimeout(
            f"'{name}' was queued but STATUS still reports "
            f"'{last.active_name if last else '?'}' after {wait:g} s"
        )

    def deactivate(self) -> None:
        self.command(CMD_MODEL_DEACTIVATE)

    def tensor_load(self, data: bytes, *, model_idx: int = 0xFF, input_idx: int = 0,
                    chunk: int = 240) -> int:
        """Upload a whole input tensor, chunked. Returns the tensor's size."""
        total = 0
        offset = 0

        while offset < len(data):
            piece = data[offset : offset + chunk]
            head = struct.pack("<BBH", model_idx, input_idx, offset)
            p = self.command(CMD_TENSOR_LOAD, head + piece).payload

            if len(p) < 8:
                raise HlinkError(CMD_TENSOR_LOAD, 2)

            written = struct.unpack_from("<H", p, 4)[0]
            total = struct.unpack_from("<H", p, 6)[0]

            if written != len(piece):
                raise HlinkError(CMD_TENSOR_LOAD, 2)

            offset += written

        return total

    def run(self, model_idx: int = 0xFF) -> int:
        p = self.command(CMD_RUN, bytes([model_idx])).payload
        if len(p) < 4:
            raise HlinkError(CMD_RUN, 2)
        return struct.unpack_from("<H", p, 2)[0]

    def _decode_result(self, p: bytes) -> tuple[Result, int, int]:
        if len(p) < 36:
            raise HlinkError(CMD_READ_RESULT, 2)

        n_out = p[7]
        r = Result(
            run_id=struct.unpack_from("<H", p, 0)[0],
            model_idx=p[2],
            run_status=p[3],
            argmax=p[4],
            confidence=p[5],
            flags=p[6],
            label=_cstr(p[8:16]),
            cycles=struct.unpack_from("<I", p, 16)[0],
            us=struct.unpack_from("<I", p, 20)[0],
            t_ms=struct.unpack_from("<Q", p, 24)[0],
            out_total=struct.unpack_from("<H", p, 32)[0],
            raw=p[36 : 36 + n_out],
        )
        return r, struct.unpack_from("<H", p, 34)[0], n_out

    def read_result(self, run_id: int = 0xFFFF, *, retries: int = 200,
                    interval: float = 0.005) -> Result:
        """Fetch a finished run, waiting through PENDING replies.

        PENDING and NO_RESULT are different answers on purpose: the first means
        poll again, the second means the run is never coming. Collapsing them
        would make a host either give up too early or spin forever.
        """
        for _ in range(retries):
            reply = self.command(CMD_READ_RESULT, struct.pack("<HH", run_id, 0),
                                 allow_error=True)

            if reply.is_error:
                if reply.status == ST_PENDING:
                    time.sleep(interval)
                    continue
                raise HlinkError(CMD_READ_RESULT, reply.status)

            result, _offset, n_out = self._decode_result(reply.payload)

            # Page the rest of the raw output, if there is any.
            while reply.more and len(result.raw) < result.out_total:
                reply = self.command(
                    CMD_READ_RESULT, struct.pack("<HH", result.run_id, len(result.raw))
                )
                more, _o, _n = self._decode_result(reply.payload)
                result.raw += more.raw

            return result

        raise HlinkTimeout(f"run {run_id} still pending after {retries} polls")

    def result_poll(self) -> Result | None:
        """The oldest pending streaming result, or None."""
        reply = self.command(CMD_RESULT_POLL, struct.pack("<H", 0), allow_error=True)

        if reply.is_error:
            # An idle stream answers this constantly. Not a fault.
            return None

        result, _offset, _n = self._decode_result(reply.payload)

        while reply.more and len(result.raw) < result.out_total:
            reply = self.command(CMD_RESULT_POLL, struct.pack("<H", len(result.raw)))
            more, _o, _n = self._decode_result(reply.payload)
            result.raw += more.raw

        return result

    def stream_push(self, channel: int, samples, t_ms: int, fmt: int = FMT_I32) -> int:
        """Push one chunk of samples. Returns how many the module accepted."""
        if fmt == FMT_I32:
            body = struct.pack(f"<{len(samples)}i", *samples)
        elif fmt == FMT_I16:
            body = struct.pack(f"<{len(samples)}h", *samples)
        else:
            body = struct.pack(f"<{len(samples)}b", *samples)

        head = struct.pack("<BBHQ", channel, fmt, len(samples), t_ms)
        p = self.command(CMD_STREAM_PUSH, head + body).payload

        if len(p) < 8:
            raise HlinkError(CMD_STREAM_PUSH, 2)

        return struct.unpack_from("<H", p, 2)[0]

    def stream_event(self, kind: int, t_ms: int) -> None:
        self.command(CMD_STREAM_EVENT, struct.pack("<BBHQ", kind, 0, 0, t_ms))
