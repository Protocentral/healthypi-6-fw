# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Make ``.hlm`` model packages: from ST's generated binary, or from a model.

:func:`pack` needs only the ``compute`` extra. :func:`build_model` also runs
ST Edge AI Core; see :mod:`healthypi.compute.stedgeai` for what that needs.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import hlm, manifest, stedgeai
from .errors import ComputeError

#: ll_aton_reloc_install() wants the binary on this boundary.
_ALIGN = manifest.BINARY_ALIGN

Log = Callable[[str], None]


def _quiet(_msg: str) -> None:
    pass


@dataclass
class Packed:
    path: Path
    size: int
    header: hlm.Header
    warnings: list[str] = field(default_factory=list)
    #: a kept build workspace, when there is one
    workspace: Path | None = None


def parse_rt_version(text: str) -> tuple[int, int, int, int]:
    """``major.minor.micro-dev``, as ``package inspect`` prints it."""
    m = re.fullmatch(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})[-.](\d{1,10})", text.strip())
    parts = tuple(int(x) for x in m.groups()) if m else ()
    if not m or max(parts[:3]) > 255 or parts[3] > 0xFFFFFFFF:
        raise ComputeError(f"runtime version {text!r}: want major.minor.micro-dev")
    return parts  # type: ignore[return-value]


def default_name(model: Path) -> str:
    """A C name the Neural-ART compiler accepts, from the model's file name."""
    stem = re.sub(r"[^0-9A-Za-z_]", "_", model.stem)
    if not stem or stem[0].isdigit():
        stem = "m_" + stem
    return stem


def _read(path: Path, what: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ComputeError(f"cannot read {what} {path}: {exc.strerror}") from exc


def write_package(
    out: Path,
    binary: bytes,
    *,
    name: str,
    version: str,
    rt_ver: tuple[int, int, int, int],
    built: manifest.BuiltManifest,
    params: bytes | None = None,
    created: int | None = None,
) -> Packed:
    """Assemble a package, check it as the module will, and write it."""
    blob = hlm.pack(
        binary,
        model_name=name,
        model_ver=version,
        rt_ver=rt_ver,
        manifest=built.padded or None,
        params=params,
        created=created,
    )
    # Read it back first. A package this tool cannot parse is one the module
    # would refuse, after the upload.
    header = hlm.parse(blob)
    if header.binary_off % _ALIGN:
        raise hlm.HlmError(
            f"the model binary lands at offset {header.binary_off}, which is not "
            f"{_ALIGN}-byte aligned"
        )
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(blob)
    except OSError as exc:
        raise ComputeError(f"cannot write {out}: {exc.strerror}") from exc
    return Packed(path=out, size=len(blob), header=header, warnings=list(built.warnings))


def pack(
    binary: Path,
    *,
    rt_ver: tuple[int, int, int, int],
    manifest_file: Path | None = None,
    params: Path | None = None,
    name: str | None = None,
    version: str | None = None,
    out: Path | None = None,
    created: int | None = None,
) -> Packed:
    """Wrap an already generated relocatable binary as a ``.hlm``.

    ``rt_ver`` is required rather than guessed: the module refuses a model that
    states a runtime other than its own, and one that states the wrong runtime
    truthfully is the thing that check exists to catch.
    """
    code = _read(binary, "the model binary")
    spec = manifest.load_yaml(manifest_file) if manifest_file else {}
    return write_package(
        out or binary.with_suffix(".hlm"),
        code,
        name=name or str(spec.get("name", binary.stem)),
        version=version or str(spec.get("version", "1.0.0")),
        rt_ver=rt_ver,
        built=manifest.build(spec),
        params=_read(params, "the parameters") if params else None,
        created=created,
    )


def inspect(path: Path) -> tuple[hlm.Header, dict | None, str | None]:
    """A package's header, its manifest, and why the manifest is unreadable.

    A bad manifest is reported, not raised: the header is still worth seeing.
    """
    blob = _read(path, "the package")
    header = hlm.parse(blob)
    if not header.manifest_len:
        return header, None, None
    raw = blob[header.manifest_off : header.manifest_off + header.manifest_len]
    try:
        doc = manifest.decode(raw)
    except Exception as exc:  # noqa: BLE001 - any decoder error means the same
        return header, None, str(exc)
    if not isinstance(doc, dict):
        return header, None, "the top level is not a map"
    return header, doc, None


def build_model(
    model: Path,
    *,
    sdk: stedgeai.Sdk,
    name: str | None = None,
    version: str | None = None,
    manifest_file: Path | None = None,
    out: Path | None = None,
    profile: str = stedgeai.PROFILE_NAME,
    reloc_options: str = "",
    workspace: Path | None = None,
    keep_workspace: bool = False,
    keep_report: bool = False,
    force: bool = False,
    log: Log = _quiet,
    trace: Log | None = None,
) -> Packed:
    """Generate a relocatable binary with ST Edge AI Core and package it."""
    name = name or default_name(model)
    out = out or Path(f"{name}.hlm")

    # Read the manifest before the generation, which takes minutes.
    spec = manifest.load_yaml(manifest_file) if manifest_file else {}

    pack_rt = stedgeai.pack_ll_aton_version()
    if pack_rt is not None and pack_rt != sdk.rt_version and not force:
        raise ComputeError(
            f"the installed ST Edge AI Core generates for NPU runtime "
            f"{stedgeai.rt_str(pack_rt)}, and the firmware in {sdk.root} carries "
            f"{stedgeai.rt_str(sdk.rt_version)}.\n"
            "  The module refuses a model built for another runtime. Install the "
            "matching ST Edge AI Core, or pass --force to build anyway."
        )

    ws = workspace or out.parent / f".{name}-build"
    # Only a folder this call created is ever deleted.
    created_here = not ws.exists()

    log(f"generating {name} from {model.name} ...")
    result = stedgeai.generate(
        model, name, ws, sdk=sdk, profile=profile, reloc_options=reloc_options, trace=trace
    )
    log(result.summary())

    if result.ext_ram_size:
        raise ComputeError(
            f"this model asks for {result.ext_ram_size} bytes of external RAM, which "
            f"the module does not have. Its build files are in {ws}."
        )

    gen_in: list[dict] = []
    gen_out: list[dict] = []
    if result.c_info is not None:
        gen_in, gen_out = stedgeai.quantisation_from_c_info(result.c_info)

    packed = write_package(
        out,
        result.binary.read_bytes(),
        name=str(spec.get("name", name)),
        version=version or str(spec.get("version", "1.0.0")),
        rt_ver=result.rt_version if any(result.rt_version) else sdk.rt_version,
        built=manifest.build(
            spec,
            gen_inputs=gen_in,
            gen_outputs=gen_out,
            exec_ram_min=result.copy_size,
            model_ram_min=result.img_size,
            acts_pools=_used_npu_pools(result.report_json),
        ),
        params=result.params.read_bytes() if result.params else None,
    )

    if keep_report:
        for src in (result.report_json, result.report_txt):
            if src is not None and src.is_file():
                shutil.copy2(src, out.parent / src.name)

    if created_here and not keep_workspace:
        shutil.rmtree(ws, ignore_errors=True)
    else:
        packed.workspace = ws
    return packed


def _used_npu_pools(report_json: Path) -> list[str]:
    try:
        report = json.loads(report_json.read_text(encoding="utf-8"))
        return [
            p["name"]
            for p in report.get("mempools", {}).get("pools", [])
            if p.get("used", 0) > 0 and p.get("name", "").startswith("npuRAM")
        ]
    except (OSError, ValueError, KeyError):
        return []


@dataclass
class Check:
    label: str
    ok: bool
    detail: str


def doctor(sdk_path: Path | None) -> list[Check]:
    """Can this machine build a model for that firmware? Changes nothing."""
    checks: list[Check] = []

    def add(label: str, ok: bool, detail: str) -> None:
        checks.append(Check(label, ok, detail))

    root = stedgeai.core_dir()
    cli = stedgeai.find_cli(root)
    if cli is None:
        add("ST Edge AI Core", False,
            f"not found under {root}: set STEDGEAI_CORE_DIR, or put stedgeai on PATH")
    else:
        try:
            proc = subprocess.run([str(cli), "--version"], capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=60)
            version = (proc.stdout.strip().splitlines() or [""])[0]
        except (OSError, subprocess.SubprocessError):
            version = ""
        add("ST Edge AI Core", True, f"{version}  {cli}".strip())

    gcc = stedgeai.find_arm_gcc()
    add("arm-none-eabi-gcc", gcc is not None,
        str(gcc) if gcc else "not found: STM32CubeCLT ships one under GNU-tools-for-STM32/bin")
    make = shutil.which("make")
    add("make", make is not None, make or "not found")

    fw_rt = None
    if sdk_path is None:
        add("firmware checkout", False, "pass --sdk with a HealthyLink Compute firmware checkout")
    else:
        try:
            fw_rt = stedgeai.find_sdk(sdk_path).rt_version
            add("firmware checkout", True, f"{sdk_path}, NPU runtime {stedgeai.rt_str(fw_rt)}")
        except ComputeError as exc:
            add("firmware checkout", False, str(exc))

    pack_rt = stedgeai.pack_ll_aton_version(root)
    add("ST pack runtime", pack_rt is not None,
        stedgeai.rt_str(pack_rt) if pack_rt else "could not read the pack's ll_aton_version.h")
    if fw_rt is not None and pack_rt is not None:
        same = fw_rt == pack_rt
        add("runtime match", same,
            "the ST pack and the firmware agree" if same
            else "MISMATCH: the module would refuse every model this pack builds")

    for module, what in (("cbor2", "cbor2"), ("yaml", "PyYAML")):
        try:
            __import__(module)
            add(what, True, "installed")
        except ImportError:
            add(what, False, "pip install 'protocentral-healthypi[compute]'")
    return checks
