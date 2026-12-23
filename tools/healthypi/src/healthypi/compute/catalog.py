# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""MCUmgr group 65 -- what a HealthyLink Compute module answers.

Stdlib-only, like :mod:`healthypi.smp.catalog`. The wire classes are generated
from this in :mod:`healthypi.compute.group65`.
"""

from __future__ import annotations

from smpgroup import Command, Field, Group, Op, T

#: MGMT_GROUP_ID_PERUSER + 1. A HealthyPi 6 answers group 64 and not this one.
GROUP_ID = 65

COMMANDS: tuple[Command, ...] = (
    Command(
        5,
        "boot",
        (Op.READ,),
        response=(
            Field("slot", T.UINT, "slot this image booted from"),
            Field("confirmed", T.BOOL, "the running image is confirmed"),
            Field("fw", T.TSTR, "firmware version, major.minor.patch"),
            Field("promoted", T.BOOL, "slot 0 holds the running image"),
            Field("promote_rc", T.INT, "result of the last promotion, 0 or -errno"),
            Field(
                "bootinfo",
                T.BOOL,
                "present (as false) only when `slot` is NOT real: a development "
                "build with no bootloader to ask. Test for the key, not its value",
                optional=True,
            ),
        ),
        doc="Running slot, confirmation and promotion state.",
    ),
)

HLC_GROUP = Group(
    group_id=GROUP_ID,
    name="hlc",
    commands=COMMANDS,
    doc="HealthyLink Compute model registry and boot state",
)
