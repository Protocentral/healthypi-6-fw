# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""The Compute module's HLink client, port finding and bench, with no hardware."""

from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest

serial = pytest.importorskip("serial")

from hlink_fake import FakeModule, FakeSerial, frame

from healthypi.compute import bench, link, ports
from healthypi.compute.errors import ComputeError


@pytest.fixture
def connect(monkeypatch):
    def make(module=None, noise=b"", **kw):
        port = FakeSerial(module or FakeModule(), noise)
        monkeypatch.setattr(serial, "Serial", lambda *a, **k: port)
        kw.setdefault("timeout", 0.05)
        host = link.HlinkHost("/dev/fake", **kw)
        return host

    return make


# --- framing -----------------------------------------------------------------


def test_crc_check_value():
    assert link.crc16(b"123456789") == 0x29B1


def test_a_request_is_framed_as_specified(connect):
    host = connect()
    host.ping(b"abc")
    assert bytes(host.ser.written) == frame(0x01, 0, b"abc")


def test_noise_and_a_corrupt_frame_are_skipped(connect):
    bad = bytearray(frame(0x01, 1, b"abc"))
    bad[-1] ^= 0xFF
    host = connect(noise=b"boot\xa5\xa5\x00" + bytes(bad))
    assert host.ping(b"abc") == b"abc"
    assert host.crc_errors == 1


def test_a_late_reply_to_another_command_is_discarded(connect):
    host = connect(noise=frame(0x04, 1, b""))
    assert host.ping(b"abc") == b"abc"


def test_silence_is_a_timeout_with_exit_code_3(connect):
    class Mute(FakeModule):
        def handle(self, cmd, p):
            return None

    with pytest.raises(link.HlinkTimeout) as e:
        connect(Mute()).ping()
    assert e.value.code == 3


def test_an_error_frame_names_the_command_and_status(connect):
    class No(FakeModule):
        def handle(self, cmd, p):
            return 0x03, b"\x05"

    with pytest.raises(link.HlinkError, match="RUN -> NO_MODEL"):
        connect(No()).run()


# --- commands ----------------------------------------------------------------


def test_info_status_and_models(connect):
    host = connect()
    i = host.info()
    assert (i.proto_major, i.fw, i.frame_size, i.cap_names()) == (
        2, (2, 0, 2), 256, ["engine", "stream", "registry", "results"])
    s = host.status()
    assert (s.active_name, s.runs_ok, s.err_overrun, s.uptime_ms) == ("beats", 10, 5, 123456)
    assert [(m.name, m.size, m.ok, m.active) for m in host.models()] == [
        ("beats", 5000, 0, True), ("other", 5001, 1, False)]


def test_model_info(connect):
    mi = connect().model_info("beats")
    assert (mi.inp.dims, mi.inp.scale, mi.inp.zero_point) == ([1, 8, 1], 0.5, -3)
    assert (mi.out.dims, mi.window, mi.pre_trigger, mi.channel) == ([1, 3], 187, 94, "ecg")
    assert mi.labels == ["N", "S", "V"]


def test_a_result_is_waited_for_and_paged(connect):
    module = FakeModule()
    module.pending = 2
    host = connect(module)
    assert host.tensor_load(bytes([1, 2, 250, 0, 0, 0, 0, 0]), chunk=3) == 8
    r = host.read_result(host.run())
    assert (r.argmax, r.label, r.scores_int8()) == (1, "S", [1, 2, -6])


def test_stream_push_carries_channel_time_and_samples(connect):
    host = connect()
    assert host.stream_push(link.CH_ECG_LEAD_II, [1, -2], 1234) == 2
    cmd, payload = host.ser.module.requests[-1]
    assert (cmd, payload) == (0x30, struct.pack("<BBHQii", 2, 0, 2, 1234, 1, -2))


# --- ports -------------------------------------------------------------------


def port(name, vid=0x0483, pid=0x5740, location=None):
    return SimpleNamespace(device=name, vid=vid, pid=pid, location=location, description="")


@pytest.fixture
def usb(monkeypatch):
    def plug(*found):
        monkeypatch.setattr(ports, "_comports", lambda: list(found))

    return plug


@pytest.mark.parametrize(
    "pair",
    [
        # Linux: the interface number is in the location, not the name.
        (port("/dev/ttyACM1", location="1-1:1.0"), port("/dev/ttyACM0", location="1-1:1.2")),
        # macOS: same location for both, the number ends the name.
        (port("/dev/cu.usbmodemHLC11", location="2-1"), port("/dev/cu.usbmodemHLC13", location="2-1")),
    ],
)
def test_the_two_ports_are_told_apart_by_interface(usb, pair):
    usb(*reversed(pair))
    assert ports.find_link_port() == pair[0].device
    assert ports.find_smp_port() == pair[1].device


def test_no_module(usb):
    usb(port("/dev/cu.usbmodem1", vid=0x1209, pid=0xFF91))
    for find in (ports.find_link_port, ports.find_smp_port):
        with pytest.raises(ComputeError, match="own USB cable") as e:
            find()
        assert e.value.code == 3


def test_one_port_is_enough_for_the_link_but_not_for_smp(usb):
    usb(port("/dev/ttyACM0"))
    assert ports.find_link_port() == "/dev/ttyACM0"
    with pytest.raises(ComputeError, match="only one port"):
        ports.find_smp_port()


def test_more_than_one_module_is_ambiguous(usb):
    usb(*(port(f"/dev/ttyACM{i}") for i in range(4)))
    for find in (ports.find_link_port, ports.find_smp_port):
        with pytest.raises(ComputeError, match="ambiguous"):
            find()


def test_the_link_refuses_an_explicit_healthypi_port(usb):
    usb(port("/dev/cu.usbmodem11", vid=0x1209, pid=0xFF91), port("/dev/cu.other", vid=1, pid=1))
    for name in ("/dev/cu.usbmodem11", "/dev/tty.usbmodem11"):
        with pytest.raises(ComputeError, match="is a HealthyPi 6"):
            ports.find_link_port(name)
    assert ports.find_link_port("/dev/cu.other") == "/dev/cu.other"


# --- test set ----------------------------------------------------------------


def write_testset(tmp_path, records, flags=3):
    blob = struct.pack("<4sHHIIIIII", b"HLTS", 1, 32, len(records), 8, 3, 12, flags, 0)
    blob += b"".join(i + r + bytes([lab]) for i, r, lab in records)
    path = tmp_path / "set.bin"
    path.write_bytes(blob)
    return path


GOOD = (bytes([9, 1, 1]) + bytes(5), bytes([5, 0, 0]), 0)
NEGATIVE = (bytes([0xFF, 0xF0, 0x80]) + bytes(5), bytes([0xFE, 0x80, 0x80]), 0xFF)


def test_a_test_set_passes_on_full_agreement(connect, tmp_path):
    ts = bench.read_testset(write_testset(tmp_path, [GOOD, NEGATIVE]))
    rep = bench.run_testset(connect(), ts)
    assert rep.ok
    assert (rep.runs, rep.ref_agree, rep.labelled, rep.label_match) == (2, 2, 1, 1)
    assert rep.as_dict()["device_us"]["p50"] == 250


def test_one_disagreement_fails(connect, tmp_path):
    wrong = (GOOD[0], bytes([0, 5, 0]), 0)
    ts = bench.read_testset(write_testset(tmp_path, [GOOD, wrong]))
    assert not bench.run_testset(connect(), ts).ok
    assert bench.run_testset(connect(), ts, limit=1).ok


def test_nothing_run_is_not_a_pass(connect, tmp_path):
    ts = bench.read_testset(write_testset(tmp_path, []))
    assert not bench.run_testset(connect(), ts).ok


def test_a_test_set_for_another_model_is_refused(connect, tmp_path):
    ts = bench.read_testset(write_testset(tmp_path, [GOOD]))
    ts.records[0] = (b"\0" * 4, b"", 0)
    with pytest.raises(ComputeError, match="another model"):
        bench.run_testset(connect(), ts)


def test_no_active_model(connect, tmp_path):
    ts = bench.read_testset(write_testset(tmp_path, [GOOD]))
    with pytest.raises(ComputeError, match="no model is active"):
        bench.run_testset(connect(FakeModule(active="")), ts)


def test_a_bad_test_set_file(tmp_path):
    path = write_testset(tmp_path, [GOOD])
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(ComputeError, match="truncated"):
        bench.read_testset(path)
    path.write_bytes(b"nope" * 20)
    with pytest.raises(ComputeError, match="not a test set"):
        bench.read_testset(path)


# --- stream ------------------------------------------------------------------


@pytest.fixture
def clock(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(bench, "time", SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s)))
    return now


def test_stream_paces_marks_beats_and_collects(connect, clock):
    pytest.importorskip("numpy")
    module = FakeModule()
    sig, peaks = bench.synthetic_ecg(4.0)
    rep = bench.stream(connect(module), sig, peaks)
    assert rep.samples == module.pushed == 2000
    assert rep.beats_sent == len(peaks) == len(rep.results) > 2
    assert [r.t_ms for r, _ in rep.results] == [p * 2 for p in peaks]
    assert all(0 <= lag <= bench.CHUNK_MS for _, lag in rep.results)
    assert rep.window_tail_ms == (187 - 94) * 1000 / 125
    assert 4.0 <= rep.seconds < 6.5
    assert rep.as_dict()["classes"] == {"V": len(peaks)}


def test_the_detector_finds_the_synthetic_beats():
    pytest.importorskip("numpy")
    sig, peaks = bench.synthetic_ecg(20.0)
    found = bench.detect_r_peaks(sig)
    assert len(found) == len(peaks)
    assert max(abs(a - b) for a, b in zip(found, peaks)) <= 5


def test_ecg_comes_from_a_recording_or_a_raw_capture(tmp_path):
    pytest.importorskip("numpy")
    from healthypi import hp6

    ecg = [hp6.EcgSample(0, 0, i - 20, 0, 0, 0) for i in range(48)]
    rec, raw = tmp_path / "a.HP6", tmp_path / "raw.bin"
    with hp6.FileWriter(rec, hp6.new_header(session_name="t", firmware_version="1", timestamp_start=1)) as w:
        for b in range(3):
            w.add(hp6.Channel.ECG, b, b * 32, ecg[b * 16 : b * 16 + 16])
    blocks = [hp6.encode_block(hp6.Channel.ECG, b, b * 32, ecg[b * 16 : b * 16 + 16]) for b in range(3)]
    raw.write_bytes(blocks[0][50:] + blocks[1] + blocks[2])  # starts mid-frame
    want = [i - 20 for i in range(48)]
    assert list(bench.read_hp6_ecg(rec)) == want
    assert list(bench.read_hp6_ecg(raw)) == want[16:]
    raw.write_bytes(b"\0" * 100)
    with pytest.raises(ComputeError, match="no ECG"):
        bench.read_hp6_ecg(raw)
