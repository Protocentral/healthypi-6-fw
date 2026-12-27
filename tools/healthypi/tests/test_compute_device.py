# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Managing a Compute module over SMP, against a scripted module.

The fake follows the firmware's slot rules rather than a transcript: slot 1 is
the staging slot, an update boots and confirms there, and promotion copies it
into slot 0. Tests state the world and assert on what the module ended up with.
It answers real CBOR under the real ``smpclient``, so what reads as an error is
the client's decision, not the test's.
"""

from __future__ import annotations

import asyncio
import contextlib
import struct
from types import SimpleNamespace

import pytest

pytest.importorskip("smpclient")

from smp_fake import ENOTSUP, READ, WRITE, FakeMcubootRecovery, FakeSMPDevice, Silence

from healthypi.compute import device, hlm, mcuboot
from healthypi.compute.errors import ComputeError
from healthypi.transport.serial_smp import catalog_timeout

HLC, IMG, OS, FS = 65, 1, 0, 8
NO_FREE_SLOT, IS_NEWER, ALREADY_PENDING = 9, 27, 28


def make_image(version=(1, 2, 3, 4), payload=b"\x11" * 64, sha=b"\x5a" * 32,
               magic=mcuboot.IMAGE_MAGIC, protected=b"") -> bytes:
    """A synthetic signed image: header, payload, TLV areas."""
    header = struct.pack(
        "<IIHHII", magic, 0x34000000, 32, len(protected), len(payload), 0
    ) + struct.pack("<BBHI", *version) + b"\x00" * 4
    out = bytearray(header + payload)
    if protected:
        out += struct.pack("<HH", 0x6908, 4 + len(protected)) + protected
    tlv = struct.pack("<HH", 0x10, len(sha)) + sha
    return bytes(out + struct.pack("<HH", 0x6907, 4 + len(tlv)) + tlv)


class FakeModule(FakeSMPDevice):
    OLD_FW = "1.0.0"

    def __init__(self, *, slot=0, promoted=True, promote_rc=0, fw=OLD_FW, bootinfo=None,
                 slot1_dirty=False, refuse_code=NO_FREE_SLOT, erase_works=True,
                 boots_new=True, confirms=True, promotion_works=True):
        super().__init__()
        self.slot, self.promoted, self.promote_rc, self.fw = slot, promoted, promote_rc, fw
        self.bootinfo = bootinfo
        self.slot1_dirty, self.refuse_code, self.erase_works = slot1_dirty, refuse_code, erase_works
        self.boots_new, self.confirms = boots_new, confirms
        self.promotion_works = promotion_works
        self.staged = bytearray()
        self.tested_hash = None
        self.erases = self.resets = 0
        self.files: dict[str, bytearray] = {}
        self.models: dict[str, dict] = {}
        self.active = ""

    def boot(self):
        reply = {
            "slot": self.slot,
            "confirmed": self.confirms if self.slot == 1 else True,
            "fw": self.fw,
            "promoted": self.promoted,
            "promote_rc": self.promote_rc,
        }
        if self.bootinfo is not None:
            reply["bootinfo"] = self.bootinfo
        return reply

    def reset(self):
        self.resets += 1
        if not self.boots_new or self.tested_hash is None:
            return  # reverted: nothing changes
        self.slot = 1
        self.fw = "%d.%d.%d" % mcuboot.parse_image(bytes(self.staged)).version[:3]
        self.promoted = self.confirms and self.promotion_works
        self.promote_rc = 0 if self.promotion_works else -5
        if self.promoted:
            self.slot = 0

    def handle(self, op, group, cmd, body):
        key = (op, group, cmd)
        if key == (READ, HLC, 5):
            return self.boot()
        if key == (WRITE, OS, 0):
            return {"r": body["d"]}
        if key == (WRITE, OS, 5):
            self.reset()
            return {}
        if key == (WRITE, IMG, 5):
            self.erases += 1
            self.slot1_dirty = self.slot1_dirty and not self.erase_works
            return {}
        if key == (WRITE, IMG, 1):
            return self.image_upload(body)
        if key == (WRITE, IMG, 0):
            self.tested_hash = body["hash"]
            return {"images": []}
        if key == (WRITE, FS, 0):
            data = self.files.setdefault(body["name"], bytearray())
            if body["off"] == 0:
                data.clear()
            data += body["data"]
            return {"off": len(data)}
        if group == HLC:
            return self.registry(op, cmd, body)
        return {"rc": ENOTSUP}

    def image_upload(self, body):
        if self.slot1_dirty:
            return {"err": {"group": IMG, "rc": self.refuse_code}}
        if body["off"] == 0:
            self.staged.clear()
        self.staged += body["data"]
        return {"off": len(self.staged)}

    def registry(self, op, cmd, body):
        if cmd == 6:
            for name, data in self.files.items():
                h = hlm.parse(bytes(data))
                self.models[h.model_name] = {
                    "name": h.model_name, "version": h.model_ver, "size": len(data), "file": name,
                }
            return {"count": len(self.models)}
        if cmd == 0:
            rows = [{k: m[k] for k in ("name", "version", "size")} | {"active": n == self.active}
                    for n, m in self.models.items()]
            return {"models": rows, "active": self.active}
        if cmd == 2:
            if body["name"] not in self.models:
                return {"rc": -2}  # an SMP success that says ENOENT
            self.active = body["name"]
            return {"rc": 0}
        if cmd == 3:
            self.active = ""
            return {"rc": 0}
        if cmd == 7:
            if body["name"] == self.active:
                return {"rc": 6}
            return {"rc": 0} if self.models.pop(body["name"], None) else {"rc": 5}
        if cmd == 8:
            if not self.promotion_works:
                return {"rc": -5}
            self.slot, self.promoted, self.promote_rc = 0, True, 0
            return {"rc": 0}
        return {"rc": ENOTSUP}

    @property
    def writes(self):
        """Requests that change something: everything but reads and echo."""
        return [(g, c) for op, g, c, _ in self.log if op == WRITE and (g, c) != (OS, 0)]


@pytest.fixture(autouse=True)
def fast_clock(monkeypatch):
    """Sleeping advances the clock, so polls end after the right number of tries."""
    now = [0.0]

    async def sleep(s):
        now[0] += max(s, 0.5)

    monkeypatch.setattr(device, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(
        device, "asyncio", SimpleNamespace(sleep=sleep, TimeoutError=asyncio.TimeoutError)
    )


NEW = make_image((1, 1, 0, 0), payload=b"\x22" * 900)


def update(module, blob=NEW, **kw):
    log: list[str] = []

    @contextlib.asynccontextmanager
    async def connect():
        yield module.connection()

    kw.setdefault("wait_s", 5.0)
    kw.setdefault("promote_wait_s", 5.0)
    result = asyncio.run(device.update_firmware(connect, blob, log=log.append, **kw))
    return result, "\n".join(log)


def refused(module, blob=NEW, **kw) -> ComputeError:
    with pytest.raises(ComputeError) as e:
        update(module, blob, **kw)
    return e.value


def run(module, fn, *args, **kw):
    return asyncio.run(fn(module.connection(), *args, **kw))


# --- the image file ----------------------------------------------------------


def test_image_version_and_hash():
    img = mcuboot.parse_image(make_image())
    assert (img.version, img.version_str, img.sha256) == ((1, 2, 3, 4), "1.2.3+4", b"\x5a" * 32)
    assert (img.hdr_size, img.img_size) == (32, 64)
    assert mcuboot.parse_image(make_image((2, 0, 1, 0))).version_str == "2.0.1"


def test_image_hash_after_a_protected_tlv_area():
    img = mcuboot.parse_image(make_image(protected=b"\xde\xad\xbe\xef" * 4))
    assert img.sha256 == b"\x5a" * 32


@pytest.mark.parametrize(
    "blob, text",
    [
        (make_image(magic=0xDEADBEEF), "not an MCUboot image"),
        (make_image(magic=mcuboot.STM32_HEADER_MAGIC), "STM2"),
        (b"\x00" * 8, "too short"),
        (make_image()[:96], "no hash"),
    ],
)
def test_a_wrong_file_never_reaches_the_module(blob, text):
    module = FakeModule()
    assert text in str(refused(module, blob))
    assert module.log == []


def test_version_match_is_exact():
    img = mcuboot.parse_image(make_image((2, 0, 2, 99)))
    assert device.version_matches("2.0.2", img)
    assert device.version_matches("hlc 2.0.2+99", img)
    for other in ("2.0.21", "12.0.2", "2.0.3", "", "2.0", "2.0.2.1"):
        assert not device.version_matches(other, img), other


# --- the wrong device --------------------------------------------------------


class FakeHealthyPi6(FakeSMPDevice):
    def handle(self, op, group, cmd, body):
        if group == 64:
            return {"err": {"group": 64, "rc": 3}}  # refuses, so it exists
        if group in (OS, IMG):
            return {"off": 0}
        return {"rc": ENOTSUP}


@pytest.mark.parametrize(
    "other, code",
    [(FakeHealthyPi6, 2), (FakeMcubootRecovery, 2)],
)
def test_nothing_is_written_to_another_device(other, code):
    dev = other()
    assert refused(dev).code == code
    assert not [entry for entry in dev.log if entry[0] == WRITE]


def test_a_silent_port_is_no_answer_rather_than_a_refusal():
    class Mute(FakeSMPDevice):
        def handle(self, *a):
            raise Silence

    assert refused(Mute()).code == 3


# --- fw update ---------------------------------------------------------------


def test_update_and_promotion():
    module = FakeModule()
    result, _ = update(module)
    assert (result.version, result.previous, result.installed) == ("1.1.0", "1.0.0", True)
    assert bytes(module.staged) == NEW
    assert module.tested_hash == mcuboot.parse_image(NEW).sha256
    assert (module.resets, module.erases, module.promoted) == (1, 0, True)


def test_the_upload_leaves_the_slot_to_the_module():
    """`image` 0 means "you choose", which is slot 1; any other value names a slot."""
    module = FakeModule()
    update(module)
    assert module.uploads and {u.get("image", 0) for u in module.uploads} == {0}
    assert not any(u.get("upgrade") for u in module.uploads)


@pytest.mark.parametrize(
    "state, text",
    [
        (dict(slot=1, promoted=False, promote_rc=-5), "compute fw promote"),
        (dict(slot=1, promoted=True), "Reset the module"),
        (dict(slot=0, promoted=False, promote_rc=-5), "compute fw promote"),
        (dict(slot=7), "not 0 or 1"),
        (dict(bootinfo=False), "development build"),
        (dict(fw="1.1.0"), "never run"),
        (dict(fw="1.1.1"), "never run"),
        (dict(fw="2.0.0"), "never run"),
    ],
)
def test_refused_before_anything_is_written(state, text):
    module = FakeModule(**state)
    assert text in str(refused(module))
    assert module.writes == []


def test_a_dirty_slot_is_erased_and_the_upload_retried_once():
    module = FakeModule(slot1_dirty=True)
    _, log = update(module)
    assert module.erases == 1
    assert bytes(module.staged) == NEW
    assert "Erasing" in log


@pytest.mark.parametrize("code, name", [(IS_NEWER, "NEWER"), (ALREADY_PENDING, "PENDING")])
def test_another_refusal_is_not_erased_away(code, name):
    module = FakeModule(slot1_dirty=True, refuse_code=code)
    assert name in str(refused(module)).upper()
    assert (module.erases, module.resets) == (0, 0)


def test_a_bare_rc_is_not_acted_on():
    """rc 6 covers several refusals, so it is no reason to erase."""

    class V1(FakeModule):
        def image_upload(self, body):
            return {"rc": 6}

    module = V1()
    refused(module)
    assert (module.erases, module.resets) == (0, 0)


def test_the_same_code_from_another_group_is_not_acted_on():
    class Hook(FakeModule):
        def image_upload(self, body):
            return {"err": {"group": HLC, "rc": NO_FREE_SLOT}}

    module = Hook()
    refused(module)
    assert module.erases == 0


def test_gives_up_after_one_retry():
    module = FakeModule(slot1_dirty=True, erase_works=False)
    refused(module)
    assert (module.erases, module.resets) == (1, 0)


def test_a_revert_is_reported_plainly():
    err = str(refused(FakeModule(boots_new=False)))
    assert "DID NOT TAKE" in err and "reverted" in err and "1.0.0" in err
    # The module looks the same after a bad signature, so the message names both.
    assert "rejected" in err and "signed" in err


def test_booted_but_unconfirmed():
    assert "NOT confirmed" in str(refused(FakeModule(confirms=False)))


def test_a_failed_promotion_is_reported_with_its_rc():
    err = str(refused(FakeModule(promotion_works=False)))
    assert "EIO (rc -5)" in err and "compute fw promote" in err


def test_a_promotion_that_takes_a_while_is_waited_for():
    class Slow(FakeModule):
        reads = 0

        def boot(self):
            reply = super().boot()
            if self.resets:
                self.reads += 1
                reply["promoted"] = self.reads > 3
            return reply

    module = Slow()
    update(module)
    assert module.reads > 3


def test_a_module_that_never_comes_back():
    class Dead(FakeModule):
        def handle(self, *a):
            if self.resets:
                raise Silence
            return super().handle(*a)

    err = refused(Dead())
    assert err.code == 3 and "did not answer" in str(err)


def test_the_port_may_vanish_and_return_during_the_reset():
    module = FakeModule()
    opens = []

    @contextlib.asynccontextmanager
    async def connect():
        opens.append(1)
        if 2 <= len(opens) <= 3:
            raise OSError("no such port")
        yield module.connection()

    result = asyncio.run(device.update_firmware(connect, NEW, wait_s=20.0))
    assert result.installed and len(opens) == 4


def test_no_reset_stops_after_marking_for_test():
    module = FakeModule()
    result, _ = update(module, reset=False)
    assert not result.installed
    assert module.resets == 0 and module.tested_hash is not None


def test_promote():
    module = FakeModule(slot=1, promoted=False, promote_rc=-5)
    assert run(module, device.promote).promoted
    module = FakeModule(slot=1, promoted=False, promote_rc=-5, promotion_works=False)
    with pytest.raises(ComputeError, match=r"failed: EIO \(rc -5\)"):
        run(module, device.promote)


# --- models ------------------------------------------------------------------


def package(name="beats", binary=b"\x07" * 700):
    return hlm.pack(binary, model_name=name, model_ver="1.0.0", rt_ver=(1, 1, 3, 275), created=0)


def test_push_uploads_rescans_and_activates_by_the_package_name():
    """The file may be called anything; the module knows the model by its header."""
    module = FakeModule()
    blob = package("beats")
    pushed = run(module, device.push_model, blob, "my-file", activate_it=True)
    assert bytes(module.files["/lfs/models/my-file.hlm"]) == blob
    assert module.active == "beats" == pushed.model_name
    assert pushed.installed == 1


@pytest.mark.parametrize("stem", ["../cfg/hlc", "a/b", "", ".hidden", "x y"])
def test_push_refuses_a_name_that_is_not_a_plain_file(stem):
    module = FakeModule()
    with pytest.raises(ComputeError):
        run(module, device.push_model, package(), stem)
    assert module.log == []


def test_push_refuses_a_broken_package_before_writing():
    module = FakeModule()
    blob = bytearray(package())
    blob[-1] ^= 1
    with pytest.raises(hlm.HlmError, match="CRC32"):
        run(module, device.push_model, bytes(blob), "beats")
    assert module.log == []


def test_push_reports_a_refused_file():
    class Full(FakeModule):
        def handle(self, op, group, cmd, body):
            if group == FS:
                return {"err": {"group": FS, "rc": 10}}
            return super().handle(op, group, cmd, body)

    module = Full()
    with pytest.raises(ComputeError, match="upload failed.*10"):
        run(module, device.push_model, package(), "beats", activate_it=True)
    assert (WRITE, HLC, 2) not in {(op, g, c) for op, g, c, _ in module.log}


def test_a_negative_rc_inside_a_success_is_a_failure():
    with pytest.raises(ComputeError, match=r"ENOENT \(rc -2\)"):
        run(FakeModule(), device.activate, "nope")


def test_a_positive_rc_is_a_failure_too():
    module = FakeModule()
    run(module, device.push_model, package(), "beats", activate_it=True)
    with pytest.raises(ComputeError, match="the model is active"):
        run(module, device.remove_model, "beats")
    with pytest.raises(ComputeError, match="no such model"):
        run(module, device.remove_model, "other")
    run(module, device.deactivate)
    run(module, device.remove_model, "beats")
    assert run(module, device.list_models).models == []


def test_ping():
    assert run(FakeModule(), device.ping) >= 0


# --- timeouts ----------------------------------------------------------------


def test_slow_commands_get_the_catalogs_timeout():
    from healthypi.compute.group65 import g
    from healthypi.smp.group64 import g as g64

    assert catalog_timeout(g.activate(name="x")) == 30.0
    assert catalog_timeout(g.promote()) == 90.0
    assert catalog_timeout(g.boot()) is None
    assert catalog_timeout(g64.device_info()) is None
