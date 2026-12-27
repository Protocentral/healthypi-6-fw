# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Wire classes for group 65, generated from :mod:`healthypi.compute.catalog`.

Needs the SMP stack: ``pip install 'protocentral-healthypi[device]'``.
"""

from __future__ import annotations

from smpgroup.build import build, is_error

from .catalog import HLC_GROUP

g = build(HLC_GROUP)

__all__ = ["HLC_GROUP", "g", "is_error"]
