# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Exercise a module's inference path from a PC, over HLink.

:func:`run_testset` loads recorded inputs one by one and compares each answer
with a reference. :func:`stream` pushes ECG in real time, as a HealthyPi 6 would,
and collects the results the module produces.

Two times are reported and never mixed. The *device* time is the module's own
cycle counter across the inference. The *round trip* or *lag* is this program's
clock and includes USB and framing, which is overhead of the bench.

Streaming needs numpy; running a test set needs only pyserial.
"""

from __future__ import annotations

import struct
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import link as hl
from .errors import ComputeError

Log = Callable[[str], None]

TESTSET_MAGIC = b"HLTS"
_TESTSET_HDR = struct.Struct("<4sHHIIIIII")

ECG_RATE = 500
CHUNK_MS = 20
CHUNK_SAMPLES = ECG_RATE * CHUNK_MS // 1000  # 10


def _quiet(_msg: str) -> None:
    pass


def _numpy():
    try:
        import numpy
    except ImportError as exc:
        raise ComputeError(
            "streaming needs numpy. Run: pip install 'protocentral-healthypi[compute]'", 4
        ) from exc
    return numpy


def summarise(values: list[float]) -> dict[str, float] | None:
    """min / p50 / p95 / max, or None when there is nothing to summarise."""
    if not values:
        return None
    s = sorted(values)
    return {
        "min": s[0],
        "p50": s[len(s) // 2],
        "p95": s[min(len(s) - 1, int(0.95 * len(s)))],
        "max": s[-1],
    }


def _active_model(link: hl.HlinkHost) -> str:
    name = link.status().active_name
    if not name:
        raise ComputeError(
            "no model is active on the module. "
            "Run `healthypi compute model activate <name>` first.",
            2,
        )
    return name


# --------------------------------------------------------------------------- #
# test set                                                                    #
# --------------------------------------------------------------------------- #


@dataclass
class TestSet:
    """Model inputs with, per record, a reference output and a label.

    File layout, little-endian: a 32-byte header -- magic ``HLTS``, u16 version,
    u16 header length, then u32 record count, input length, output length, record
    length, flags and a reserved word -- followed by the records. A record is the
    input tensor, the reference output and one label byte (0xFF = none). Flag bit
    0: references are present; 1: labels are present; 2: the inputs are synthetic.
    """

    __test__ = False  # not a pytest class, whatever its name says

    input_len: int
    output_len: int
    have_ref: bool
    have_labels: bool
    synthetic: bool
    records: list[tuple[bytes, bytes, int]]


def read_testset(path: Path) -> TestSet:
    try:
        blob = Path(path).read_bytes()
    except OSError as exc:
        raise ComputeError(f"cannot read the test set {path}: {exc.strerror}") from exc
    if len(blob) < _TESTSET_HDR.size or blob[:4] != TESTSET_MAGIC:
        raise ComputeError(f"{path} is not a test set (it starts with {blob[:4]!r})")
    _m, _ver, hdr_len, count, in_len, out_len, rec_len, flags, _r = _TESTSET_HDR.unpack_from(blob)
    if rec_len < in_len + out_len + 1:
        raise ComputeError(f"{path}: records of {rec_len} bytes cannot hold their contents")

    records = []
    for i in range(count):
        rec = blob[hdr_len + i * rec_len :][:rec_len]
        if len(rec) < rec_len:
            raise ComputeError(f"{path} is truncated: {i} of {count} records")
        records.append((rec[:in_len], rec[in_len : in_len + out_len], rec[in_len + out_len]))
    return TestSet(
        input_len=in_len,
        output_len=out_len,
        have_ref=bool(flags & 1),
        have_labels=bool(flags & 2),
        synthetic=bool(flags & 4),
        records=records,
    )


def _argmax_i8(raw: bytes) -> int:
    vals = [b - 256 if b > 127 else b for b in raw]
    return max(range(len(vals)), key=lambda i: vals[i]) if vals else -1


@dataclass
class RunReport:
    model: str
    runs: int = 0
    failures: int = 0
    have_ref: bool = False
    ref_agree: int = 0
    labelled: int = 0
    label_match: int = 0
    device_us: list[float] = field(default_factory=list)
    round_trip_ms: list[float] = field(default_factory=list)
    link_crc_errors: int = 0

    @property
    def ok(self) -> bool:
        """Something ran, nothing failed, and every answer matched the reference.

        Agreement with the reference, not accuracy: this tests the module, and
        how good the model is belongs to the model.
        """
        return (
            self.runs > 0
            and self.failures == 0
            and (not self.have_ref or self.ref_agree == self.runs)
        )

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "model": self.model,
            "runs": self.runs,
            "failures": self.failures,
            "ref_agree": self.ref_agree if self.have_ref else None,
            "labelled": self.labelled,
            "label_match": self.label_match,
            "device_us": summarise(self.device_us),
            "round_trip_ms": summarise(self.round_trip_ms),
            "link_crc_errors": self.link_crc_errors,
        }


def run_testset(
    link: hl.HlinkHost, ts: TestSet, *, limit: int = 0, print_every: int = 0, log: Log = _quiet
) -> RunReport:
    """Run ``limit`` records (0 = all) and compare with the reference."""
    rep = RunReport(model=_active_model(link), have_ref=ts.have_ref)
    records = ts.records[:limit] if limit else ts.records

    for i, (inp, ref, label) in enumerate(records):
        t0 = time.monotonic()
        total = link.tensor_load(inp)
        if total != len(inp):
            raise ComputeError(
                f"the active model's input is {total} bytes and the test set's is "
                f"{len(inp)}: the test set is for another model",
                2,
            )
        result = link.read_result(link.run())
        rtt = (time.monotonic() - t0) * 1000.0

        if result.run_status != 0:
            rep.failures += 1
            log(f"  ! record {i}: the run failed, errno {result.run_status}")
            continue

        rep.runs += 1
        rep.device_us.append(result.us)
        rep.round_trip_ms.append(rtt)

        expected = _argmax_i8(ref) if ts.have_ref else -1
        agrees = ts.have_ref and result.argmax == expected
        rep.ref_agree += agrees
        if ts.have_labels and label != 0xFF:
            rep.labelled += 1
            rep.label_match += result.argmax == label

        if i < 5 or (ts.have_ref and not agrees) or (print_every and i % print_every == 0):
            log(
                f"  run {i:<4} pred={result.argmax}({result.label or '?'}) "
                f"ref={expected} label={-1 if label == 0xFF else label} "
                f"agree={int(agrees)} conf={result.confidence} us={result.us} "
                f"cycles={result.cycles} rtt={rtt:.1f}ms"
            )

    rep.link_crc_errors = link.crc_errors
    return rep


# --------------------------------------------------------------------------- #
# stream                                                                      #
# --------------------------------------------------------------------------- #


def synthetic_ecg(seconds: float, bpm: float = 72.0, seed: int = 20260906):
    """A synthetic 500 Hz ECG in integer microvolts, plus its R-peak indices.

    NOT a physiological model and not claimed to be -- a QRS-shaped spike with
    a P and a T wave, at a fixed rate with a little jitter. Its value is that
    the R-peak positions are KNOWN, so a beat marker can be sent at exactly the
    right moment and the windower's placement is testable end to end without a
    detector in the way.
    """
    np = _numpy()

    rng = np.random.default_rng(seed)
    n = int(seconds * ECG_RATE)
    t = np.arange(n) / ECG_RATE
    sig = np.zeros(n)

    period = 60.0 / bpm
    peaks = []
    beat_t = 0.5

    while beat_t < seconds - 1.0:
        idx = int(beat_t * ECG_RATE)
        peaks.append(idx)

        local = t - beat_t
        sig += 1100.0 * np.exp(-(local**2) / (2 * 0.010**2))     # QRS
        sig += -180.0 * np.exp(-((local - 0.03) ** 2) / (2 * 0.015**2))  # S
        sig += 150.0 * np.exp(-((local + 0.16) ** 2) / (2 * 0.025**2))   # P
        sig += 300.0 * np.exp(-((local - 0.26) ** 2) / (2 * 0.055**2))   # T

        beat_t += period * (1.0 + 0.03 * float(rng.standard_normal()))

    sig += 45.0 * np.sin(2 * np.pi * 0.25 * t)      # baseline wander
    sig += rng.normal(0.0, 6.0, n)                  # noise

    return np.round(sig).astype("int32"), peaks


def detect_r_peaks(sig, rate: int = ECG_RATE):
    """A HOST-SIDE R-peak detector. Deliberately simple, and labelled as such.

    Squared first difference, moving-average integration, adaptive threshold,
    250 ms refractory -- a stripped-down Pan-Tompkins. It exists so a recording has
    beat markers to send; it is NOT the detector the HealthyPi 6 runs, it has
    not been validated against an annotated database, and no result printed by
    this program should be read as saying anything about its accuracy.

    Where beat positions are known -- `--synthetic` -- they are used directly
    and this is not called.
    """
    np = _numpy()

    x = np.asarray(sig, dtype="float64")
    d = np.diff(x, prepend=x[0])
    sq = d * d

    win = max(1, int(0.12 * rate))
    integ = np.convolve(sq, np.ones(win) / win, mode="same")

    thresh = 0.35 * float(np.mean(integ) + 3.0 * np.std(integ))
    refractory = int(0.25 * rate)

    peaks = []
    i = 1
    while i < len(integ) - 1:
        if integ[i] > thresh and integ[i] >= integ[i - 1] and integ[i] >= integ[i + 1]:
            lo = max(0, i - int(0.05 * rate))
            hi = min(len(x), i + int(0.05 * rate))
            peaks.append(lo + int(np.argmax(np.abs(x[lo:hi]))))
            i += refractory
        else:
            i += 1

    return peaks


def read_hp6_ecg(path: Path):
    """Lead II in microvolts, from a ``.HP6`` recording or a raw stream capture."""
    np = _numpy()
    from .. import hp6

    path = Path(path)
    try:
        try:
            _hdr, blocks = hp6.read_file(path)
        except hp6.Hp6Error:
            # A live capture can start in the middle of a frame; the reader
            # finds the first whole one.
            blocks = hp6.read_stream(path.read_bytes())
        samples = [
            s.lead_ii
            for b in blocks
            if b.crc_ok and b.channel == hp6.Channel.ECG
            for s in b.samples()
        ]
    except OSError as exc:
        raise ComputeError(f"cannot read {path}: {exc.strerror}") from exc
    if not samples:
        raise ComputeError(f"{path}: no ECG frames found")
    return np.asarray(samples, dtype="int32")


def read_beats(path: Path) -> list[int]:
    """Whitespace-separated R-peak positions, as sample indices."""
    try:
        return [int(x) for x in Path(path).read_text(encoding="utf-8").split()]
    except (OSError, ValueError) as exc:
        raise ComputeError(f"cannot read beat positions from {path}: {exc}") from exc


@dataclass
class StreamReport:
    model: str
    samples: int = 0
    seconds: float = 0.0
    beats_sent: int = 0
    results: list[tuple[hl.Result, float]] = field(default_factory=list)
    #: ms between a beat and the last sample its window needs: a lag no result
    #: can beat, so it is reported apart from what the system adds
    window_tail_ms: float = 0.0
    device_errors: dict[str, int] = field(default_factory=dict)
    link_crc_errors: int = 0

    def as_dict(self) -> dict:
        lags = [lag for _, lag in self.results]
        return {
            "model": self.model,
            "samples": self.samples,
            "seconds": round(self.seconds, 3),
            "beats_sent": self.beats_sent,
            "results": len(self.results),
            "classes": dict(sorted(Counter(r.label or str(r.argmax) for r, _ in self.results).items())),
            "device_us": summarise([float(r.us) for r, _ in self.results]),
            "lag_ms": summarise(lags),
            "window_tail_ms": self.window_tail_ms,
            "lag_beyond_window_ms": summarise([x - self.window_tail_ms for x in lags]),
            "device_errors": self.device_errors,
            "link_crc_errors": self.link_crc_errors,
        }


def stream(link: hl.HlinkHost, sig, peaks: list[int], *, log: Log = _quiet) -> StreamReport:
    """Push 500 Hz lead-II ECG in real time with beat markers; collect results."""
    rep = StreamReport(model=_active_model(link))

    try:
        mi = link.model_info(rep.model)
    except hl.HlinkError:
        mi = None
    if mi is not None:
        triggered = mi.window_mode == 1
        log(f"window     {mi.window} samples at {mi.rate_hz} Hz, "
            f"{'on each beat' if triggered else 'sliding'}, channel {mi.channel}")
        if triggered and mi.rate_hz:
            rep.window_tail_ms = max(mi.window - mi.pre_trigger, 0) * 1000.0 / mi.rate_hz
            log(f"           no result can come sooner than {rep.window_tail_ms:.0f} ms "
                "after its beat")
        if not triggered:
            log("           a sliding window ignores the beat markers sent below")

    link.reset()

    todo = sorted(peaks)
    beat_i = 0
    t_start = time.monotonic()

    def poll() -> bool:
        r = link.result_poll()
        if r is None:
            return False
        lag = (time.monotonic() - t_start) * 1000.0 - r.t_ms
        rep.results.append((r, lag))
        log(f"  t={r.t_ms / 1000.0:7.2f}s  {r.label or '?':<3} argmax={r.argmax} "
            f"conf={r.confidence:3d} us={r.us:5d}  lag={lag:6.1f}ms"
            + ("  LOW CONFIDENCE" if r.low_confidence else ""))
        return True

    for start in range(0, len(sig), CHUNK_SAMPLES):
        chunk = sig[start : start + CHUNK_SAMPLES]
        t_ms = start * 1000 // ECG_RATE

        # Pace to the END of the chunk, not its start. Sent earlier, it holds
        # samples that have not happened yet, and results come back with a
        # negative lag.
        due = t_start + (t_ms + CHUNK_MS) / 1000.0
        now = time.monotonic()
        if due > now:
            time.sleep(due - now)

        link.stream_push(hl.CH_ECG_LEAD_II, [int(x) for x in chunk], t_ms)
        rep.samples += len(chunk)

        while beat_i < len(todo) and todo[beat_i] < start + len(chunk):
            link.stream_event(hl.EVENT_BEAT, todo[beat_i] * 1000 // ECG_RATE)
            rep.beats_sent += 1
            beat_i += 1

        while poll():
            pass

    # Whatever is still in flight.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if not poll():
            time.sleep(0.02)

    rep.seconds = time.monotonic() - t_start
    s = link.status()
    rep.device_errors = {"crc": s.err_crc, "dispatch": s.err_dispatch, "overrun": s.err_overrun}
    rep.link_crc_errors = link.crc_errors
    return rep
