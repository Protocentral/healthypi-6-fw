# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""CDC 1 (control) transport: connect, autodetect, survive a reset.

The device enumerates two CDC ports from one cable. CDC 0 streams ``.HP6`` and
answers nothing; CDC 1 speaks SMP. That asymmetry is the only reliable way to
tell them apart -- port numbering differs by OS and by how many devices are
plugged in -- so autodetect asks each candidate for an ``os echo``.

An echo alone does not make it a HealthyPi 6: a HealthyLink Compute module on
its own USB cable answers one too. So autodetect then asks
:mod:`~healthypi.transport.identity` which device replied.
"""

from __future__ import annotations

import asyncio
import glob
import sys
from dataclasses import dataclass

try:
    from serial import SerialTimeoutException
    import smpclient.exceptions as smp_exceptions
    from smpclient import SMPClient
    from smpclient.requests.os_management import EchoWrite
    from smpclient.transport.serial import SMPSerialTransport
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "the device stack is not installed. Run: pip install 'healthypi[device]'"
    ) from exc

#: What smpclient raises for a reply that fits none of a request's schemas.
#: Older releases have no such class and let a TypeError/ValueError escape.
_ValidationFailure = getattr(smp_exceptions, "SMPValidationException", ValueError)

#: Max encoded SMP frame. Must not exceed the device's MCUmgr UART MTU -- a
#: larger host frame is **silently dropped** by the device, not rejected. 256 is
#: the value the update path was validated with on v5 hardware.
DEFAULT_FRAME_SIZE = 256
DEFAULT_BAUD = 115200

#: Serial device patterns worth probing, by platform.
_PATTERNS = {
    "darwin": ("/dev/cu.usbmodem*",),
    "linux": ("/dev/ttyACM*", "/dev/ttyUSB*"),
    "win32": (),  # COM ports are enumerated, not globbed -- see candidates()
}


class NoDeviceError(RuntimeError):
    """No port answered SMP."""


class UnparseableReplyError(RuntimeError):
    """The device answered something that fits none of the command's schemas.

    Two causes produce it in practice:

    * the catalog declares a reply field this firmware does not send -- a
      firmware/host version mismatch, or a catalog error (seen 2026-10-01: the
      catalog gave m4fw_begin's empty reply an `off` field). Extra keys no longer
      cause it; replies tolerate fields the catalog does not know.
    * a handler returned a group-64 error code (>= 256) as its return value
      instead of encoding it with ``smp_add_cmd_err()``, which puts the number
      in the protocol-wide ``rc`` field where it does not exist.

    It exists because the failure is otherwise close to undiagnosable: smpclient
    raises ``pydantic.ValidationError`` incorrectly while handling it and the
    user sees ``TypeError: ValidationError.__new__() missing 1 required
    positional argument`` -- which names neither the device, nor the command,
    nor the reply.
    """


def _reply_error(req, exc: Exception) -> "UnparseableReplyError":
    cmd = getattr(type(req), "_COMMAND_ID", "?")
    grp = getattr(type(req), "_GROUP_ID", "?")
    name = type(req).__name__.removesuffix("Request")
    return UnparseableReplyError(
        f"the device's reply to {name} (group {grp}, command {cmd}) matches "
        f"neither its success nor its error schema ({type(exc).__name__}).\n"
        "  Most likely the host tool and the firmware disagree about this reply: "
        "check that healthypi matches the firmware version (healthypi device "
        "versions).\n"
        "  If they match, it is a firmware bug -- usually a handler that returned "
        "a group error code directly instead of via smp_add_cmd_err()."
    )


def catalog_timeout(req) -> float | None:
    """The per-request timeout the catalog states for this request, or None.

    Commands of our own groups (64, and a Compute module's 65) that need more
    than the client's default carry it as ``meta["timeout_s"]`` (the ``espfw_*``
    set: 5 s). Resolving it here, in the
    one place every request passes through, means a caller cannot forget it --
    the 2.5 s default silently winning over a longer budget has bitten this
    project twice (the M4 commit in F8, and the wrapper bug noted below).
    """
    from ..compute import catalog as compute
    from ..smp import catalog as hpi

    commands = {hpi.GROUP_ID: hpi.COMMANDS, compute.GROUP_ID: compute.COMMANDS}
    wanted = getattr(type(req), "_COMMAND_ID", None)
    cmd = next(
        (c for c in commands.get(getattr(type(req), "_GROUP_ID", None), ()) if c.cmd_id == wanted),
        None,
    )
    if cmd is None:
        return None
    t = cmd.meta.get("timeout_s")
    return float(t) if t is not None else None


#: A single serial write that has not completed in this long is a stalled
#: endpoint, not a slow one: an SMP frame is at most a few hundred bytes.
WRITE_TIMEOUT_S = 5.0

@dataclass(slots=True)
class Connection:
    """A live CDC 1 session."""

    client: SMPClient
    port: str
    #: The transport backing ``client``. Kept because the group-64 upload path
    #: sizes its chunks from ``transport.max_unencoded_size``, and reaching into
    #: the client for it would mean touching a private attribute.
    transport: SMPSerialTransport | None = None

    async def request(self, req, timeout_s: float | None = None):
        # Pass the budget to SMPClient itself. Wrapping the call in
        # asyncio.wait_for() instead left the client's own 2.5 s default in
        # charge, so every longer budget (the M4 commit's, above all) was
        # silently cut to 2.5 s.
        #
        # An explicit timeout_s wins; otherwise the catalog's figure for this
        # command, if it states one; otherwise the client's default.
        if timeout_s is None:
            timeout_s = catalog_timeout(req)
        try:
            return await self.client.request(req, timeout_s=timeout_s)
        except SerialTimeoutException as exc:
            # A write the OS would not complete. Report it the way every caller
            # already handles "no answer": as a timeout, so retry logic applies.
            raise TimeoutError(f"serial write did not complete in {WRITE_TIMEOUT_S:.0f} s") from exc
        except (TypeError, ValueError, _ValidationFailure) as exc:
            # smpclient raises these out of its own error handling when a reply
            # matches none of a request's models. Re-raise as something that
            # says which command, and where to look.
            if isinstance(exc, TypeError) and "ValidationError" not in str(exc):
                raise
            raise _reply_error(req, exc) from exc


#: USB vendor ids a HealthyPi 6 enumerates with: the pid.codes VID of a
#: release build, and Zephyr's development VID of a dev build.
_HEALTHYPI_VIDS = (0x1209, 0x2FE3)


def _healthypi_usb_ports() -> list[str]:
    """Ports whose USB vendor id is a HealthyPi's, CDC 1 first.

    Matching on the VID alone, not the PID: the application and the bootloader
    share one PID, and a tool that must know which it reached asks the protocol.
    Empty when pyserial cannot report USB ids on this platform.
    """
    try:
        from serial.tools import list_ports
    except ImportError:  # pragma: no cover - pyserial ships with smpclient
        return []
    ports = [p.device for p in list_ports.comports() if p.vid in _HEALTHYPI_VIDS]
    return sorted(ports, reverse=True)


def candidates() -> list[str]:
    """Serial ports that could be a HealthyPi, most likely first.

    HealthyPi USB devices come first, so autodetection does not start by sending
    SMP to whatever else is plugged in (a debug probe's virtual COM port, say).
    The rest follow, for platforms where USB ids are not available."""
    if sys.platform == "win32":  # pragma: no cover - platform specific
        try:
            from serial.tools import list_ports

            return [p.device for p in list_ports.comports()]
        except ImportError:
            return []
    found: list[str] = []
    for pattern in _PATTERNS.get(sys.platform, ("/dev/ttyACM*",)):
        found.extend(sorted(glob.glob(pattern)))
    # CDC 1 is the higher-numbered interface on the same device, so probing the
    # highest first usually hits on the first try.
    preferred = _healthypi_usb_ports()
    return preferred + [p for p in sorted(set(found), reverse=True) if p not in preferred]


def make_transport(
    *, baud: int = DEFAULT_BAUD, frame_size: int = DEFAULT_FRAME_SIZE
) -> SMPSerialTransport:
    """Build the transport with the line geometry smpclient requires.

    ``max_smp_encoded_frame_size`` must equal ``line_length * line_buffers``;
    deriving it here rather than exposing both means a caller cannot produce the
    mismatched pair that smpclient warns about and the device silently drops.
    """
    return SMPSerialTransport(
        baudrate=baud,
        max_smp_encoded_frame_size=frame_size,
        line_length=frame_size // 2,
        line_buffers=2,
        # Without this a write blocks for as long as the OS lets it: the request
        # timeout is an asyncio one and cannot interrupt a blocking write, so a
        # stalled USB endpoint hung `fw update` for ~30 min on the bench
        # (2026-11-12) while the device gave up on the session after 30 s.
        write_timeout=WRITE_TIMEOUT_S,
    )


async def _answers_smp(port: str, *, baud: int, timeout_s: float) -> bool:
    try:
        async with SMPClient(make_transport(baud=baud), port) as client:
            resp = await asyncio.wait_for(
                client.request(EchoWrite(d="hpi")), timeout=timeout_s
            )
            return getattr(resp, "r", None) == "hpi"
    except Exception:
        return False


async def _identify_port(port: str, *, baud: int, timeout_s: float):
    """The :class:`~healthypi.transport.identity.Device` on a port that has just
    answered an echo, or None if it stopped answering."""
    from .identity import Device, identify

    try:
        async with SMPClient(make_transport(baud=baud), port) as client:
            kind = await identify(Connection(client=client, port=port), timeout_s=timeout_s)
    except Exception:
        return None
    return None if kind is Device.SILENT else kind


async def autodetect(
    *, baud: int = DEFAULT_BAUD, timeout_s: float = 2.0, want=None
) -> str:
    """Find the port of the wanted device, a HealthyPi 6 by default.

    ``want`` is a :class:`~healthypi.transport.identity.Device`. A port that is
    positively the *other* product is never returned. When looking for a
    HealthyPi 6, a port that speaks SMP but has neither custom group is used if
    nothing better answers: MCUboot serial recovery looks like that.
    """
    from .identity import Device

    want = want or Device.HEALTHYPI6
    ports = candidates()
    if not ports:
        raise NoDeviceError(
            "no serial ports found. Is the device plugged in?"
        )
    unidentified: str | None = None
    others: list[str] = []
    for port in ports:
        if not await _answers_smp(port, baud=baud, timeout_s=timeout_s):
            continue
        kind = await _identify_port(port, baud=baud, timeout_s=timeout_s)
        if kind is want:
            return port
        if kind in (Device.HEALTHYPI6, Device.COMPUTE):
            others.append(f"{port} is a {kind.value}")
        elif unidentified is None:
            unidentified = port
    if unidentified is not None and want is Device.HEALTHYPI6:
        return unidentified
    if others:
        raise NoDeviceError(
            f"no {want.value} found, and this command is for one. "
            + "; ".join(others)
            + "."
        )
    raise NoDeviceError(
        "no port answered SMP. Tried:\n  "
        + "\n  ".join(ports)
        + "\nCDC 0 (the sample stream) never answers -- make sure the device is "
          "not in Transfer Mode or recovery, and pass --port to skip detection."
    )


async def connect(
    port: str | None = None,
    *,
    baud: int = DEFAULT_BAUD,
    frame_size: int = DEFAULT_FRAME_SIZE,
    timeout_s: float = 2.5,
) -> Connection:
    """Open CDC 1, autodetecting the port when not given.

    The caller owns the connection: ``await conn.client.__aexit__(...)`` or use
    :func:`session`.
    """
    resolved = port or await autodetect(baud=baud)
    transport = make_transport(baud=baud, frame_size=frame_size)
    client = SMPClient(transport, resolved, timeout_s=timeout_s)
    await client.__aenter__()
    return Connection(client=client, port=resolved, transport=transport)


class session:
    """``async with session(port) as conn:``"""

    def __init__(self, port: str | None = None, **kw):
        self._port = port
        self._kw = kw
        self._conn: Connection | None = None

    async def __aenter__(self) -> Connection:
        self._conn = await connect(self._port, **self._kw)
        return self._conn

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._conn is not None:
            await self._conn.client.__aexit__(exc_type, exc, tb)
