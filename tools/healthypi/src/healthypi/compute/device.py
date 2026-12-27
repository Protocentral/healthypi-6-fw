# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Manage a module over MCUmgr: models, firmware, state.

Every function takes a live :class:`~healthypi.transport.serial_smp.Connection`
to the module's second USB port. Call :func:`require_module` first: it is what
stops a write from going to a HealthyPi 6.

How a module updates
--------------------

It has two firmware slots and, at rest, runs from slot 0. An update is written
to slot 1, marked for test, and booted from there after a reset. If the new image
confirms itself, the module then copies it back into slot 0 and erases slot 1.
That last step is called *promotion*, and only after it is the update finished: a
module confirmed but not promoted still holds the old image in slot 0.

The rules in :func:`update_firmware` come from bench work. In particular, the
image group treats slot 0 as the active one whatever is really running, so
staging from any other state is refused here.
"""

from __future__ import annotations

import asyncio
import errno
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from smpclient.exceptions import SMPClientException, SMPUploadError
from smpclient.requests.image_management import ImageErase, ImageStatesWrite
from smpclient.requests.os_management import EchoWrite, ResetWrite
from smpclient.transport import SMPTransportDisconnected

from smpgroup.build import format_error

from ..transport.identity import Device, identify
from ..transport.serial_smp import Connection
from . import hlm
from .catalog import HLC_GROUP
from .errors import ComputeError
from .group65 import g, is_error
from .mcuboot import Image, parse_image

MODEL_DIR = "/lfs/models"

#: Erasing a firmware slot is one blocking request.
ERASE_TIMEOUT_S = 60.0
#: The first file or image chunk may have to erase flash before it is answered.
FIRST_CHUNK_TIMEOUT_S = 60.0
CHUNK_TIMEOUT_S = 10.0

_IMG_GROUP = 1
_IMG_NO_FREE_SLOT = 9
_IMG_CURRENT_VERSION_IS_NEWER = 27
_IMG_ALREADY_PENDING = 28

#: MGMT_ERR, for the positive ``rc`` a group-65 write can carry.
_MGMT_ERR = {
    1: "unknown error",
    2: "out of memory",
    3: "bad request",
    4: "timeout",
    5: "no such model",
    6: "not allowed now: the model is active",
    7: "message too long",
    8: "not supported",
    10: "busy",
    11: "access denied",
}

#: Zephyr numbers these differently from the host.
_ZEPHYR_ERRNO = {
    61: "ENODATA",
    88: "ENOSYS",
    116: "ETIMEDOUT",
    120: "EALREADY",
    134: "ENOTSUP",
    140: "ECANCELED",
}

Log = Callable[[str], None]
Progress = Callable[[int, int], None]
#: Opens a new connection to the module: ``async with connect() as conn``.
Connect = Callable[[], Any]


def _quiet(_msg: str) -> None:
    pass


class DeviceError(ComputeError):
    """The module refused, or did not do what was asked."""

    code = 2


def rc_text(rc: int) -> str:
    if rc < 0:
        n = -rc
        name = _ZEPHYR_ERRNO.get(n) or (errno.errorcode.get(n) if n <= 34 else None)
        return f"{name} (rc {rc})" if name else f"rc {rc}"
    return f"{_MGMT_ERR.get(rc, 'unknown error')} (rc {rc})"


async def _ask(conn: Connection, req, what: str, *, timeout_s: float | None = None,
               check_rc: bool = True):
    """Send a request; raise on an error reply and on a non-zero ``rc``.

    The second half matters: the module reports most failures as an SMP
    *success* carrying ``{"rc": -errno}``.
    """
    resp = await conn.request(req, timeout_s=timeout_s)
    if is_error(resp):
        raise DeviceError(f"{what}: {format_error(HLC_GROUP, resp)}")
    rc = getattr(resp, "rc", None)
    if check_rc and isinstance(rc, int) and rc != 0:
        raise DeviceError(f"{what}: {rc_text(int(rc))}")
    return resp


async def require_module(conn: Connection) -> None:
    """Refuse anything that is not a HealthyLink Compute module. Read-only."""
    kind = await identify(conn)
    if kind is Device.COMPUTE:
        return
    if kind is Device.HEALTHYPI6:
        raise DeviceError(
            f"{conn.port} is a HealthyPi 6, not a HealthyLink Compute module. "
            "Nothing was written. `healthypi compute` uses the module's own USB cable."
        )
    if kind is Device.SILENT:
        raise ComputeError(
            f"no answer from {conn.port}. The module has two ports and only the second "
            "answers this protocol; the first is for `healthypi compute link`.",
            3,
        )
    raise DeviceError(
        f"{conn.port} answers MCUmgr but is not a HealthyLink Compute module. "
        "Nothing was written."
    )


# ---------------------------------------------------------------- state ----


async def ping(conn: Connection, text: str = "healthypi") -> float:
    """Echo through the os group. Returns the round trip in ms."""
    t0 = time.monotonic()
    resp = await _ask(conn, EchoWrite(d=text), "ping")
    if resp.r != text:
        raise DeviceError(f"the echo came back changed: {resp.r!r}")
    return (time.monotonic() - t0) * 1000.0


async def boot_state(conn: Connection):
    return await _ask(conn, g.boot(), "boot state")


async def stats(conn: Connection):
    return await _ask(conn, g.stats(), "stats")


# --------------------------------------------------------------- models ----


async def list_models(conn: Connection):
    return await _ask(conn, g.list(), "model list")


async def model_info(conn: Connection, name: str):
    return await _ask(conn, g.info(name=name), f"model info {name}")


async def activate(conn: Connection, name: str) -> None:
    await _ask(conn, g.activate(name=name), f"activate {name}")


async def deactivate(conn: Connection) -> None:
    await _ask(conn, g.deactivate(), "deactivate")


async def remove_model(conn: Connection, name: str) -> None:
    await _ask(conn, g.rm(name=name), f"remove {name}")


@dataclass
class Pushed:
    remote: str
    size: int
    #: the name the module lists the model under: the one in the package header
    model_name: str
    model_ver: str
    installed: int
    activated: bool


async def push_model(
    conn: Connection,
    blob: bytes,
    file_stem: str,
    *,
    activate_it: bool = False,
    log: Log = _quiet,
    progress: Progress | None = None,
) -> Pushed:
    """Upload a ``.hlm``, make the module notice it, optionally activate it.

    ``file_stem`` is only the file's name on the module. The module knows a model
    by the name in its package header, so that is what gets activated.
    """
    header = hlm.parse(blob)  # refuse a bad package before writing anything
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*", file_stem):
        raise ComputeError(
            f"{file_stem!r} cannot be a file name on the module: use letters, digits, "
            "'_', '-' and '.'"
        )
    remote = f"{MODEL_DIR}/{file_stem}.hlm"
    log(f"{header.model_name} {header.model_ver}, {len(blob):,} bytes -> {remote}")

    try:
        async for off in conn.client.upload_file(blob, remote, timeout_s=FIRST_CHUNK_TIMEOUT_S):
            if progress:
                progress(off, len(blob))
    except SMPUploadError as exc:
        raise DeviceError(f"the upload failed: {_upload_error_text(exc)}") from exc

    count = (await _ask(conn, g.rescan(), "rescan")).count
    log(f"uploaded; the module now has {count} package(s)")
    if activate_it:
        await activate(conn, header.model_name)
        log(f"activated {header.model_name}")
    return Pushed(
        remote=remote,
        size=len(blob),
        model_name=header.model_name,
        model_ver=header.model_ver,
        installed=count,
        activated=activate_it,
    )


def _upload_error(exc: SMPUploadError) -> tuple[Any | None, int | None, int | None]:
    """(error reply, group, group-specific code). Both None for a bare ``rc``."""
    resp = exc.args[0] if exc.args and is_error(exc.args[0]) else None
    err = getattr(resp, "err", None)
    if err is None:
        return resp, None, None
    return resp, int(err.group), int(err.rc)


def _upload_error_text(exc: SMPUploadError) -> str:
    resp, _group, _code = _upload_error(exc)
    return format_error(HLC_GROUP, resp) if resp is not None else str(exc)


# ------------------------------------------------------------- firmware ----


@dataclass
class UpdateResult:
    version: str
    previous: str
    #: False when the caller asked not to reset: staged, not running
    installed: bool


def _check_ready(boot) -> None:
    """An update is staged only from slot 0, promoted. Say why, if it is not."""
    slot, promoted, promote_rc = boot.slot, bool(boot.promoted), boot.promote_rc

    # The key is present only when `slot` is not a real answer. Both checks
    # below would then pass on values that mean nothing.
    if boot.bootinfo is not None:
        raise DeviceError(
            "this module cannot say which slot it runs from: it has a development "
            "build, which has no bootloader and cannot be updated this way."
        )
    if slot == 0 and promoted:
        return
    if slot == 0:
        raise DeviceError(
            f"the module runs from slot 0 but reports its last promotion unfinished "
            f"({rc_text(promote_rc)}). Run `healthypi compute fw promote` first."
        )
    if slot == 1 and not promoted:
        raise DeviceError(
            f"the previous update has not been copied to slot 0 yet "
            f"({rc_text(promote_rc)}), so there is nowhere to put a new one.\n"
            "  Run `healthypi compute fw promote`, reset the module, and try again."
        )
    if slot == 1:
        raise DeviceError(
            "the module still runs from slot 1, with the same image already in slot 0. "
            "Reset the module, then run this again."
        )
    raise DeviceError(
        f"the module reports running from slot {slot}, which is not 0 or 1. "
        "Not updating it on that basis."
    )


def _version_tuple(text: str) -> tuple[int, int, int] | None:
    """The one major.minor.patch in a version string, or None."""
    found = re.findall(r"(?<![\d.])(\d+)\.(\d+)\.(\d+)(?![\d.])", text or "")
    return tuple(int(x) for x in found[0]) if len(found) == 1 else None  # type: ignore[return-value]


def version_matches(reported: str, image: Image) -> bool:
    """Is this the image's version? The module does not report a build number, so
    only major.minor.patch count. "Cannot tell" is never yes."""
    return _version_tuple(reported) == image.version[:3]


async def _upload_image(conn: Connection, blob: bytes, progress: Progress | None) -> None:
    async for off in conn.client.upload(
        blob, first_timeout_s=FIRST_CHUNK_TIMEOUT_S, subsequent_timeout_s=CHUNK_TIMEOUT_S
    ):
        if progress:
            progress(off, len(blob))


async def _stage(conn: Connection, blob: bytes, image: Image, log: Log,
                 progress: Progress | None) -> None:
    """Upload; erase the staging slot and retry once, only if that is the problem.

    "No free slot" is the one refusal an erase answers. For any other -- and for a
    bare ``rc``, which does not say which it is -- an erase would destroy a good
    image to fix nothing.
    """
    try:
        await _upload_image(conn, blob, progress)
        return
    except SMPUploadError as exc:
        _resp, group, code = _upload_error(exc)
        text = _upload_error_text(exc)
        if (group, code) != (_IMG_GROUP, _IMG_NO_FREE_SLOT):
            hint = ""
            if (group, code) == (_IMG_GROUP, _IMG_CURRENT_VERSION_IS_NEWER):
                hint = f"\n  The module already runs something newer than {image.version_str}."
            elif (group, code) == (_IMG_GROUP, _IMG_ALREADY_PENDING):
                hint = ("\n  An image is already waiting for a test boot. Reset the module "
                        "to settle that, then try again.")
            raise DeviceError(f"the module refused the upload: {text}{hint}") from exc

    log(f"  refused: {text}. Erasing the old image in slot 1, then retrying once")
    await _ask(conn, ImageErase(), "erase", timeout_s=ERASE_TIMEOUT_S)
    try:
        await _upload_image(conn, blob, progress)
    except SMPUploadError as exc:
        raise DeviceError(
            f"the module refused the upload again after an erase: {_upload_error_text(exc)}"
        ) from exc


async def update_firmware(
    connect: Connect,
    blob: bytes,
    *,
    reset: bool = True,
    wait_s: float = 90.0,
    promote_wait_s: float = 60.0,
    log: Log = _quiet,
    progress: Progress | None = None,
) -> UpdateResult:
    """Install a signed image, and return only when it is running, confirmed and
    promoted. Anything less raises, saying what state the module is in."""
    image = parse_image(blob)
    if image.sha256 is None:
        raise ComputeError("the image carries no hash, so it is not signed. "
                           "Use the signed image from a release or a production build")
    log(f"image     {image.version_str}, {len(blob):,} bytes, hash {image.sha256.hex()[:16]}…")

    async with connect() as conn:
        await require_module(conn)
        before = await boot_state(conn)
        _check_ready(before)
        log(f"module    runs {before.fw} from slot 0")

        # The bootloader starts the HIGHER version of its two slots, and slot 0
        # on a tie. An image that is not newer would therefore never run -- and
        # one of the same version could not be told apart from the old image.
        running = _version_tuple(before.fw)
        if running is not None and image.version[:3] <= running:
            raise DeviceError(
                f"the module runs {before.fw} and this image is {image.version_str}. The "
                "bootloader starts only a higher version, so this one would never run. "
                "Nothing was written."
            )

        await _stage(conn, blob, image, log, progress)
        await _ask(conn, ImageStatesWrite(hash=image.sha256, confirm=False), "mark for test")
        log("staged    in slot 1, marked for test on the next boot")
        if not reset:
            return UpdateResult(image.version_str, before.fw, installed=False)
        try:
            await _ask(conn, ResetWrite(), "reset")
        except (TimeoutError, asyncio.TimeoutError, SMPTransportDisconnected):
            pass  # it can restart before the reply is out; the poll below decides

    log(f"reset     waiting up to {wait_s:.0f} s for the module to come back")
    boot, last = await _poll_boot(
        connect,
        budget_s=wait_s,
        settle_s=2.0,
        done=lambda b: version_matches(b.fw, image) and bool(b.confirmed),
    )
    if boot is None:
        raise ComputeError(
            f"the module did not answer within {wait_s:.0f} s of the reset"
            f"{f' ({last})' if last else ''}.\n"
            "  It may still be starting, or the new image may not start at all. In that "
            "case the bootloader returns to the old one: power-cycle the module and run "
            "`healthypi compute boot` to see which version runs.",
            3,
        )

    if not version_matches(boot.fw, image):
        if boot.fw == before.fw:
            raise DeviceError(
                f"THE UPDATE DID NOT TAKE. The module came back on {boot.fw}, the version "
                f"it ran before, not {image.version_str}. Either the bootloader rejected the "
                "new image, for example because it is not signed with a key this module "
                "trusts, or the image started, did not confirm itself, and was reverted."
            )
        raise DeviceError(
            f"the module came back reporting version {boot.fw!r}, and this image is "
            f"{image.version_str}. Not calling that a success."
        )
    if not boot.confirmed:
        raise DeviceError(
            f"the module started {image.version_str} but has NOT confirmed it. The next "
            "reset will return to the old version."
        )

    if not boot.promoted:
        log(f"promote   waiting up to {promote_wait_s:.0f} s for the copy into slot 0")
        after, _last = await _poll_boot(
            connect,
            budget_s=promote_wait_s,
            settle_s=0.0,
            done=lambda b: bool(b.promoted) or bool(b.promote_rc),
        )
        boot = after or boot
    if not boot.promoted:
        raise DeviceError(
            f"{image.version_str} runs and is confirmed, but it was not copied into slot 0 "
            f"({rc_text(boot.promote_rc)}). Slot 0 still holds the old version.\n"
            "  Run `healthypi compute fw promote` to retry."
        )
    if boot.promote_rc:
        raise DeviceError(
            f"the module reports the promotion done, but also failed "
            f"({rc_text(boot.promote_rc)}). Check it before relying on this update."
        )
    if not version_matches(boot.fw, image):
        raise DeviceError(
            f"the module restarted during the promotion and now runs {boot.fw}, not "
            f"{image.version_str}."
        )
    return UpdateResult(image.version_str, before.fw, installed=True)


async def _poll_boot(connect: Connect, *, budget_s: float, settle_s: float, done):
    """Reopen the port and read ``boot`` until ``done`` or the budget is spent.

    Returns the last reply and the last error. A reply that never satisfied
    ``done`` is still returned: it is how a revert is told from a dead module.
    """
    deadline = time.monotonic() + budget_s
    seen, last = None, None
    if settle_s:
        # The module answers the reset first and restarts a moment later.
        await asyncio.sleep(settle_s)
    while True:
        try:
            async with connect() as conn:
                seen = await boot_state(conn)
            if done(seen):
                return seen, None
        except (OSError, asyncio.TimeoutError, RuntimeError, SMPClientException,
                SMPTransportDisconnected, ComputeError) as exc:
            last = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        if time.monotonic() >= deadline:
            return seen, last
        await asyncio.sleep(1.0)


async def promote(conn: Connection):
    """Retry the copy of the running image into slot 0. Returns the boot state."""
    resp = await _ask(conn, g.promote(), "promote", check_rc=False)
    boot = await boot_state(conn)
    if resp.rc:
        raise DeviceError(f"the promotion failed: {rc_text(resp.rc)}")
    if not boot.promoted:
        raise DeviceError("the module accepted the promotion but still reports it unfinished "
                          f"({rc_text(boot.promote_rc)})")
    return boot
