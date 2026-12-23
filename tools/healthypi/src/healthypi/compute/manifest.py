# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Build the CBOR manifest that travels inside a .hlm package.

===========================================================================
MANIFEST SCHEMA  (mirrors the firmware's app/src/engine/hlm_manifest.h)
---------------------------------------------------------------------------
{
  "inputs":  [ {"name": str, "dtype": "s8"|"u8"|"s16"|"f32",
                "shape": [int, ...], "scale": float, "zero_point": int,
                "source": {"channel": str, "rate_hz": int,
                           "window": int, "hop": int,
                           "trigger": "none"|"beat", "pre_fraction": float,
                           "preproc": [str, ...]}} ],
  "outputs": [ {"name": str, "dtype": ..., "shape": [...],
                "scale": float, "zero_point": int,
                "post": {"kind": "argmax"|"softmax"|"none",
                         "labels": [str, ...], "threshold": float}} ],
  "requirements": {"exec_ram_min": int, "model_ram_min": int,
                   "acts_pools": [str, ...]}
}
===========================================================================

WHY THE MANIFEST EXISTS. `ll_aton_reloc_get_input_buffers_info()` tells the
device the SHAPE of the input tensor. It does not tell it that the 187 int8
values are an ECG beat sampled at 125 Hz, z-score normalised, quantised with
scale 0.0563 and zero point -32, and that the five outputs are called N, S, V,
F and Q. Those facts belong to the model, not to the firmware -- which is the
entire point of not compiling a model into the firmware.

WHAT THE TOOL FILLS IN. The author writes a YAML file with the parts only a
human knows: the labels, the channel, the sample rate, the post-processing. The
dtype, shape, scale and zero_point come from the generator's own
`<name>_c_info.json`, and the RAM requirements from
`<name>_generate_rel.json`. Anything the YAML states explicitly wins, and a
disagreement with the generator is reported rather than silently resolved.

ENCODING. Definite-length CBOR from `cbor2`, canonical off. Floats are written
as 32-bit (`canonical=False` plus an explicit float32 pass would be more work
than it is worth; the device's decoder reads half, single and double). No tags,
no indefinite lengths, no bignums -- the device's decoder rejects all three.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .errors import ComputeError
from .hlm import HDR_LEN

# Mirrors the bounds in the firmware. The device REFUSES a
# manifest that exceeds them rather than truncating -- a silently shortened
# label list misnames classifications with no error anywhere -- so the tool
# refuses too, where the author can still fix it.
MAX_IO = 4
MAX_DIMS = 6
MAX_LABELS = 16
LABEL_LEN = 16
TNAME_LEN = 24
CHANNEL_LEN = 16

DTYPES = ("s8", "u8", "s16", "f32")
POST_KINDS = ("none", "argmax", "softmax")

# How a window is cut out of the sample stream. "none" is sliding (window/hop);
# "beat" centres the window on a STREAM_EVENT R-peak marker with
# `pre_fraction` of it before the peak. Mirrors enum hlm_trigger.
TRIGGERS = ("none", "beat")

# Preprocessing step names the device knows, mirroring enum hlm_preproc_id.
# "resample_125" and "resample" are the same
# step: the target rate comes from source.rate_hz, not from the name.
#
# The tool refuses an unknown step rather than letting the device turn it into
# HLM_PRE_NONE at install time, where the author is no longer around to fix it.
PREPROC_STEPS = ("resample", "resample_125", "zscore", "z_score", "quantise", "quantize")

# Steps the device applies in one place at most. Listing "resample" twice is
# always a mistake and the device would run it twice.
MAX_PREPROC = 4

# The manifest section is padded so the model binary that follows it starts on
# an 8-byte boundary: ll_aton_reloc_install() requires that of file_ptr, and the
# device installs the binary where it lies rather than copying it again.
BINARY_ALIGN = 8


class ManifestError(ComputeError):
    """The manifest cannot be built as described."""


def _cbor2():
    """cbor2, imported on use so that the bounds above need no extra."""
    try:
        import cbor2
    except ImportError as exc:
        raise ManifestError(
            "model manifests need cbor2. "
            "Run: pip install 'protocentral-healthypi[compute]'",
            4,
        ) from exc
    return cbor2


def _check_str(value: str, cap: int, what: str) -> str:
    text = str(value)
    if len(text.encode("utf-8")) >= cap:
        raise ManifestError(
            f"{what} '{text}' is {len(text.encode('utf-8'))} bytes; the device's "
            f"field holds {cap - 1} plus a NUL"
        )
    return text


def _tensor(spec: dict, generated: dict | None, index: int, what: str) -> dict:
    """One input or output, YAML over generator, with disagreements reported."""
    out: dict = {}
    gen = generated or {}

    name = spec.get("name") or gen.get("name") or f"{what}{index}"
    out["name"] = _check_str(name, TNAME_LEN, f"{what} name")

    dtype = spec.get("dtype") or gen.get("dtype")
    if dtype not in DTYPES:
        raise ManifestError(
            f"{what} {index}: dtype {dtype!r} is not one of {', '.join(DTYPES)}"
        )
    out["dtype"] = dtype

    shape = spec.get("shape") or gen.get("shape") or []
    shape = [int(d) for d in shape]
    if not shape:
        raise ManifestError(f"{what} {index}: no shape, and the generator reported none")
    if len(shape) > MAX_DIMS:
        raise ManifestError(
            f"{what} {index}: {len(shape)} dimensions; the device holds {MAX_DIMS}"
        )
    out["shape"] = shape

    scale = spec.get("scale", gen.get("scale"))
    zero = spec.get("zero_point", gen.get("zero_point"))
    out["scale"] = float(scale if scale is not None else 1.0)
    out["zero_point"] = int(zero if zero is not None else 0)

    return out


def _warn_mismatch(spec: dict, gen: dict, what: str, index: int, warnings: list[str]) -> None:
    for key in ("dtype", "shape", "scale", "zero_point"):
        if key not in spec or key not in gen:
            continue
        stated, actual = spec[key], gen[key]
        if key == "shape":
            stated, actual = [int(x) for x in stated], [int(x) for x in actual]
        if key == "scale":
            if abs(float(stated) - float(actual)) <= 1e-9 * max(1.0, abs(float(actual))):
                continue
        elif stated == actual:
            continue
        warnings.append(
            f"{what} {index}: manifest says {key}={stated!r}, the generated model "
            f"says {actual!r} -- the model wins on the device"
        )


@dataclass
class BuiltManifest:
    cbor: bytes
    warnings: list[str]

    @property
    def padded(self) -> bytes:
        """The manifest padded so the binary after it is 8-byte aligned.

        The pad is trailing zero bytes. The device's decoder stops at the end of
        the top-level map and never looks at them.
        """
        pad = (-(HDR_LEN + len(self.cbor))) % BINARY_ALIGN
        return self.cbor + b"\0" * pad


def build(
    spec: dict,
    *,
    gen_inputs: list[dict] | None = None,
    gen_outputs: list[dict] | None = None,
    exec_ram_min: int = 0,
    model_ram_min: int = 0,
    acts_pools: list[str] | None = None,
) -> BuiltManifest:
    """Encode a manifest from a YAML-shaped dict plus the generator's findings."""
    warnings: list[str] = []
    gen_inputs = gen_inputs or []
    gen_outputs = gen_outputs or []

    in_specs = spec.get("inputs") or [{}] * len(gen_inputs)
    out_specs = spec.get("outputs") or [{}] * len(gen_outputs)

    if len(in_specs) > MAX_IO or len(out_specs) > MAX_IO:
        raise ManifestError(f"the device holds at most {MAX_IO} inputs and {MAX_IO} outputs")

    inputs = []
    for i, s in enumerate(in_specs):
        s = s or {}
        gen = gen_inputs[i] if i < len(gen_inputs) else None
        if gen:
            _warn_mismatch(s, gen, "input", i, warnings)
        t = _tensor(s, gen, i, "input")

        source = s.get("source") or {}
        if source:
            src: dict = {}
            if "channel" in source:
                src["channel"] = _check_str(source["channel"], CHANNEL_LEN, "channel")
            for key in ("rate_hz", "window", "hop"):
                if key in source:
                    src[key] = int(source[key])

            trigger = str(source.get("trigger", "none")).lower()
            if trigger not in TRIGGERS:
                raise ManifestError(
                    f"input {i}: source.trigger {trigger!r} is not one of "
                    f"{', '.join(TRIGGERS)}"
                )
            if trigger != "none":
                src["trigger"] = trigger

            if "pre_fraction" in source:
                frac = float(source["pre_fraction"])
                if not 0.0 <= frac < 1.0:
                    raise ManifestError(
                        f"input {i}: source.pre_fraction {frac} is not in [0, 1)"
                    )
                src["pre_fraction"] = frac
            elif trigger == "beat":
                warnings.append(
                    f"input {i}: trigger 'beat' with no pre_fraction -- the device "
                    f"will place the event at the start of the window"
                )

            steps = source.get("preproc") or []
            if steps:
                if len(steps) > MAX_PREPROC:
                    raise ManifestError(
                        f"input {i}: {len(steps)} preproc steps; the device holds "
                        f"{MAX_PREPROC}"
                    )
                for step in steps:
                    if str(step) not in PREPROC_STEPS:
                        raise ManifestError(
                            f"input {i}: preproc step {step!r} is not one of "
                            f"{', '.join(PREPROC_STEPS)}"
                        )
                src["preproc"] = [str(p) for p in steps]

            if trigger == "beat" and not source.get("hop"):
                # Harmless, but it means the YAML describes two cutting modes.
                warnings.append(
                    f"input {i}: trigger 'beat' makes source.hop unused"
                )

            t["source"] = src

        inputs.append(t)

    outputs = []
    for i, s in enumerate(out_specs):
        s = s or {}
        gen = gen_outputs[i] if i < len(gen_outputs) else None
        if gen:
            _warn_mismatch(s, gen, "output", i, warnings)
        t = _tensor(s, gen, i, "output")

        post = s.get("post") or {}
        if post:
            kind = str(post.get("kind", "none"))
            if kind not in POST_KINDS:
                raise ManifestError(
                    f"output {i}: post.kind {kind!r} is not one of {', '.join(POST_KINDS)}"
                )
            p: dict = {"kind": kind}

            labels = post.get("labels") or []
            if labels:
                if len(labels) > MAX_LABELS:
                    raise ManifestError(
                        f"output {i}: {len(labels)} labels; the device holds {MAX_LABELS}"
                    )
                elems = t["shape"][-1] if t["shape"] else 0
                if elems and len(labels) != elems:
                    warnings.append(
                        f"output {i}: {len(labels)} labels for {elems} values -- "
                        f"the device will print an index for the rest"
                    )
                p["labels"] = [_check_str(x, LABEL_LEN, "label") for x in labels]

            if "threshold" in post:
                p["threshold"] = float(post["threshold"])

            t["post"] = p

        outputs.append(t)

    requirements: dict = {}
    if exec_ram_min:
        requirements["exec_ram_min"] = int(exec_ram_min)
    if model_ram_min:
        requirements["model_ram_min"] = int(model_ram_min)
    if acts_pools:
        requirements["acts_pools"] = [str(p) for p in acts_pools]

    doc: dict = {"inputs": inputs, "outputs": outputs}
    if requirements:
        doc["requirements"] = requirements

    return BuiltManifest(cbor=_cbor2().dumps(doc, canonical=False), warnings=warnings)


def decode(blob: bytes) -> dict:
    """Read a manifest back."""
    return _cbor2().loads(blob)


def load_yaml(path: Path) -> dict:
    try:
        import yaml
    except ImportError as exc:
        raise ManifestError(
            "reading a manifest.yaml needs PyYAML. "
            "Run: pip install 'protocentral-healthypi[compute]'",
            4,
        ) from exc

    try:
        with Path(path).open(encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ManifestError(f"{path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ManifestError(f"{path}: expected a mapping at the top level")

    return data
