# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""``healthypi compute``: wiring, exit codes and output, over fake modules."""

from __future__ import annotations

import contextlib
import json

import pytest

from healthypi.cli.main import build_parser, main

LEAVES = [
    "ping", "stats", "boot",
    "model list", "model info x", "model push x", "model activate x", "model deactivate", "model rm x",
    "fw update --image x", "fw promote",
    "link ping", "link info", "link status", "link models", "link activate x", "link deactivate",
    "link run --testset x", "link stream --synthetic 5",
    "package inspect x", "package pack x", "package build x --sdk y", "package doctor",
]


@pytest.mark.parametrize("line", LEAVES)
def test_every_verb_parses_and_takes_json(line):
    args = build_parser().parse_args(["compute", *line.split(), "--json"])
    assert args.json and callable(args.func)
    if not line.startswith("package"):
        assert args.port is None


@pytest.mark.parametrize("line", ["", "model", "fw", "link", "package"])
def test_a_group_alone_prints_its_help(line, capsys):
    assert main(["compute", *line.split()]) == 1
    assert f"healthypi compute {line}".strip() in capsys.readouterr().out


def test_the_help_says_which_cable(capsys):
    main(["compute"])
    assert "OWN USB cable" in " ".join(capsys.readouterr().out.split())


@pytest.fixture
def smp(monkeypatch):
    """Point the SMP verbs at a fake module; returns a function to set it."""
    pytest.importorskip("smpclient")
    from healthypi.compute import ports
    from healthypi.transport import serial_smp

    def use(dev):
        @contextlib.asynccontextmanager
        async def session(port, **kw):
            assert kw["frame_size"] == 256
            yield dev.connection(port)

        monkeypatch.setattr(ports, "find_smp_port", lambda explicit=None: explicit or "/dev/smp")
        monkeypatch.setattr(serial_smp, "session", session)
        return dev

    return use


def run(capsys, *argv) -> tuple[int, dict]:
    code = main(["compute", *argv, "--json"])
    return code, json.loads(capsys.readouterr().out or "null")


def test_models_from_push_to_removal(smp, capsys, tmp_path):
    from test_compute_device import FakeModule, package

    smp(FakeModule())
    path = tmp_path / "file-name.hlm"
    path.write_bytes(package("beats"))
    assert run(capsys, "model", "push", str(path), "--activate") == (
        0, {"remote": "/lfs/models/file-name.hlm", "size": len(package()), "model_name": "beats",
            "model_ver": "1.0.0", "installed": 1, "activated": True})
    code, listed = run(capsys, "model", "list")
    assert code == 0 and listed["active"] == "beats" and listed["models"][0]["version"] == "1.0.0"
    assert main(["compute", "model", "rm", "beats"]) == 2
    assert "the model is active" in capsys.readouterr().err
    assert run(capsys, "model", "deactivate")[0] == 0
    assert run(capsys, "model", "rm", "beats") == (0, {"removed": "beats"})


def test_model_info_keeps_its_version_field(smp, capsys):
    from test_compute_device import FakeModule

    class One(FakeModule):
        def registry(self, op, cmd, body):
            t = {"shape": [1, 4], "dtype": "s8", "scale": 0.5, "zp": -1}
            return {"name": body["name"], "version": "2.1", "rt_ver": "1.1.3-275",
                    "inputs": [t], "outputs": [t], "labels": ["N", "S"]}

    smp(One())
    assert run(capsys, "model", "info", "beats")[1]["version"] == "2.1"
    assert main(["compute", "model", "info", "beats"]) == 0
    out = capsys.readouterr().out
    assert "beats 2.1" in out and "s8 [1x4]" in out and "N, S" in out


def test_boot_and_ping(smp, capsys):
    from test_compute_device import FakeModule

    smp(FakeModule(slot=1, promoted=False, promote_rc=-5))
    assert run(capsys, "ping", "--port", "/dev/x")[1]["port"] == "/dev/x"
    assert "bootinfo" not in run(capsys, "boot")[1]
    assert main(["compute", "boot"]) == 0
    assert "EIO" in capsys.readouterr().out


def test_no_verb_writes_to_a_healthypi_6(smp, capsys, tmp_path):
    from smp_fake import WRITE
    from test_compute_device import NEW, FakeHealthyPi6, package

    dev = smp(FakeHealthyPi6())
    (tmp_path / "m.hlm").write_bytes(package())
    (tmp_path / "fw.bin").write_bytes(NEW)
    for line in (["model", "push", str(tmp_path / "m.hlm")], ["model", "activate", "x"],
                 ["model", "deactivate"], ["model", "rm", "x"], ["fw", "promote"], ["stats"],
                 ["fw", "update", "--image", str(tmp_path / "fw.bin")]):
        assert main(["compute", *line]) == 2, line
        assert "is a HealthyPi 6" in capsys.readouterr().err
    assert not [x for x in dev.log if x[0] == WRITE]


def test_fw_update(smp, capsys, tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from test_compute_device import NEW, FakeModule

    from healthypi.compute import device

    async def sleep(_s):
        pass

    monkeypatch.setattr(device, "asyncio", SimpleNamespace(sleep=sleep, TimeoutError=asyncio.TimeoutError))
    image = tmp_path / "zephyr.signed.bin"
    image.write_bytes(NEW)
    smp(FakeModule())
    assert run(capsys, "fw", "update", "--image", str(image)) == (
        0, {"version": "1.1.0", "previous": "1.0.0", "installed": True})
    smp(FakeModule(boots_new=False))
    assert main(["compute", "fw", "update", "--image", str(image), "--wait", "0.01"]) == 2
    assert "DID NOT TAKE" in capsys.readouterr().err


def test_a_bad_file_is_reported_before_a_port_is_opened(capsys, tmp_path):
    bad = tmp_path / "bad"
    bad.write_bytes(b"\0" * 400)
    for line in (["fw", "update", "--image"], ["model", "push"], ["link", "run", "--testset"]):
        assert main(["compute", *line, str(bad)]) == 1
        assert main(["compute", *line, str(tmp_path / "none")]) == 1
        assert "cannot read" in capsys.readouterr().err


@pytest.fixture
def hlink(monkeypatch):
    serial = pytest.importorskip("serial")
    from hlink_fake import FakeModule, FakeSerial

    from healthypi.compute import ports

    def use(module=None):
        module = module or FakeModule()
        monkeypatch.setattr(serial, "Serial", lambda *a, **k: FakeSerial(module))
        monkeypatch.setattr(ports, "find_link_port", lambda explicit=None: explicit or "/dev/link")
        return module

    return use


def test_link_verbs(hlink, capsys):
    hlink()
    assert run(capsys, "link", "ping", "-n", "2")[1]["count"] == 2
    assert run(capsys, "link", "info")[1]["firmware"] == "2.0.2"
    assert run(capsys, "link", "status")[1]["engine_state"] == "idle"
    models = run(capsys, "link", "models", "--long")[1]["models"]
    assert models[0]["info"]["labels"] == ["N", "S", "V"] and "info" not in models[1]
    assert run(capsys, "link", "activate", "other") == (0, {"activated": "other"})
    assert run(capsys, "link", "deactivate")[0] == 0
    for verb in ("ping", "info", "status", "models"):  # and as text
        assert main(["compute", "link", verb]) == 0
        assert capsys.readouterr().out


def test_link_run_exit_code_is_the_verdict(hlink, capsys, tmp_path):
    from test_compute_link import GOOD, write_testset

    hlink()
    good = write_testset(tmp_path, [GOOD])
    assert run(capsys, "link", "run", "--testset", str(good))[1]["ref_agree"] == 1
    write_testset(tmp_path, [(GOOD[0], bytes([0, 9, 0]), 0)])
    assert main(["compute", "link", "run", "--testset", str(good)]) == 2
    assert "FAIL" in capsys.readouterr().out


def test_link_silence_is_exit_3(hlink, capsys):
    from hlink_fake import FakeModule

    class Mute(FakeModule):
        def handle(self, cmd, p):
            return None

    hlink(Mute())
    assert main(["compute", "link", "status", "--timeout", "0.02"]) == 3
    assert "FIRST port" in capsys.readouterr().err


def test_package_pack_and_inspect(capsys, tmp_path):
    pytest.importorskip("cbor2")
    pytest.importorskip("yaml")
    binary, out = tmp_path / "net_rel.bin", tmp_path / "net.hlm"
    binary.write_bytes(b"\x01" * 64)
    assert main(["compute", "package", "pack", str(binary)]) == 1
    assert "--rt-version" in capsys.readouterr().err
    code, d = run(capsys, "package", "pack", str(binary), "--rt-version", "1.1.3-275", "-o", str(out))
    assert code == 0 and d["header"]["rt_ver"] == "1.1.3-275"
    code, d = run(capsys, "package", "inspect", str(out))
    assert code == 0 and d["manifest"] == {"inputs": [], "outputs": []}
    assert main(["compute", "package", "inspect", str(binary)]) == 1
