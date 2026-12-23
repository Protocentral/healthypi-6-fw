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
