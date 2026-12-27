# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""``.hlm`` packages: the container, the manifest, and the build around ST's tool."""

from __future__ import annotations

import json
import os
import struct
import sys
import zlib
from pathlib import Path

import pytest

from healthypi.compute import hlm, manifest, stedgeai
from healthypi.compute.errors import ComputeError

RT = (1, 1, 3, 275)
BINARY = bytes(range(256)) * 3


def pack(**kw):
    return hlm.pack(BINARY, **{"model_name": "beats", "model_ver": "1.0.0", "rt_ver": RT,
                               "created": 1_700_000_000} | kw)


# --- container ---------------------------------------------------------------


def test_layout_against_the_written_specification():
    blob = pack(manifest=b"M" * 8, params=b"P" * 5)
    assert blob[:4] == b"HLM1"
    assert struct.unpack_from("<HHII", blob, 4) == (1, 256, len(blob), zlib.crc32(blob[256:]))
    assert blob[16:48] == b"beats".ljust(32, b"\0") and blob[48:64] == b"1.0.0".ljust(16, b"\0")
    assert struct.unpack_from("<Q4BI", blob, 64) == (1_700_000_000, 1, 1, 3, 0, 275)
    assert struct.unpack_from("<6I", blob, 80) == (256, 8, 264, 768, 1032, 5)
    assert blob[104:256] == bytes(152)
    assert blob[256:] == b"M" * 8 + BINARY + b"P" * 5


def test_round_trip():
    h = hlm.parse(pack())
    assert (h.model_name, h.model_ver, h.rt_ver, h.rt_ver_str) == ("beats", "1.0.0", RT, "1.1.3-275")
    assert (h.manifest_off, h.manifest_len, h.binary_off, h.params_off) == (0, 0, 256, 0)


@pytest.mark.parametrize(
    "off, value, text",
    [
        (0, b"X", "magic"),
        (4, b"\x02", "container version"),
        (6, b"\x01", "header length"),
        (8, b"\x01\x00\x00\x00", "smaller than the header"),
        (8, b"\xff\xff\xff\x00", "truncated"),
        (88, b"\x00\xff\xff\x00", "outside the file"),
        (300, b"\xff", "CRC32"),
    ],
)
def test_damage_is_named(off, value, text):
    blob = bytearray(pack())
    blob[off : off + len(value)] = value
    with pytest.raises(hlm.HlmError, match=text):
        hlm.parse(bytes(blob))


def test_names_must_fit_with_their_nul():
    pack(model_name="x" * 31)
    for kw in ({"model_name": "x" * 32}, {"model_ver": "1" * 16}):
        with pytest.raises(hlm.HlmError, match="under"):
            pack(**kw)
    with pytest.raises(hlm.HlmError):
        hlm.pack(b"", model_name="x", model_ver="1", rt_ver=RT)


# --- manifest ----------------------------------------------------------------

TENSOR_IN = {"name": "ecg", "dtype": "s8", "shape": [1, 187, 1], "scale": 0.5, "zero_point": -32}
TENSOR_OUT = {"name": "cls", "dtype": "s8", "shape": [1, 3], "scale": 0.25, "zero_point": 0}
SPEC = {
    "inputs": [{"source": {"channel": "ecg", "rate_hz": 125, "window": 187, "hop": 187,
                           "trigger": "beat", "pre_fraction": 0.4,
                           "preproc": ["resample", "zscore"]}}],
    "outputs": [{"post": {"kind": "argmax", "labels": ["N", "S", "V"], "threshold": 0.6}}],
}


def build(spec, **kw):
    pytest.importorskip("cbor2")
    return manifest.build(spec, **{"gen_inputs": [TENSOR_IN], "gen_outputs": [TENSOR_OUT]} | kw)


def test_manifest_joins_the_author_and_the_generator():
    built = build(SPEC, exec_ram_min=10, model_ram_min=20, acts_pools=["npuRAM5"])
    doc = manifest.decode(built.cbor)
    assert built.warnings == []
    assert doc["inputs"] == [TENSOR_IN | {"source": SPEC["inputs"][0]["source"]}]
    assert doc["outputs"] == [TENSOR_OUT | {"post": SPEC["outputs"][0]["post"]}]
    assert doc["requirements"] == {"exec_ram_min": 10, "model_ram_min": 20, "acts_pools": ["npuRAM5"]}


def test_the_padding_aligns_the_binary():
    for n in range(9):
        built = manifest.BuiltManifest(cbor=b"\xa0" * n, warnings=[])
        assert len(built.padded) % manifest.BINARY_ALIGN == 0
        assert built.padded.startswith(built.cbor)


def test_a_disagreement_with_the_generator_is_a_warning():
    built = build({"inputs": [{"scale": 0.9}]})
    assert len(built.warnings) == 1 and "scale" in built.warnings[0]


@pytest.mark.parametrize(
    "spec, text",
    [
        ({"inputs": [{}] * 5}, "at most 4"),
        ({"inputs": [{"dtype": "s4"}]}, "dtype"),
        ({"inputs": [{"shape": [1] * 7}]}, "dimensions"),
        ({"inputs": [{"name": "x" * 24}]}, "name"),
        ({"inputs": [{"source": {"channel": "x" * 16}}]}, "channel"),
        ({"inputs": [{"source": {"trigger": "tap"}}]}, "trigger"),
        ({"inputs": [{"source": {"pre_fraction": 1.0}}]}, "pre_fraction"),
        ({"inputs": [{"source": {"preproc": ["fft"]}}]}, "preproc"),
        ({"inputs": [{"source": {"preproc": ["zscore"] * 5}}]}, "preproc"),
        ({"outputs": [{"post": {"kind": "max"}}]}, "post.kind"),
        ({"outputs": [{"post": {"labels": ["a"] * 17}}]}, "labels"),
        ({"outputs": [{"post": {"labels": ["a" * 16]}}]}, "label"),
    ],
)
def test_what_the_module_would_refuse_is_refused_here(spec, text):
    with pytest.raises(manifest.ManifestError, match=text):
        build(spec)


# --- pack, inspect -----------------------------------------------------------


@pytest.fixture
def pkg():
    pytest.importorskip("yaml")
    pytest.importorskip("cbor2")
    from healthypi.compute import package

    return package


@pytest.fixture
def spec_file(tmp_path):
    path = tmp_path / "manifest.yaml"
    path.write_text(json.dumps({"name": "beats", "version": "2.1.0",
                                "inputs": [TENSOR_IN | SPEC["inputs"][0]],
                                "outputs": [TENSOR_OUT | SPEC["outputs"][0]]}))
    return path


def test_pack_and_inspect(pkg, tmp_path, spec_file):
    binary = tmp_path / "network_rel.bin"
    binary.write_bytes(BINARY)
    out = pkg.pack(binary, rt_ver=RT, manifest_file=spec_file)
    assert out.path == tmp_path / "network_rel.hlm"
    header, doc, problem = pkg.inspect(out.path)
    assert (header.model_name, header.model_ver, problem) == ("beats", "2.1.0", None)
    assert header.binary_off % 8 == 0
    assert out.path.read_bytes()[header.binary_off :] == BINARY
    assert doc["outputs"][0]["post"]["labels"] == ["N", "S", "V"]


def test_an_unreadable_manifest_does_not_hide_the_header(pkg, tmp_path):
    path = tmp_path / "x.hlm"
    path.write_bytes(pack(manifest=b"\xff" * 8))
    header, doc, problem = pkg.inspect(path)
    assert header.model_name == "beats" and doc is None and problem


def test_runtime_version_text(pkg):
    assert pkg.parse_rt_version("1.1.3-275") == RT
    for bad in ("1.1.3", "1.1.3-x", "", "1.1.300-1", "1.1.3-5000000000"):
        with pytest.raises(ComputeError, match="major.minor.micro-dev"):
            pkg.parse_rt_version(bad)


# --- build, over a fake stedgeai ---------------------------------------------

FAKE_CLI = """#!{python}
import json, pathlib, sys
a = sys.argv[1:]
if a == ["--version"]:
    print("fake 4.0"); sys.exit()
arg = lambda f: a[a.index(f) + 1]
out, name = pathlib.Path(arg("--output")), arg("--name")
profile, file = arg("--st-neural-art").split("@")
assert out.is_absolute() and "--reloc" in a and arg("--target") == "stm32n6"
assert json.loads(pathlib.Path(file).read_text())["profile"] == profile
assert pathlib.Path("mpools/board.mpool").is_file()
if pathlib.Path(arg("-m")).read_bytes() == b"bad":
    print("no such operator"); sys.exit(3)
out.mkdir(parents=True)
(out / (name + "_rel.bin")).write_bytes(b"\\x42" * 100)
(out / (name + "_c_info.json")).write_text(json.dumps({{"graphs": [{{
    "original_inputs": [{{"name": "i", "shape": [1, 4],
        "data_format": {{"scale": [0.5], "zero": [-1], "size": 8, "type": "SIGNED"}}}}],
    "original_outputs": [{{"name": "o", "shape": [1, 2],
        "data_format": {{"scale": [0.25], "zero": [0], "size": 8, "type": "UNSIGNED"}}}}]}}]}}))
(out / (name + "_generate_rel.json")).write_text(json.dumps({{
    "reloc_binary_image": {{"img_size": 100, "copy_size": 60, "xip_size": 20,
        "rt_context": {{"ext_ram_sz": 0, "rt_version_desc": "fake"}}}},
    "compiler": {{"version": {{"major": 1, "minor": 1, "patch": 3, "build": 275}}}},
    "mempools": {{"pools": [{{"name": "npuRAM5", "used": 5}}, {{"name": "npuRAM6", "used": 0}},
        {{"name": "cpuRAM", "used": 9}}]}}}}))
"""

VERSION_H = "".join(
    f"#define HLC_LL_ATON_VERSION_{k} {v}\n" for k, v in zip(("MAJOR", "MINOR", "MICRO", "DEV"), RT))


def executable(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


@pytest.fixture
def toolchain(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("the fake stedgeai is a POSIX script")
    st = tmp_path / "st"
    executable(st / "Utilities/linux/stedgeai", FAKE_CLI.format(python=sys.executable))
    header = st / "Middlewares/ST/AI/Npu/ll_aton/ll_aton_version.h"
    header.parent.mkdir(parents=True)
    header.write_text(VERSION_H.replace("HLC_", ""))
    executable(tmp_path / "bin/arm-none-eabi-gcc", "#!/bin/sh\n")
    monkeypatch.setenv("STEDGEAI_CORE_DIR", str(st))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"), prepend=os.pathsep)

    root = tmp_path / "fw"
    for rel, text in {
        "app/src/hlc_version.h": VERSION_H,
        "tools/hlc/profiles/neural_art_hlc.json": '{"profile": "hlc"}',
        "tools/hlc/mpools/board.mpool": "{}",
    }.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    model = tmp_path / "1-net.tflite"
    model.write_bytes(b"model")
    monkeypatch.chdir(tmp_path)
    return root, model, header


def test_build(pkg, toolchain):
    root, model, _ = toolchain
    out = pkg.build_model(model, sdk=stedgeai.find_sdk(root), keep_report=True)
    assert out.path == Path("m_1_net.hlm")
    header, doc, _ = pkg.inspect(out.path)
    assert (header.model_name, header.rt_ver, header.binary_len) == ("m_1_net", RT, 100)
    assert doc["inputs"][0] == {"name": "i", "dtype": "s8", "shape": [1, 4], "scale": 0.5, "zero_point": -1}
    assert doc["outputs"][0]["dtype"] == "u8"
    assert doc["requirements"] == {"exec_ram_min": 60, "model_ram_min": 100, "acts_pools": ["npuRAM5"]}
    assert Path("m_1_net_generate_rel.json").is_file()
    assert out.workspace is None and not Path(".m_1_net-build").exists()


def test_a_folder_the_user_named_is_never_deleted(pkg, toolchain, tmp_path):
    root, model, _ = toolchain
    ws = tmp_path / "mine"
    ws.mkdir()
    (ws / "notes").write_text("keep")
    out = pkg.build_model(model, sdk=stedgeai.find_sdk(root), workspace=ws)
    assert out.workspace == ws and (ws / "notes").is_file()


def test_another_runtime_is_refused_unless_forced(pkg, toolchain):
    root, model, header = toolchain
    header.write_text(header.read_text().replace("DEV 275", "DEV 12"))
    sdk = stedgeai.find_sdk(root)
    with pytest.raises(ComputeError, match="1.1.3-12.*1.1.3-275"):
        pkg.build_model(model, sdk=sdk)
    assert pkg.build_model(model, sdk=sdk, force=True).path.is_file()
    assert [c.label for c in pkg.doctor(root) if not c.ok and c.label != "make"] == ["runtime match"]


def test_a_failed_generation_shows_the_tools_output(pkg, toolchain):
    root, model, _ = toolchain
    model.write_bytes(b"bad")
    with pytest.raises(stedgeai.StEdgeAiError, match="no such operator"):
        pkg.build_model(model, sdk=stedgeai.find_sdk(root))


def test_not_a_checkout(tmp_path):
    with pytest.raises(stedgeai.StEdgeAiError, match="not a HealthyLink Compute firmware"):
        stedgeai.find_sdk(tmp_path)
