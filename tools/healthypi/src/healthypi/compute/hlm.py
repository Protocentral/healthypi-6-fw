# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Read and write .hlm model packages.

===========================================================================
.hlm CONTAINER SPECIFICATION v1  (little-endian throughout)
---------------------------------------------------------------------------
The other half of this contract is the module firmware's
``app/src/engine/hlm_format.h``. Change one, change the other, and bump the
format version. ``tests/test_compute_drift.py`` compares the two.

  off  size  field
  ---  ----  ---------------------------------------------------------------
    0     4  magic          "HLM1"  (0x48 0x4C 0x4D 0x31)
    4     2  fmt_ver        container format version (HLM_FMT_VERSION)
    6     2  hdr_len        bytes of header; always HLM_HDR_LEN for fmt_ver 1
    8     4  total_len      whole file size, header included
   12     4  crc32          CRC-32/ISO-HDLC over bytes [hdr_len, total_len)
   16    32  model_name     NUL-padded ASCII
   48    16  model_ver      NUL-padded ASCII
   64     8  created        Unix seconds, u64
   72     1  rt_ver_major   LL_ATON version the binary was generated against
   73     1  rt_ver_minor
   74     1  rt_ver_micro
   75     1  reserved0      zero
   76     4  rt_ver_dev     u32 -- the commit distance in ST's version string,
                            which does not fit in a byte
   80     4  manifest_off   offset from file start
   84     4  manifest_len   CBOR manifest length (0 if absent)
   88     4  binary_off     offset of network_rel.bin
   92     4  binary_len     its length (never 0 in a valid package)
   96     4  params_off     offset of split weights (0 if not split)
  100     4  params_len     length of split weights (0 if not split)
  104   152  reserved       zero-filled
  ---  ----
  256         HLM_HDR_LEN

The device validates, in order: magic, fmt_ver, hdr_len, total_len against the
buffer it actually has, section offsets/lengths inside the file, crc32, and
finally rt_ver against its own compiled LL_ATON version.
===========================================================================
"""

from __future__ import annotations

import binascii
import struct
import time
from dataclasses import dataclass
from pathlib import Path

from .errors import ComputeError

MAGIC = b"HLM1"
FMT_VERSION = 1
HDR_LEN = 256
NAME_LEN = 32
VER_LEN = 16

# The header, field for field, in the order of the table above. The trailing
# 152x is the reserved area; struct.calcsize on this must equal HDR_LEN, which
# is asserted below -- the Python mirror of the C file's _Static_assert.
_HDR_STRUCT = struct.Struct(
    "<"      # little-endian, no padding
    "4s"     #   0 magic
    "H"      #   4 fmt_ver
    "H"      #   6 hdr_len
    "I"      #   8 total_len
    "I"      #  12 crc32
    "32s"    #  16 model_name
    "16s"    #  48 model_ver
    "Q"      #  64 created
    "3B"     #  72 rt_ver major/minor/micro
    "x"      #  75 reserved0
    "I"      #  76 rt_ver_dev
    "6I"     #  80 manifest_off/len, binary_off/len, params_off/len
    "152x"   # 104 reserved
)
assert _HDR_STRUCT.size == HDR_LEN, f"header struct is {_HDR_STRUCT.size} bytes, must be {HDR_LEN}"


class HlmError(ComputeError):
    """A package that cannot be produced or cannot be trusted."""


@dataclass
class Header:
    fmt_ver: int
    hdr_len: int
    total_len: int
    crc32: int
    model_name: str
    model_ver: str
    created: int
    rt_ver: tuple[int, int, int, int]
    manifest_off: int
    manifest_len: int
    binary_off: int
    binary_len: int
    params_off: int
    params_len: int

    @property
    def rt_ver_str(self) -> str:
        return "%d.%d.%d-%d" % self.rt_ver


def _crc32(data: bytes) -> int:
    """CRC-32/ISO-HDLC, the same value the firmware computes."""
    return binascii.crc32(data) & 0xFFFFFFFF


def _fixed(text: str, length: int, field: str) -> bytes:
    raw = text.encode("ascii", errors="strict")
    if len(raw) >= length:
        raise HlmError(f"{field} must be under {length} bytes (got {len(raw)})")
    return raw.ljust(length, b"\0")


def pack(
    binary: bytes,
    *,
    model_name: str,
    model_ver: str,
    rt_ver: tuple[int, int, int, int],
    manifest: bytes | None = None,
    params: bytes | None = None,
    created: int | None = None,
) -> bytes:
    """Build a .hlm package.

    `binary` is network_rel.bin exactly as ST Edge AI Core emitted it -- it is
    never rewritten, only wrapped, so a package can always be taken apart again
    and compared byte for byte with the generator's output.
    """
    if not binary:
        raise HlmError("a package needs a model binary")

    manifest = manifest or b""
    params = params or b""

    off = HDR_LEN
    manifest_off = off if manifest else 0
    off += len(manifest)
    binary_off = off
    off += len(binary)
    params_off = off if params else 0
    off += len(params)

    body = manifest + binary + params
    total_len = HDR_LEN + len(body)

    header = _HDR_STRUCT.pack(
        MAGIC,
        FMT_VERSION,
        HDR_LEN,
        total_len,
        _crc32(body),
        _fixed(model_name, NAME_LEN, "model_name"),
        _fixed(model_ver, VER_LEN, "model_ver"),
        int(created if created is not None else time.time()),
        rt_ver[0],
        rt_ver[1],
        rt_ver[2],
        rt_ver[3],
        manifest_off,
        len(manifest),
        binary_off,
        len(binary),
        params_off,
        len(params),
    )

    return header + body


def parse(blob: bytes) -> Header:
    """Validate a package and return its header.

    The checks and their ORDER match the firmware's
    hlm_validate(), so a package this function accepts is one the
    device will accept -- bar the runtime version, which only the device knows.
    """
    if len(blob) < HDR_LEN:
        raise HlmError("buffer too small to hold a header")

    (
        magic, fmt_ver, hdr_len, total_len, crc32,
        name, ver, created,
        rt_major, rt_minor, rt_micro, rt_dev,
        manifest_off, manifest_len,
        binary_off, binary_len,
        params_off, params_len,
    ) = _HDR_STRUCT.unpack(blob[:HDR_LEN])

    if magic != MAGIC:
        raise HlmError("not a .hlm package (bad magic)")
    if fmt_ver != FMT_VERSION:
        raise HlmError(f"unsupported container version {fmt_ver} (this tool speaks {FMT_VERSION})")
    if hdr_len != HDR_LEN:
        raise HlmError(f"unexpected header length {hdr_len}")
    if total_len < HDR_LEN:
        raise HlmError("total_len is smaller than the header")
    if total_len > len(blob):
        raise HlmError(f"file truncated: header says {total_len} bytes, read {len(blob)}")

    def section_ok(off: int, length: int) -> bool:
        if length == 0:
            return off == 0
        return off >= hdr_len and off + length <= total_len

    if not (
        section_ok(manifest_off, manifest_len)
        and section_ok(binary_off, binary_len)
        and section_ok(params_off, params_len)
    ):
        raise HlmError("a section offset or length falls outside the file")

    if binary_len == 0:
        raise HlmError("no model binary in the package")

    if _crc32(blob[hdr_len:total_len]) != crc32:
        raise HlmError("CRC32 mismatch: package is corrupt")

    return Header(
        fmt_ver=fmt_ver,
        hdr_len=hdr_len,
        total_len=total_len,
        crc32=crc32,
        model_name=name.rstrip(b"\0").decode("ascii", errors="replace"),
        model_ver=ver.rstrip(b"\0").decode("ascii", errors="replace"),
        created=created,
        rt_ver=(rt_major, rt_minor, rt_micro, rt_dev),
        manifest_off=manifest_off,
        manifest_len=manifest_len,
        binary_off=binary_off,
        binary_len=binary_len,
        params_off=params_off,
        params_len=params_len,
    )


def inspect(path: str | Path) -> str:
    """Human-readable summary of a package."""
    blob = Path(path).read_bytes()
    h = parse(blob)

    when = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(h.created))
    lines = [
        f"{Path(path).name}",
        f"  model        {h.model_name} {h.model_ver}",
        f"  created      {when}",
        f"  container    v{h.fmt_ver}, {h.total_len} bytes total",
        f"  LL_ATON      {h.rt_ver_str}",
        f"  crc32        0x{h.crc32:08x}  (verified)",
        f"  manifest     {h.manifest_len} bytes @ {h.manifest_off}"
        if h.manifest_len
        else "  manifest     (none)",
        f"  binary       {h.binary_len} bytes @ {h.binary_off}",
    ]
    if h.params_len:
        lines.append(f"  params       {h.params_len} bytes @ {h.params_off}")

    return "\n".join(lines)
