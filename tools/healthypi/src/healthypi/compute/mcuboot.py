# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Read a signed MCUboot image's version and hash, before sending it anywhere."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .errors import ComputeError

IMAGE_MAGIC = 0x96F3B83D
#: 'STM2': the header ST's own signing tool writes, for a different loader.
STM32_HEADER_MAGIC = 0x324D5453

_TLV_INFO_MAGIC = 0x6907
_TLV_PROT_INFO_MAGIC = 0x6908
_TLV_SHA256 = 0x10


@dataclass(frozen=True)
class Image:
    """MCUboot's ``struct image_header``, as far as an update needs it."""

    version: tuple[int, int, int, int]
    hdr_size: int
    img_size: int
    protect_tlv_size: int
    #: the hash MCUmgr names the image by; None when the image is not signed
    sha256: bytes | None

    @property
    def version_str(self) -> str:
        major, minor, rev, build = self.version
        return f"{major}.{minor}.{rev}" + (f"+{build}" if build else "")


def parse_image(data: bytes) -> Image:
    """Raises :class:`ComputeError` if this is not an MCUboot image."""
    if len(data) < 32:
        raise ComputeError("the file is too short to be an MCUboot image")
    magic, _load, hdr_size, prot_size, img_size, _flags = struct.unpack_from("<IIHHII", data)
    if magic == STM32_HEADER_MAGIC:
        # Worth naming: this file is often called zephyr.signed.bin as well.
        raise ComputeError(
            "this is an STM32-signed image ('STM2' header), not an MCUboot one. It is "
            "what a development build of the module produces; an update needs the "
            "signed image from a release or a production build"
        )
    if magic != IMAGE_MAGIC:
        raise ComputeError(
            f"not an MCUboot image (magic {magic:#010x}, expected {IMAGE_MAGIC:#010x}). "
            "Is this the unsigned zephyr.bin?"
        )
    return Image(
        version=struct.unpack_from("<BBHI", data, 20),
        hdr_size=hdr_size,
        img_size=img_size,
        protect_tlv_size=prot_size,
        sha256=_find_sha256(data, hdr_size + img_size),
    )


def _find_sha256(data: bytes, off: int) -> bytes | None:
    """The SHA256 TLV. The protected area, when there is one, comes first; imgtool
    has put the hash in either over the years."""
    for _ in range(2):
        if off + 4 > len(data):
            return None
        magic, total = struct.unpack_from("<HH", data, off)
        if magic not in (_TLV_INFO_MAGIC, _TLV_PROT_INFO_MAGIC):
            return None
        pos, end = off + 4, min(off + total, len(data))
        while pos + 4 <= end:
            kind, length = struct.unpack_from("<HH", data, pos)
            pos += 4
            if kind == _TLV_SHA256 and length == 32 and pos + 32 <= len(data):
                return data[pos : pos + 32]
            pos += length
        off += total
    return None
