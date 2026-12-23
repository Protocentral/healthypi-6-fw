# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""The Compute module's wire contracts, checked against its firmware sources.

The module's firmware is in a separate repository, so these tests need a
checkout of it and are skipped without one:

    HEALTHYLINK_COMPUTE_SRC=/path/to/healthylink-compute-fw pytest …

A path that is set but wrong is a failure, not a skip: a CI job that meant to
check the contract must not pass because of a typo.
"""

from __future__ import annotations

import os
import re
import struct
from pathlib import Path

import pytest

from healthypi.compute import catalog
from smpgroup.drift import Sources, check

ENV = "HEALTHYLINK_COMPUTE_SRC"

pytestmark = pytest.mark.skipif(
    not os.environ.get(ENV), reason=f"{ENV} is not set (needs a compute firmware checkout)"
)


@pytest.fixture(scope="module")
def src() -> Path:
    path = Path(os.environ[ENV]).expanduser() / "app" / "src"
    assert path.is_dir(), f"{ENV}={os.environ[ENV]} is not a compute firmware checkout"
    return path


@pytest.fixture(scope="module")
def group_c(src) -> Path:
    return src / "mgmt" / "smp_model_grp.c"


def test_group_65_matches_the_firmware(group_c):
    rep = check(catalog.HLC_GROUP, Sources.single_file(group_c, id_prefix="HLC_MGMT_ID_"))
    assert rep.ok, str(rep)
    assert len(rep.declared) == len(rep.routed) == 9      # it really parsed


def test_the_firmware_sends_no_undeclared_key(group_c):
    """The other direction, which the generic checker does not do."""
    text = re.sub(r"/\*.*?\*/|//[^\n]*", " ", group_c.read_text(), flags=re.S)
    sent = set(re.findall(r'(?:put_kv_\w+|put_tensor_list|zcbor_tstr_put_lit)\(zse, "(\w+)"', text))
    asked = set(re.findall(r'ZCBOR_MAP_DECODE_KEY_DECODER\("(\w+)"', text))

    def names(fields):
        return {f.name for f in fields} | {n for f in fields for n in names(f.nested)}

    declared = [(names(c.request), names(c.response)) for c in catalog.COMMANDS]
    assert sent and sent == set().union(*(resp for _, resp in declared))
    assert asked == set().union(*(req for req, _ in declared))


# --- the other two contracts: .hlm packages and HLink --------------------------


def constants(path: Path) -> dict[str, int]:
    """Every integer `#define` and every enumerator with a value, in a header."""
    text = re.sub(r"/\*.*?\*/|//[^\n]*", " ", path.read_text(), flags=re.S)
    found = re.findall(r"#define\s+(\w+)\s+\(?(0x[0-9A-Fa-f]+|\d+)[uU]?\)?\s*$", text, re.M)
    found += re.findall(r"\b([A-Z]\w+)\s*=\s*(0x[0-9A-Fa-f]+|\d+)[uU]?\s*[,}]", text)
    return {name: int(value, 0) for name, value in found}


def test_hlink_numbers_match_the_firmware(src):
    from healthypi.compute import link

    c = constants(src / "link" / "hlink_proto.h")
    assert (c["HLINK_SOF"], c["HLINK_UART_SOF2"]) == (link.SOF1, link.SOF2)
    ours = {k.removeprefix("CMD_"): v for k, v in vars(link).items()
            if k.startswith("CMD_") and k != "CMD_NAMES"}
    theirs = {k.removeprefix("HLINK_CMD_"): v for k, v in c.items() if k.startswith("HLINK_CMD_")}
    assert ours == theirs and len(ours) == 15
    assert {v: k for k, v in ours.items()} == link.CMD_NAMES

    statuses = {v: k.removeprefix("HLINK_ERR_") for k, v in c.items() if k.startswith("HLINK_ERR_")}
    assert statuses | {0: "OK"} == link.STATUS_NAMES
    for ours_, theirs_ in {
        "FLAG_REPLY": "HLINK_FLAG_REPLY", "FLAG_ERROR": "HLINK_FLAG_ERROR",
        "FLAG_MORE": "HLINK_FLAG_MORE", "FMT_I32": "HLINK_FMT_I32",
        "FMT_I16": "HLINK_FMT_I16", "FMT_I8": "HLINK_FMT_I8",
    }.items():
        assert getattr(link, ours_) == c[theirs_], ours_


def test_the_fake_link_module_sends_replies_of_the_firmwares_size(src):
    """The client's decoder is tested against tests/hlink_fake.py, so that has to
    be the firmware's layout, at least in length."""
    from hlink_fake import FakeModule

    c = constants(src / "link" / "hlink_proto.h")
    m = FakeModule()
    size = lambda cmd, payload=b"": len(m.handle(cmd, payload)[1])  # noqa: E731
    assert size(0x03) == c["HLINK_STATUS_LEN"]
    assert size(0x10, b"\0") == c["HLINK_LIST_HDR_LEN"] + c["HLINK_LIST_ENTRY_LEN"]
    assert size(0x11, b"\0" * 33) == c["HLINK_INFO_DESC_LEN"]
    assert size(0x20, b"\0" * 12) == c["HLINK_TENSOR_RSP_LEN"]
    assert size(0x21, b"\0") == c["HLINK_RUN_RSP_LEN"]
    assert size(0x22, b"\0" * 4) == c["HLINK_RESULT_HDR_LEN"] + 2
    assert size(0x30, b"\0" * 12) == c["HLINK_PUSH_RSP_LEN"]
    assert size(0x31, b"\0" * 12) == c["HLINK_EVENT_RSP_LEN"]


def test_the_package_header_matches_the_firmware(src):
    from healthypi.compute import hlm

    path = src / "engine" / "hlm_format.h"
    c = constants(path)
    assert c["HLM_MAGIC"] == int.from_bytes(hlm.MAGIC, "little")
    assert (c["HLM_FMT_VERSION"], c["HLM_HDR_LEN"], c["HLM_NAME_LEN"], c["HLM_VER_LEN"]) == (
        hlm.FMT_VERSION, hlm.HDR_LEN, hlm.NAME_LEN, hlm.VER_LEN)

    # The struct, as (offset, size) of every field that is not reserved.
    body = re.search(r"struct hlm_header \{(.*?)\}", path.read_text(), re.S).group(1)
    size = {"uint8_t": 1, "uint16_t": 2, "uint32_t": 4, "uint64_t": 8, "char": 1}
    theirs, off = [], 0
    for ctype, name, n in re.findall(r"(\w+)\s+(\w+)(?:\[(\w+)\])?;", body):
        width = size[ctype] * (c.get(n) or int(n or 1))
        if not name.startswith("reserved"):
            theirs.append((off, width))
        off += width
    assert off == hlm.HDR_LEN

    ours, off = [], 0
    for n, code in re.findall(r"(\d*)([a-zA-Z])", hlm._HDR_STRUCT.format):
        width = struct.calcsize("<" + code)
        fields = [int(n or 1)] if code in "sx" else [width] * int(n or 1)
        for w in fields:
            if code != "x":
                ours.append((off, w))
            off += w
    assert ours == theirs


def test_the_manifest_bounds_match_the_firmware(src):
    from healthypi.compute import manifest

    path = src / "engine" / "hlm_manifest.h"
    c = constants(path)
    for name in ("MAX_IO", "MAX_DIMS", "MAX_LABELS", "MAX_PREPROC", "LABEL_LEN", "TNAME_LEN",
                 "CHANNEL_LEN"):
        assert getattr(manifest, name) == c[f"HLM_{name}"], name

    def names(prefix):
        return {x.lower() for x in re.findall(rf"^\s*{prefix}(\w+)\s*[=,]", path.read_text(), re.M)}

    assert names("HLM_DTYPE_") - {"unknown"} == set(manifest.DTYPES)
    assert names("HLM_POST_") == set(manifest.POST_KINDS)
    assert names("HLM_TRIGGER_") == set(manifest.TRIGGERS)
    decoder = (src / "engine" / "hlm_manifest.c").read_text()
    steps = re.search(r'key_is\(s, "resample"\).*?"quantize"\)', decoder, re.S).group(0)
    assert set(re.findall(r'"(\w+)"', steps)) == set(manifest.PREPROC_STEPS)
