# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Telling a HealthyPi 6, its bootloader and a Compute module apart.

The case that matters: `fw recover` writes slot 0 of whatever it is pointed at,
so it must never mistake another device for a HealthyPi 6 in recovery.
"""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("smpclient", reason="the device stack is not installed")
pytest.importorskip("cryptography", reason="signing needs cryptography")

from healthypi import fw  # noqa: E402
from healthypi.fw import recovery  # noqa: E402
from healthypi.fw.errors import UpdateError  # noqa: E402
from healthypi.fw.update import Target  # noqa: E402
from healthypi.transport import serial_smp  # noqa: E402
from healthypi.transport.identity import Device, identify  # noqa: E402

from smp_fake import ENOTSUP, READ, WRITE, FakeMcubootRecovery, FakeSMPDevice, Silence  # noqa: E402
from test_fw import bundle_path, key  # noqa: E402,F401  (fixtures)

INFO = {"sn": "x", "fw": "1.1.4", "gv": 1, "br": "v5", "hw": b"\x00", "m4fw": "", "espfw": "",
        "up": 1}


class HealthyPi6(FakeSMPDevice):
    """The application. ``reply`` is what its device_info handler returns."""

    def __init__(self, reply):
        super().__init__()
        self.reply = reply

    def handle(self, op, group, cmd, body):
        if (group, cmd) == (0, 0):
            return {"r": body["d"]}
        if group == 64:
            return self.reply
        if (op, group, cmd) == (WRITE, 1, 1):
            return {"off": body["off"] + len(body["data"])}
        return {"rc": ENOTSUP}


class Compute(HealthyPi6):
    """A Compute module: no group 64, and it *would* accept an image upload."""

    def __init__(self, reply=None):
        super().__init__(reply or {"slot": 0, "confirmed": True, "fw": "2.0.2",
                                   "promoted": True, "promote_rc": 0})

    def handle(self, op, group, cmd, body):
        if group == 64:
            return {"rc": ENOTSUP}
        if (op, group, cmd) == (READ, 65, 5):
            return self.reply
        return super().handle(op, group, cmd, body)


class Mute(FakeSMPDevice):
    def handle(self, *a):
        raise Silence


APP_REPLIES = {
    "success": INFO,
    "unknown schema": {"something": "else"},
    "group error": {"err": {"group": 64, "rc": 257}},
    "protocol error": {"rc": 11},
}


@pytest.mark.parametrize("reply", APP_REPLIES.values(), ids=APP_REPLIES.keys())
def test_any_group64_handler_is_a_healthypi(reply):
    assert asyncio.run(identify(HealthyPi6(reply).connection())) is Device.HEALTHYPI6


@pytest.mark.parametrize("reply", [None, {"slot": 0, "new": 1}, {"rc": 1},
                                   {"err": {"group": 65, "rc": 2}}])
def test_any_group65_handler_is_a_compute_module(reply):
    assert asyncio.run(identify(Compute(reply).connection())) is Device.COMPUTE


def test_the_bootloader_is_neither():
    assert asyncio.run(identify(FakeMcubootRecovery().connection())) is Device.OTHER
    assert asyncio.run(identify(Mute().connection())) is Device.SILENT


# ------------------------------------------------------------- fw recover ---


@pytest.fixture
def recover(monkeypatch, bundle_path, key):  # noqa: F811
    async def confirmed(*a):
        pass

    monkeypatch.setattr(recovery, "_confirm", confirmed)

    def run(dev):
        async def connect(port=None, **kw):
            return dev.connection(port)

        monkeypatch.setattr(serial_smp, "connect", connect)
        asyncio.run(recovery.recover(fw.Bundle(bundle_path), Target(port="/dev/fake"),
                                     pubkey=key, log=lambda m: None))

    return run


def test_recover_writes_the_real_bootloader(recover):
    dev = FakeMcubootRecovery()
    recover(dev)
    assert bytes(dev.image) == b"\xa5" * 4096
    assert dev.log[-1][:3] == (WRITE, 0, 5)      # and resets it


def test_recover_refuses_a_compute_module(recover):
    dev = Compute()
    with pytest.raises(UpdateError, match="HealthyLink Compute module"):
        recover(dev)
    assert not [e for e in dev.log if e[0] == WRITE]


@pytest.mark.parametrize("reply", APP_REPLIES.values(), ids=APP_REPLIES.keys())
def test_recover_refuses_a_running_healthypi(recover, reply):
    """Including one whose device_info *fails*: that used to read as the bootloader."""
    dev = HealthyPi6(reply)
    with pytest.raises(UpdateError, match="is the APPLICATION"):
        recover(dev)
    assert not [e for e in dev.log if e[0] == WRITE]


# ------------------------------------------------------------- autodetect ---


@pytest.fixture
def plugged_in(monkeypatch):
    real = serial_smp.SMPClient

    def plug(**devs):
        monkeypatch.setattr(serial_smp, "candidates", lambda: list(devs))
        monkeypatch.setattr(serial_smp, "SMPClient",
                            lambda transport, port, **kw: real(devs[port], port, **kw))

    return plug


def detect(want=None):
    return asyncio.run(serial_smp.autodetect(want=want))


def test_autodetect_picks_the_right_device(plugged_in):
    plugged_in(cdc0=Mute(), module=Compute(), hpi=HealthyPi6(INFO))
    assert detect() == "hpi"
    assert detect(Device.COMPUTE) == "module"


def test_autodetect_never_returns_the_wrong_product(plugged_in):
    plugged_in(module=Compute())
    with pytest.raises(serial_smp.NoDeviceError, match="module is a HealthyLink Compute"):
        detect()
    plugged_in(hpi=HealthyPi6(INFO))
    with pytest.raises(serial_smp.NoDeviceError, match="hpi is a HealthyPi 6"):
        detect(Device.COMPUTE)


def test_autodetect_still_finds_recovery_but_prefers_an_application(plugged_in):
    plugged_in(boot=FakeMcubootRecovery(), module=Compute())
    assert detect() == "boot"
    with pytest.raises(serial_smp.NoDeviceError):
        plugged_in(boot=FakeMcubootRecovery())
        detect(Device.COMPUTE)
    plugged_in(boot=FakeMcubootRecovery(), hpi=HealthyPi6(INFO))
    assert detect() == "hpi"
