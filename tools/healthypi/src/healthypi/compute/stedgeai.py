# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Run ST Edge AI Core's relocatable model generation.

ST's tools are not part of this package and are not redistributed with it. You
need, installed separately:

* **ST Edge AI Core** 4.0, found through ``STEDGEAI_CORE_DIR``. The online
  Developer Cloud does not offer the relocatable generation used here.
* **arm-none-eabi-gcc** and ``make``. STM32CubeCLT ships the compiler. The
  Zephyr SDK's ``arm-zephyr-eabi`` is a different toolchain and will not do.
* a checkout of the **module's firmware** (``--sdk``), which holds the compiler
  profile and memory-pool files that describe the module, and states the NPU
  runtime version a model must match.

One command does the work::

    stedgeai generate -m model.tflite --target stm32n6 \\
        --st-neural-art <profile>@<profile.json> --reloc -n <name>

It writes ``<name>_rel.bin``, the relocatable binary that goes into a ``.hlm``,
and ``<name>_generate_rel.json``, the report every size here is read from.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ComputeError

DEFAULT_CORE_DIR = "/Applications/ST/STEdgeAI/4.0"

# Where CubeCLT usually keeps the bare-metal GCC. Tried only when
# arm-none-eabi-gcc is not already on PATH.
CUBECLT_GCC_HINTS = (
    "/opt/ST/STM32CubeCLT_1.21.0/GNU-tools-for-STM32/bin",
    "/opt/ST/STM32CubeCLT/GNU-tools-for-STM32/bin",
    "C:/ST/STM32CubeCLT/GNU-tools-for-STM32/bin",
)

#: Profile used by default, and the file in the SDK that defines it.
PROFILE_NAME = "hlc"
PROFILE_FILE = "neural_art_hlc.json"

#: Where in a firmware checkout ``profiles/`` and ``mpools/`` are looked for.
SDK_TOOL_DIRS = ("tools/hlc", "tools")


class StEdgeAiError(ComputeError):
    """The pack is missing, misconfigured, or the generation failed."""


@dataclass(frozen=True)
class Sdk:
    """The parts of a module firmware checkout that building a model needs."""

    root: Path
    profile_file: Path
    mpools: Path
    #: NPU runtime (LL_ATON) version the firmware carries
    rt_version: tuple[int, int, int, int]


def rt_str(rt: tuple[int, int, int, int]) -> str:
    return "%d.%d.%d-%d" % rt


def firmware_rt_version(root: Path) -> tuple[int, int, int, int]:
    """The NPU runtime version a firmware checkout carries.

    Parsed from its ``hlc_version.h`` instead of being repeated here: a model
    built for any other runtime is refused at install.
    """
    header = root / "app" / "src" / "hlc_version.h"
    try:
        text = header.read_text(encoding="utf-8")
    except OSError as exc:
        raise StEdgeAiError(
            f"{root} is not a HealthyLink Compute firmware checkout: "
            f"cannot read {header}"
        ) from exc
    out = []
    for part in ("MAJOR", "MINOR", "MICRO", "DEV"):
        m = re.search(rf"^\s*#define\s+HLC_LL_ATON_VERSION_{part}\s+(\d+)", text, re.M)
        if not m:
            raise StEdgeAiError(f"{header} does not define HLC_LL_ATON_VERSION_{part}")
        out.append(int(m.group(1)))
    return tuple(out)  # type: ignore[return-value]


def find_sdk(path: str | Path) -> Sdk:
    """Check a firmware checkout and locate what a build needs in it."""
    root = Path(path).expanduser().resolve()
    rt = firmware_rt_version(root)
    for rel in SDK_TOOL_DIRS:
        profile, pools = root / rel / "profiles" / PROFILE_FILE, root / rel / "mpools"
        if profile.is_file() and pools.is_dir():
            return Sdk(root=root, profile_file=profile, mpools=pools, rt_version=rt)
    raise StEdgeAiError(
        f"{root} has no profiles/{PROFILE_FILE} with an mpools folder beside "
        f"profiles, in any of: {', '.join(SDK_TOOL_DIRS)}"
    )


@dataclass
class RelocResult:
    """What one successful `--reloc` generation produced."""

    name: str
    binary: Path
    params: Path | None
    report_json: Path
    report_txt: Path | None
    c_info: Path | None

    rt_version: tuple[int, int, int, int] = (0, 0, 0, 0)
    rt_version_desc: str = ""

    img_size: int = 0
    params_size: int = 0
    acts_size: int = 0
    ext_ram_size: int = 0
    xip_size: int = 0
    copy_size: int = 0

    inputs: list[dict] = field(default_factory=list)
    outputs: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        lines = [
            f"  binary        {self.img_size:,} B",
            f"  weights       {self.params_size:,} B",
            f"  activations   {self.acts_size:,} B  (NPU RAM pools)",
            f"  exec RAM      {self.copy_size:,} B in COPY mode "
            f"({self.xip_size:,} B would do for XIP)",
            f"  external RAM  {self.ext_ram_size:,} B",
            f"  LL_ATON       {'.'.join(str(v) for v in self.rt_version[:3])}"
            f"-{self.rt_version[3]}  ({self.rt_version_desc})",
        ]
        return "\n".join(lines)


def core_dir() -> Path:
    """The ST Edge AI Core install, from STEDGEAI_CORE_DIR or the default."""
    return Path(os.environ.get("STEDGEAI_CORE_DIR", DEFAULT_CORE_DIR))


def find_cli(root: Path | None = None) -> Path | None:
    """The `stedgeai` executable inside a pack, whichever host it is built for."""
    root = root or core_dir()
    for rel in (
        "Utilities/macarm/stedgeai",
        "Utilities/mac/stedgeai",
        "Utilities/linux/stedgeai",
        "Utilities/windows/stedgeai.exe",
    ):
        cand = root / rel
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand

    on_path = shutil.which("stedgeai")
    return Path(on_path) if on_path else None


def find_arm_gcc() -> Path | None:
    """arm-none-eabi-gcc, on PATH or in one of the CubeCLT locations."""
    found = shutil.which("arm-none-eabi-gcc")
    if found:
        return Path(found)

    for hint in CUBECLT_GCC_HINTS:
        cand = Path(hint) / "arm-none-eabi-gcc"
        if cand.is_file():
            return cand

    return None


def pack_ll_aton_version(root: Path | None = None) -> tuple[int, int, int, int] | None:
    """The LL_ATON version a pack would generate models against.

    Read from the pack's own `ll_aton_version.h`. If it differs from what the
    firmware carries, that firmware refuses every model this pack builds.
    """
    root = root or core_dir()
    header = root / "Middlewares/ST/AI/Npu/ll_aton/ll_aton_version.h"
    if not header.is_file():
        return None

    text = header.read_text(encoding="utf-8", errors="replace")
    out = []
    for suffix in ("MAJOR", "MINOR", "MICRO", "DEV"):
        m = re.search(r"^#define\s+LL_ATON_VERSION_%s\s+\(?(\d+)\)?" % suffix, text, re.M)
        if not m:
            return None
        out.append(int(m.group(1)))

    return tuple(out)  # type: ignore[return-value]


def _environment(root: Path) -> dict[str, str]:
    """A copy of os.environ with STEDGEAI_CORE_DIR set and GCC reachable."""
    env = dict(os.environ)
    env["STEDGEAI_CORE_DIR"] = str(root)

    if shutil.which("arm-none-eabi-gcc") is None:
        gcc = find_arm_gcc()
        if gcc is not None:
            env["PATH"] = str(gcc.parent) + os.pathsep + env.get("PATH", "")

    return env


def _parse_report(path: Path, result: RelocResult) -> None:
    """Fill a RelocResult from `<name>_generate_rel.json`.

    Every number this tool reports and stamps into a .hlm manifest comes from
    here rather than from scraped console output, so the figures in a package
    are the generator's own.
    """
    data = json.loads(path.read_text(encoding="utf-8"))

    img = data.get("reloc_binary_image", {})
    result.img_size = int(img.get("img_size", 0))
    result.xip_size = int(img.get("xip_size", 0))
    result.copy_size = int(img.get("copy_size", 0))

    rt = img.get("rt_context", {})
    result.params_size = int(rt.get("params_sz", img.get("img_params_size", 0)))
    result.acts_size = int(rt.get("acts_sz", img.get("acts_size", 0)))
    result.ext_ram_size = int(rt.get("ext_ram_sz", 0))
    result.rt_version_desc = str(rt.get("rt_version_desc", ""))

    ver = data.get("compiler", {}).get("version", {})
    if ver:
        result.rt_version = (
            int(ver.get("major", 0)),
            int(ver.get("minor", 0)),
            int(ver.get("patch", 0)),
            int(ver.get("build", 0)),
        )

    io = data.get("io", {})
    result.inputs = list(io.get("inputs", []))
    result.outputs = list(io.get("outputs", []))


def quantisation_from_c_info(c_info: Path) -> tuple[list[dict], list[dict]]:
    """Read the model's input/output scale and zero-point.

    From `graphs[0].original_inputs/original_outputs` in `<name>_c_info.json`.
    These are the affine parameters of the ORIGINAL model, which is what a host
    filling the input tensor needs -- not the internal per-channel weight
    scales, which also live in that file and are of no use here.

    Returns two lists of {name, shape, dtype, scale, zero_point}.
    """
    data = json.loads(c_info.read_text(encoding="utf-8"))
    graphs = data.get("graphs") or []
    if not graphs:
        return [], []

    def convert(entries: list) -> list[dict]:
        out = []
        for t in entries:
            fmt = t.get("data_format", {})
            scales = fmt.get("scale") or [1.0]
            zeros = fmt.get("zero") or [0]
            bits = int(fmt.get("size", 8))
            signed = str(fmt.get("type", "SIGNED")).upper() == "SIGNED"
            if bits == 8:
                dtype = "s8" if signed else "u8"
            elif bits == 16:
                dtype = "s16"
            else:
                dtype = "f32"
            out.append(
                {
                    "name": t.get("name", ""),
                    "shape": list(t.get("shape", [])),
                    "dtype": dtype,
                    "scale": float(scales[0]),
                    "zero_point": int(zeros[0]),
                }
            )
        return out

    g = graphs[0]
    return convert(g.get("original_inputs", [])), convert(g.get("original_outputs", []))


def generate(
    model: Path,
    name: str,
    workspace: Path,
    *,
    sdk: Sdk,
    profile: str = PROFILE_NAME,
    reloc_options: str = "",
    root: Path | None = None,
    extra_args: list[str] | None = None,
    trace: Callable[[str], None] | None = None,
) -> RelocResult:
    """Run one relocatable generation and return what it produced.

    `workspace` is created and used for everything: the CLI's `--output` and
    `--workspace` both go inside it, so a build leaves one directory that can be
    inspected or deleted whole.
    """
    root = root or core_dir()
    cli = find_cli(root)

    if cli is None:
        raise StEdgeAiError(
            f"no stedgeai executable under {root} -- install ST Edge AI Core 4.0 "
            f"or set STEDGEAI_CORE_DIR"
        )
    if not model.is_file():
        raise StEdgeAiError(f"no such model: {model}")

    if find_arm_gcc() is None:
        raise StEdgeAiError(
            "arm-none-eabi-gcc not found. The relocatable build compiles the model "
            "position-independently and needs the bare-metal GNU Arm toolchain "
            "(STM32CubeCLT ships one under GNU-tools-for-STM32/bin). The Zephyr "
            "SDK's arm-zephyr-eabi is a different toolchain and will not do."
        )

    # Absolute, because the CLI below runs with the workspace as its directory.
    workspace = workspace.resolve()
    model = model.resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    out_dir = workspace / "out"
    ws_dir = workspace / "ws"

    # The profile names its memory pool with a path relative to the WORKING
    # DIRECTORY, not to the profile file, so both are copied into the workspace
    # and the CLI runs there. Used in place, it silently looks for ./mpools/
    # next to wherever the caller is.
    staged_profile = workspace / sdk.profile_file.name
    shutil.copy2(sdk.profile_file, staged_profile)
    shutil.copytree(sdk.mpools, workspace / "mpools", dirs_exist_ok=True)

    cmd = [
        str(cli),
        "generate",
        "-m",
        str(model),
        "--target",
        "stm32n6",
        "--st-neural-art",
        f"{profile}@./{staged_profile.name}",
        "--name",
        name,
        "--output",
        str(out_dir),
        "--workspace",
        str(ws_dir),
    ]
    cmd += ["--reloc"] + ([reloc_options] if reloc_options else [])
    cmd += extra_args or []

    if trace:
        trace("+ " + " ".join(cmd))

    proc = subprocess.run(
        cmd,
        cwd=workspace,
        env=_environment(root),
        # The CLI asks "Do you allow statistics to improve the command line?" on
        # first use. Closing stdin makes it take the default instead of waiting
        # for a human who is not there.
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )

    log = workspace / "stedgeai.log"
    log.write_text(proc.stdout + "\n----- stderr -----\n" + proc.stderr, encoding="utf-8")

    if proc.returncode != 0:
        tail = "\n".join((proc.stdout + proc.stderr).splitlines()[-25:])
        raise StEdgeAiError(
            f"stedgeai generate failed (exit {proc.returncode}). Full log: {log}\n\n{tail}"
        )

    binary = out_dir / f"{name}_rel.bin"
    if not binary.is_file():
        raise StEdgeAiError(
            f"stedgeai reported success but {binary} is missing. Full log: {log}"
        )

    report_json = out_dir / f"{name}_generate_rel.json"
    if not report_json.is_file():
        raise StEdgeAiError(f"missing generation report {report_json}")

    params = out_dir / f"{name}_rel_params.bin"
    c_info = out_dir / f"{name}_c_info.json"
    report_txt = out_dir / f"{name}_generate_report.txt"

    result = RelocResult(
        name=name,
        binary=binary,
        params=params if params.is_file() else None,
        report_json=report_json,
        report_txt=report_txt if report_txt.is_file() else None,
        c_info=c_info if c_info.is_file() else None,
    )
    _parse_report(report_json, result)

    return result
