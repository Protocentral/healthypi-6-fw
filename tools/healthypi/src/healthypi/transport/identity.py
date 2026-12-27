# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Which device is on the other end of an SMP port?

A HealthyPi 6 and a HealthyLink Compute module both answer ``os echo``, and both
accept a stock MCUmgr image upload, so neither can be used to tell them apart.
Their custom groups can:

* group 64 answers  -> a HealthyPi 6 running its application;
* group 65 answers  -> a HealthyLink Compute module;
* neither           -> MCUboot serial recovery, or some other SMP device.

"Answers" does not mean "succeeds". Zephyr's MCUmgr and MCUboot's serial
recovery both reply to a group they do not have with a bare ``{"rc": 8}``
(ENOTSUP). Only that reply means the group is absent. Any other error comes
from a handler, and a handler exists only if the group does.

Ask this **before** writing anything: the wrong answer sends one device's
firmware to the other.
"""

from __future__ import annotations

import asyncio
from enum import Enum

from smpgroup.build import is_error

from .serial_smp import Connection, UnparseableReplyError

#: MGMT_ERR_ENOTSUP
_ENOTSUP = 8

#: Both probes are plain register-style reads. 3 s is what `fw recover` has
#: always allowed.
PROBE_TIMEOUT_S = 3.0


class Device(Enum):
    HEALTHYPI6 = "HealthyPi 6"
    COMPUTE = "HealthyLink Compute module"
    #: speaks SMP and has neither group: MCUboot recovery looks like this
    OTHER = "unidentified SMP device"
    #: answered neither probe at all
    SILENT = "no answer"


async def _has_group(conn: Connection, req, timeout_s: float) -> bool | None:
    """True/False, or None if the port did not answer."""
    try:
        resp = await conn.request(req, timeout_s=timeout_s)
    except UnparseableReplyError:
        return True  # a reply that is not {"rc": 8} came from a real handler
    except (TimeoutError, asyncio.TimeoutError):
        return None
    if not is_error(resp) or getattr(resp, "err", None) is not None:
        return True
    return int(resp.rc) != _ENOTSUP


async def identify(conn: Connection, *, timeout_s: float = PROBE_TIMEOUT_S) -> Device:
    """Identify the device by its custom group. Read-only."""
    from ..compute.group65 import g as g65
    from ..smp.group64 import g as g64

    hpi = await _has_group(conn, g64.device_info(), timeout_s)
    if hpi:
        return Device.HEALTHYPI6
    compute = await _has_group(conn, g65.boot(), timeout_s)
    if compute:
        return Device.COMPUTE
    if hpi is None and compute is None:
        return Device.SILENT
    return Device.OTHER
