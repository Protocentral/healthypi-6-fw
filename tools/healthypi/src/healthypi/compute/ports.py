# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Find a HealthyLink Compute module's two USB serial ports.

The module is one USB device with two CDC ports:

* the first carries HLink (:mod:`healthypi.compute.link`);
* the second carries MCUmgr SMP (:mod:`healthypi.compute.device`).

Both speak a framed binary protocol and neither understands the other's, so the
order matters and is taken from the USB interface number.
"""

from __future__ import annotations

import re

from .errors import ComputeError

#: USB ids a module can enumerate with. The present one is ST's generic CDC id,
#: which other ST devices use too -- hence the refusals below when the match is
#: ambiguous. Add new ids here and keep the old ones, for modules in the field.
USB_IDS: tuple[tuple[int, int], ...] = ((0x0483, 0x5740),)

#: What a HealthyPi 6 enumerates with: a release build and a development build.
_HEALTHYPI_VIDS = (0x1209, 0x2FE3)


def _comports() -> list:
    try:
        from serial.tools import list_ports
    except ImportError as exc:
        raise ComputeError(
            "the device stack is not installed. "
            "Run: pip install 'protocentral-healthypi[compute]'",
            4,
        ) from exc
    return list(list_ports.comports())


def interface_key(port) -> tuple[int, str]:
    """A sort key that puts one module's ports in USB interface order.

    The two ports share a VID, a PID and a serial number, so only the interface
    number tells them apart, and pyserial exposes that differently per host:

    * Linux: ``location`` ends in ``:<config>.<interface>``, e.g. ``1-1:1.2``.
    * macOS: ``location`` is the same for both, but the driver ends the device
      name with the interface number.

    A CDC function occupies two interfaces, so the numbers are not 0 and 1.
    Compare them; do not look for a particular one.
    """
    loc = getattr(port, "location", None) or ""
    m = re.search(r":\d+\.(\d+)$", loc) or re.search(r"(\d+)$", port.device or "")
    if m:
        return (int(m.group(1)), port.device)
    return (1 << 30, port.device or "")


def find_module_ports() -> list:
    """Every serial port whose USB id is a module's, in USB interface order."""
    ports = _comports()
    found = [p for p in ports if (p.vid, p.pid) in USB_IDS]
    if not found:
        listing = "\n".join(f"    {p.device}  {p.description}" for p in ports)
        ids = ", ".join(f"{v:04x}:{p:04x}" for v, p in USB_IDS)
        raise ComputeError(
            f"no HealthyLink Compute module found (USB id {ids}).\n"
            f"  Ports on this machine:\n{listing or '    (none)'}\n"
            "  Connect the module's own USB cable: the HealthyPi 6 cable does not "
            "carry it. Or pass --port.",
            3,
        )
    return sorted(found, key=interface_key)


def _refuse_ambiguous(ports: list) -> None:
    if len(ports) > 2:
        names = "\n".join(f"    {p.device}  {p.description}" for p in ports)
        raise ComputeError(
            f"{len(ports)} ports match a module's USB id, so which one to use is "
            "ambiguous: there is more than one module, or another ST device with "
            f"the same id. Pass --port.\n{names}",
            3,
        )


def refuse_healthypi(port: str) -> None:
    """Refuse a port that USB says is a HealthyPi 6.

    The HLink port cannot be identified by asking, so this is the only check an
    explicit ``--port`` gets there. A port USB knows nothing about passes.
    """
    wanted = port.replace("/dev/tty.", "/dev/cu.")
    for p in _comports():
        if (
            p.device == wanted
            and p.vid in _HEALTHYPI_VIDS
            and (p.vid, p.pid) not in USB_IDS
        ):
            raise ComputeError(
                f"{port} is a HealthyPi 6, not a HealthyLink Compute module. "
                "Nothing was sent. `healthypi compute` uses the module's own USB "
                "cable.",
                2,
            )


def find_link_port(explicit: str | None = None) -> str:
    """The module's HLink port: its first."""
    if explicit:
        refuse_healthypi(explicit)
        return explicit
    ports = find_module_ports()
    _refuse_ambiguous(ports)
    return ports[0].device


def find_smp_port(explicit: str | None = None) -> str:
    """The module's SMP port: its second.

    With ``explicit`` the caller must still identify the device over SMP, which
    :func:`healthypi.compute.device.require_module` does.
    """
    if explicit:
        return explicit
    ports = find_module_ports()
    _refuse_ambiguous(ports)
    if len(ports) == 1:
        raise ComputeError(
            f"only one port ({ports[0].device}) matches a module's USB id, and SMP "
            "is on the second. The module's firmware may be too old to have one, or "
            "this is another ST device. Pass --port if you know which port it is.",
            3,
        )
    return ports[1].device
