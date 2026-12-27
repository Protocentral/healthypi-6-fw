# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""MCUmgr group 65 -- what a HealthyLink Compute module answers.

Stdlib-only, like :mod:`healthypi.smp.catalog`. The wire classes are generated
from this in :mod:`healthypi.compute.group65`, and ``tests/test_compute_drift.py``
checks it against the module's firmware when given a checkout.

Reading ``rc`` in these replies
-------------------------------

Every write except ``rescan`` answers ``{"rc": int}`` with SMP status *success*,
and the number has two meanings:

* negative -- the request was fine and the module could not do it: an errno
  from the engine or the file system;
* positive -- a protocol error (``MGMT_ERR``: 3 bad request, 5 no such model,
  6 the model is active). MCUmgr sends those as the same bare ``{"rc": n}``, so
  it parses as this success reply too.

Any non-zero ``rc`` is therefore a failure, whatever the reply's type says.
:mod:`healthypi.compute.device` checks it for every command.
"""

from __future__ import annotations

from smpgroup import Command, Field, Group, Op, T

#: MGMT_GROUP_ID_PERUSER + 1. A HealthyPi 6 answers group 64 and not this one.
GROUP_ID = 65

R, W = Op.READ, Op.WRITE

#: Commands that install a model or touch the flash. The module itself gives up
#: on an activation after 20 s, so its answer always arrives inside this.
SLOW_TIMEOUT_S = 30.0
#: Promotion copies the image into slot 0 and erases slot 1.
PROMOTE_TIMEOUT_S = 90.0

_NAME = Field("name", T.TSTR, "model name, as `list` reports it")
_RC = Field("rc", T.INT, "0, a negative errno, or a positive MGMT_ERR")
_TENSOR = (
    Field("shape", T.LIST, "dimensions", item=T.UINT),
    Field("dtype", T.TSTR, "s8, u8, s16 or f32"),
    Field("scale", T.FLOAT, "quantisation scale"),
    Field("zp", T.INT, "quantisation zero point"),
)

COMMANDS: tuple[Command, ...] = (
    Command(
        0,
        "list",
        (R,),
        response=(
            Field(
                "models",
                T.LIST,
                "installed packages",
                nested=(
                    Field("name", T.TSTR),
                    Field("version", T.TSTR),
                    Field("size", T.UINT, "package size, bytes"),
                    Field("active", T.BOOL),
                ),
            ),
            Field("active", T.TSTR, "active model, empty when there is none"),
        ),
        doc="Installed models.",
    ),
    Command(
        1,
        "info",
        (R,),
        request=(_NAME,),
        response=(
            Field("name", T.TSTR),
            Field("version", T.TSTR),
            Field("rt_ver", T.TSTR, "NPU runtime the model was generated for"),
            Field("inputs", T.LIST, "empty unless the model is active", nested=_TENSOR),
            Field("outputs", T.LIST, "empty unless the model is active", nested=_TENSOR),
            Field("labels", T.LIST, "empty unless the model is active", item=T.TSTR),
        ),
        doc="One model. Tensors and labels are known only for the active one.",
    ),
    Command(
        2,
        "activate",
        (W,),
        request=(_NAME,),
        response=(_RC,),
        doc="Install a model on the NPU. The choice persists across resets.",
        meta={"timeout_s": SLOW_TIMEOUT_S},
    ),
    Command(
        3,
        "deactivate",
        (W,),
        response=(_RC,),
        doc="Uninstall the active model; 0 when there was none.",
        meta={"timeout_s": SLOW_TIMEOUT_S},
    ),
    Command(
        4,
        "stats",
        (R,),
        response=(
            Field("runs", T.UINT, "inferences since activation"),
            Field("us_min", T.UINT),
            Field("us_avg", T.UINT),
            Field("us_max", T.UINT),
            Field(
                "link",
                T.MAP,
                "HLink counters",
                nested=(
                    Field("rx", T.UINT),
                    Field("tx", T.UINT),
                    Field("crc_err", T.UINT),
                    Field("dispatch_err", T.UINT),
                ),
            ),
        ),
        doc="Inference count and latency; the timings are 0 until something has run.",
    ),
    Command(
        5,
        "boot",
        (R,),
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
    Command(
        6,
        "rescan",
        (W,),
        response=(Field("count", T.UINT, "packages found"),),
        doc="Re-read the model folder; needed after a file upload.",
        meta={"timeout_s": SLOW_TIMEOUT_S},
    ),
    Command(
        7,
        "rm",
        (W,),
        request=(_NAME,),
        response=(_RC,),
        doc="Delete a model, or an unreadable package by its file name.",
        meta={"timeout_s": SLOW_TIMEOUT_S},
    ),
    Command(
        8,
        "promote",
        (W,),
        response=(_RC,),
        doc="Retry copying a running slot-1 image into slot 0.",
        meta={"timeout_s": PROMOTE_TIMEOUT_S},
    ),
)

HLC_GROUP = Group(
    group_id=GROUP_ID,
    name="hlc",
    commands=COMMANDS,
    doc="HealthyLink Compute model registry and boot state",
)
