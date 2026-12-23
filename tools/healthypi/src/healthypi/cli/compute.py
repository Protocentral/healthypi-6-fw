# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""``healthypi compute`` -- a HealthyLink Compute module on its own USB cable.

Thin, like :mod:`healthypi.cli.main`: the work is in :mod:`healthypi.compute`.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from ..compute.errors import ComputeError
from .main import _add_device_opts, _emit, _fail

_NEED = (
    "this command needs packages that are not installed ({}).\n"
    "  Run: pip install 'protocentral-healthypi[compute]'"
)

_CABLE = (
    "These commands use the module's OWN USB cable, not the HealthyPi 6's. To see or "
    "power a module through a HealthyPi 6, use `healthypi module` and `healthypi hl`."
)


def _say(args):
    """Progress lines: on stderr with --json, so that stdout stays one document."""
    stream = sys.stderr if args.json else sys.stdout
    return lambda msg: print(msg, file=stream, flush=True)


def _progress(args):
    """A percentage on one line, only for a person watching a terminal."""
    if args.json or not sys.stdout.isatty():
        return None
    last = [-1]

    def report(done: int, total: int) -> None:
        pct = 100 * done // total if total else 100
        if pct != last[0]:
            last[0] = pct
            end = "\n" if done >= total else ""
            print(f"\r  upload {done:,} / {total:,} bytes ({pct}%)", end=end, flush=True)

    return report


# ----------------------------------------------------------- SMP port ----


def _smp(args, coro_factory, *, identify: bool = True) -> int:
    """Run ``coro_factory(connect, device)`` and turn its errors into exit codes.

    With ``identify`` it is called as ``coro_factory(conn, device)`` instead, on a
    connection already known to be a Compute module.
    """
    try:
        from smpclient.exceptions import SMPClientException
        from smpclient.transport import SMPTransportDisconnected

        from ..compute import device, ports
        from ..transport import serial_smp
    except ImportError as exc:
        return _fail(_NEED.format(exc.name or exc), 4)

    def connect():
        # Resolved on every call: the port can be renamed when the module restarts.
        return serial_smp.session(
            ports.find_smp_port(args.port),
            baud=args.baud,
            frame_size=args.frame_size,
            timeout_s=5.0,
        )

    async def run() -> int:
        if not identify:
            return await coro_factory(connect, device)
        async with connect() as conn:
            await device.require_module(conn)
            return await coro_factory(conn, device)

    try:
        return asyncio.run(run())
    except ComputeError as exc:
        return _fail(str(exc), exc.code)
    except serial_smp.UnparseableReplyError as exc:
        return _fail(str(exc), 2)
    except (TimeoutError, asyncio.TimeoutError):
        return _fail(
            f"no response from {args.port or 'the module'}. The module has two ports, and "
            "only the second answers this command.",
            3,
        )
    except (OSError, SMPTransportDisconnected) as exc:
        return _fail(f"lost or could not open {args.port or 'the port'}: {exc}", 3)
    except SMPClientException as exc:
        return _fail(str(exc) or type(exc).__name__, 2)
    except KeyboardInterrupt:
        return 130


def _dump(resp) -> dict:
    return resp.model_dump(
        exclude={"header", "version", "sequence", "smp_data"}, exclude_none=True, by_alias=True
    )


def cmd_model_list(args) -> int:
    async def run(conn, device) -> int:
        resp = await device.list_models(conn)
        d = _dump(resp)
        lines = [
            f"{'*' if m['active'] else ' '} {m['name']:<28} {m['version']:<10} {m['size']:>10,} bytes"
            for m in d["models"]
        ]
        _emit(args, d, "\n".join(lines) + "\n* = active" if lines else "no models installed")
        return 0

    return _smp(args, run)


def cmd_model_info(args) -> int:
    async def run(conn, device) -> int:
        d = _dump(await device.model_info(conn, args.name))
        lines = [f"{d['name']} {d['version']}", f"  runtime   {d['rt_ver']}"]
        for what in ("inputs", "outputs"):
            for i, t in enumerate(d[what]):
                shape = "x".join(str(x) for x in t["shape"])
                lines.append(f"  {what[:-1]:<7}{i}  {t['dtype']} [{shape}]  "
                             f"scale {t['scale']:g}  zero point {t['zp']}")
        if d["labels"]:
            lines.append(f"  labels    {', '.join(d['labels'])}")
        if not d["inputs"]:
            lines.append("  Not active: the module knows its tensors only once it is.")
        _emit(args, d, "\n".join(lines))
        return 0

    return _smp(args, run)


def cmd_model_push(args) -> int:
    path = Path(args.package)
    try:
        blob = path.read_bytes()
    except OSError as exc:
        return _fail(f"cannot read {path}: {exc.strerror}")
    try:
        from ..compute import hlm

        hlm.parse(blob)  # before a port is opened
    except ComputeError as exc:
        return _fail(f"{path}: {exc}", exc.code)

    async def run(conn, device) -> int:
        done = await device.push_model(
            conn, blob, args.name or path.stem,
            activate_it=args.activate, log=_say(args), progress=_progress(args),
        )
        if args.json:
            _emit(args, vars(done))
        elif not done.activated:
            print(f"to use it: healthypi compute model activate {done.model_name}")
        return 0

    return _smp(args, run)


def _named(verb: str, past: str):
    def handler(args) -> int:
        async def run(conn, device) -> int:
            await getattr(device, verb)(conn, args.name)
            _emit(args, {past: args.name}, f"{past} {args.name}")
            return 0

        return _smp(args, run)

    return handler


def cmd_model_deactivate(args) -> int:
    async def run(conn, device) -> int:
        await device.deactivate(conn)
        _emit(args, {"active": ""}, "no model is active now")
        return 0

    return _smp(args, run)


def cmd_stats(args) -> int:
    async def run(conn, device) -> int:
        d = _dump(await device.stats(conn))
        k = d["link"]
        latency = (f"min {d['us_min']}  avg {d['us_avg']}  max {d['us_max']} us, by the module's clock"
                   if d["runs"] else "nothing has run yet")
        _emit(args, d, f"runs      {d['runs']}\nlatency   {latency}\n"
                       f"link      rx {k['rx']}, tx {k['tx']}, CRC errors {k['crc_err']}, "
                       f"refused {k['dispatch_err']}")
        return 0

    return _smp(args, run)


def cmd_boot(args) -> int:
    async def run(conn, device) -> int:
        resp = await device.boot_state(conn)
        real = resp.bootinfo is None
        text = (f"firmware   {resp.fw}\n"
                f"slot       {resp.slot}{'' if real else '  (not known: a development build)'}\n"
                f"confirmed  {'yes' if resp.confirmed else 'no'}\n"
                f"promoted   {'yes' if resp.promoted else 'no'}")
        if resp.promote_rc:
            text += (f"\nlast promotion failed: {device.rc_text(resp.promote_rc)}"
                     "\n  Retry with: healthypi compute fw promote")
        _emit(args, _dump(resp), text)
        return 0

    return _smp(args, run)


def cmd_ping(args) -> int:
    async def run(conn, device) -> int:
        ms = await device.ping(conn)
        _emit(args, {"port": conn.port, "ms": round(ms, 1)},
              f"HealthyLink Compute module on {conn.port}, {ms:.1f} ms")
        return 0

    return _smp(args, run)


def cmd_fw_update(args) -> int:
    path = Path(args.image)
    try:
        blob = path.read_bytes()
    except OSError as exc:
        return _fail(f"cannot read {path}: {exc.strerror}")
    try:
        from ..compute import mcuboot

        mcuboot.parse_image(blob)
    except ComputeError as exc:
        return _fail(f"{path}: {exc}", exc.code)

    async def run(connect, device) -> int:
        done = await device.update_firmware(
            connect, blob, reset=not args.no_reset, wait_s=args.wait,
            promote_wait_s=args.promote_wait, log=_say(args), progress=_progress(args),
        )
        _emit(args, vars(done),
              f"updated: {done.version} is running, confirmed and promoted"
              if done.installed
              else f"{done.version} is staged. Reset the module to try it, then check "
                   "`healthypi compute boot`")
        return 0

    return _smp(args, run, identify=False)


def cmd_fw_promote(args) -> int:
    async def run(conn, device) -> int:
        boot = await device.promote(conn)
        _emit(args, _dump(boot), f"promoted: slot 0 holds {boot.fw}")
        return 0

    return _smp(args, run)


# --------------------------------------------------------- HLink port ----


def _link(args, fn) -> int:
    """Open the module's HLink port and run ``fn(link)``."""
    try:
        from ..compute import link as hl
        from ..compute import ports

        trace = (lambda m: print(f"  {m}", file=sys.stderr)) if args.verbose else None
        with hl.HlinkHost(ports.find_link_port(args.port), args.timeout, trace) as link:
            return fn(link)
    except hl.HlinkTimeout as exc:
        return _fail(
            f"the module did not answer ({exc}). The link is on the module's FIRST port; "
            "the second is for the other `healthypi compute` commands.",
            exc.code,
        )
    except ComputeError as exc:
        return _fail(str(exc), exc.code)
    except OSError as exc:
        return _fail(f"lost or could not open {args.port or 'the port'}: {exc}", 3)
    except KeyboardInterrupt:
        return 130


def cmd_link_ping(args) -> int:
    def run(link) -> int:
        import time

        from ..compute.bench import summarise

        times = []
        for _ in range(args.count):
            t0 = time.monotonic()
            if link.ping(b"healthypi") != b"healthypi":
                return _fail("the echo came back changed", 2)
            times.append((time.monotonic() - t0) * 1000.0)
        s = summarise(times)
        _emit(args, {"port": link.port, "count": args.count, "ms": s,
                     "link_crc_errors": link.crc_errors},
              f"{args.count} pings on {link.port}, ms: {_stats(s, 1)}")
        return 0

    return _link(args, run)


def cmd_link_info(args) -> int:
    def run(link) -> int:
        i = link.info()
        _emit(args, {
            "port": link.port,
            "protocol": f"{i.proto_major}.{i.proto_minor}",
            "module_id": f"0x{i.module_id:04x}",
            "firmware": "%d.%d.%d" % i.fw,
            "frame_size": i.frame_size,
            "capabilities": i.cap_names() if args.json else ", ".join(i.cap_names()) or "none",
        })
        return 0

    return _link(args, run)


def cmd_link_status(args) -> int:
    def run(link) -> int:
        s = link.status()
        d = vars(s) | {"engine_state": s.ENGINE.get(s.engine_state, s.engine_state),
                       "flags": s.flag_names()}
        _emit(args, d, "\n".join((
            f"engine      {d['engine_state']}",
            f"models      {s.n_models} installed, active: {s.active_name or 'none'}",
            f"flags       {', '.join(s.flag_names()) or 'none'}",
            f"results     {s.pending_results} pending of {s.result_q_depth}",
            f"runs        {s.runs_ok} ok, {s.runs_failed} failed",
            f"errors      CRC {s.err_crc}, refused {s.err_dispatch}, overrun {s.err_overrun}",
            f"model RAM   {s.model_ram_used:,} of {s.model_ram_total:,} bytes",
            f"uptime      {s.uptime_ms / 1000.0:.1f} s",
        )))
        return 0

    return _link(args, run)


def cmd_link_models(args) -> int:
    def run(link) -> int:
        from dataclasses import asdict

        rows, lines = [], []
        for m in link.models():
            row = asdict(m)
            state = f"cannot be installed (errno {m.ok})" if m.ok else "active" if m.active else "ok"
            lines.append(f"{m.name:<24} {m.version:<10} {m.size:>10,} bytes  {state}")
            if args.long and not m.ok:
                mi = link.model_info(m.name)
                row["info"] = asdict(mi)
                lines += [
                    f"    input    {mi.inp}",
                    f"    output   {mi.out}",
                    f"    window   {mi.window} samples at {mi.rate_hz} Hz of {mi.channel or '?'}, "
                    + (f"{mi.pre_trigger} before each beat" if mi.window_mode == 1 else f"every {mi.hop}"),
                    f"    labels   {', '.join(mi.labels) or '(none)'}, threshold {mi.threshold:g}",
                ]
                if not mi.active:
                    lines.append("    (not active: these come from its manifest, read at activation)")
            rows.append(row)
        _emit(args, {"models": rows}, "\n".join(lines) or "no models installed")
        return 0

    return _link(args, run)


def cmd_link_activate(args) -> int:
    def run(link) -> int:
        link.activate(args.name, wait=args.wait)
        _emit(args, {"activated": args.name}, f"activated {args.name}")
        return 0

    return _link(args, run)


def cmd_link_deactivate(args) -> int:
    def run(link) -> int:
        link.deactivate()
        _emit(args, {"active": ""}, "deactivation queued")
        return 0

    return _link(args, run)


def _stats(s: dict | None, digits: int = 0) -> str:
    return "  ".join(f"{k} {v:.{digits}f}" for k, v in s.items()) if s else "n/a"


def cmd_link_run(args) -> int:
    from ..compute import bench

    try:
        ts = bench.read_testset(Path(args.testset))
    except ComputeError as exc:
        return _fail(str(exc), exc.code)

    def run(link) -> int:
        rep = bench.run_testset(link, ts, limit=args.count, print_every=args.print_every,
                                log=_say(args))
        d = rep.as_dict()
        lines = [f"model       {rep.model}", f"runs        {rep.runs}, {rep.failures} failed"]
        if ts.have_ref:
            lines.append(f"reference   {rep.ref_agree} of {rep.runs} agree")
        if rep.labelled:
            lines.append(f"labels      {rep.label_match} of {rep.labelled} match (the model's accuracy)")
        if ts.synthetic:
            lines.append("            synthetic inputs: no clinical meaning")
        lines += [f"module us   {_stats(d['device_us'])}   inference alone",
                  f"USB ms      {_stats(d['round_trip_ms'], 1)}   load, run and read, over USB",
                  "PASS" if rep.ok else "FAIL"]
        _emit(args, d, "\n".join(lines))
        return 0 if rep.ok else 2

    return _link(args, run)


def cmd_link_stream(args) -> int:
    from ..compute import bench

    try:
        if args.hp6:
            sig = bench.read_hp6_ecg(Path(args.hp6))
            peaks = bench.read_beats(Path(args.beats)) if args.beats else bench.detect_r_peaks(sig)
        elif args.beats:
            return _fail("--beats goes with --hp6; a synthetic signal has known beats")
        else:
            sig, peaks = bench.synthetic_ecg(args.synthetic)
    except ComputeError as exc:
        return _fail(str(exc), exc.code)

    def run(link) -> int:
        log = _say(args)
        log(f"streaming  {len(sig) / bench.ECG_RATE:.1f} s of lead II with {len(peaks)} beats")
        rep = bench.stream(link, sig, peaks, log=log)
        d = rep.as_dict()
        e = rep.device_errors
        lines = [
            f"sent       {rep.samples} samples and {rep.beats_sent} beats in {rep.seconds:.1f} s",
            f"results    {d['results']}  " + ", ".join(f"{k}={v}" for k, v in d["classes"].items()),
            f"module us  {_stats(d['device_us'])}",
            f"lag ms     {_stats(d['lag_ms'])}",
        ]
        if rep.window_tail_ms:
            lines.append(f"           of which {rep.window_tail_ms:.0f} is the model's window; "
                         f"the rest: {_stats(d['lag_beyond_window_ms'])}")
        lines.append(f"errors     CRC {e['crc']}, refused {e['dispatch']}, overrun {e['overrun']}")
        _emit(args, d, "\n".join(lines))
        if rep.beats_sent and not rep.results:
            return _fail("the module returned no result for any beat. Is the model one that "
                         "runs on beats? See: healthypi compute link models --long", 2)
        return 0

    return _link(args, run)


# ----------------------------------------------------------- packages ----


def _offline(fn):
    def handler(args) -> int:
        try:
            return fn(args)
        except ComputeError as exc:
            return _fail(str(exc), exc.code)
        except KeyboardInterrupt:
            return 130

    return handler


def _header_json(h) -> dict:
    return vars(h) | {"rt_ver": h.rt_ver_str}


def _packed(args, done) -> int:
    for w in done.warnings:
        print(f"warning: {w}", file=sys.stderr)
    d = {"path": str(done.path), "size": done.size, "warnings": done.warnings,
         "header": _header_json(done.header)}
    text = f"wrote {done.path} ({done.size:,} bytes): {done.header.model_name} {done.header.model_ver}"
    if done.workspace is not None:
        d["workspace"] = str(done.workspace)
        text += f"\nbuild files kept in {done.workspace}"
    _emit(args, d, text)
    return 0


@_offline
def cmd_package_inspect(args) -> int:
    from ..compute import hlm, package

    header, doc, problem = package.inspect(Path(args.package))
    if args.json:
        _emit(args, {"header": _header_json(header), "manifest": doc, "manifest_error": problem})
        return 0
    lines = [hlm.inspect(args.package)]
    if problem:
        lines.append(f"  manifest     unreadable: {problem}")
    for what in ("inputs", "outputs"):
        for i, t in enumerate((doc or {}).get(what, [])):
            shape = "x".join(str(d) for d in t.get("shape", []))
            lines.append(f"  {what[:-1]:<7}{i}     {t.get('name', '')}  {t.get('dtype', '')} [{shape}]  "
                         f"scale {t.get('scale')}  zero point {t.get('zero_point')}")
            for key in ("source", "post"):
                if t.get(key):
                    lines.append(f"               {key}: "
                                 + ", ".join(f"{k}={v}" for k, v in t[key].items()))
    if (doc or {}).get("requirements"):
        lines.append("  needs        " + ", ".join(f"{k}={v}" for k, v in doc["requirements"].items()))
    print("\n".join(lines))
    return 0


@_offline
def cmd_package_pack(args) -> int:
    from ..compute import package, stedgeai

    if args.rt_version:
        rt = package.parse_rt_version(args.rt_version)
    elif args.sdk:
        rt = stedgeai.firmware_rt_version(Path(args.sdk).expanduser())
    else:
        return _fail("say which NPU runtime the binary was generated for: --rt-version "
                     "major.minor.micro-dev, or --sdk with a module firmware checkout")
    return _packed(args, package.pack(
        Path(args.binary),
        rt_ver=rt,
        manifest_file=Path(args.manifest) if args.manifest else None,
        params=Path(args.params) if args.params else None,
        name=args.name,
        version=args.model_version,
        out=Path(args.output) if args.output else None,
    ))


@_offline
def cmd_package_build(args) -> int:
    from ..compute import package, stedgeai

    return _packed(args, package.build_model(
        Path(args.model),
        sdk=stedgeai.find_sdk(args.sdk),
        name=args.name,
        version=args.model_version,
        manifest_file=Path(args.manifest) if args.manifest else None,
        out=Path(args.output) if args.output else None,
        profile=args.profile,
        reloc_options=args.reloc_options,
        workspace=Path(args.workspace) if args.workspace else None,
        keep_workspace=args.keep_workspace,
        keep_report=args.keep_report,
        force=args.force,
        log=_say(args),
        trace=(lambda m: print(m, file=sys.stderr)) if args.verbose else None,
    ))


@_offline
def cmd_package_doctor(args) -> int:
    from ..compute import package

    checks = package.doctor(Path(args.sdk) if args.sdk else None)
    ok = all(c.ok for c in checks)
    lines = [f"[{'ok' if c.ok else '--'}] {c.label:<18} {c.detail}" for c in checks]
    lines.append("ready to build models" if ok else "not ready: see the lines marked --")
    _emit(args, {"ok": ok, "checks": [vars(c) for c in checks]}, "\n".join(lines))
    return 0 if ok else 1


# ------------------------------------------------------------- parser ----


def _group(sub, name: str, help_text: str, **kw):
    """A verb that only has verbs of its own: alone, it prints its help."""
    p = sub.add_parser(name, help=help_text, description=help_text, **kw)

    def show(_args) -> int:
        p.print_help()
        return 1

    p.set_defaults(func=show)
    return p.add_subparsers(dest=f"{name}_verb", metavar="<verb>")


def _positive(kind):
    def parse(text: str):
        value = kind(text)
        if not 0 < value < float("inf"):
            raise argparse.ArgumentTypeError(f"{text}: must be more than 0")
        return value

    return parse


def register(sub) -> None:
    """Add ``compute`` to the top-level parser."""
    c = sub.add_parser(
        "compute",
        help="a HealthyLink Compute module, on its OWN USB cable",
        description="Manage a HealthyLink Compute (NPU) module. " + _CABLE,
    )
    cs = c.add_subparsers(dest="verb", metavar="<verb>")

    def smp(where, name, help_text, func, **kw):
        p = where.add_parser(name, help=help_text, **kw)
        _add_device_opts(p)
        for a in p._actions:
            if a.dest == "port":
                a.help = "the module's second serial port (found by USB id if omitted)"
        p.set_defaults(func=func)
        return p

    smp(cs, "ping", "is a module there, and does it answer", cmd_ping)
    smp(cs, "stats", "inference count, latency and link counters", cmd_stats)
    smp(cs, "boot", "firmware version, slot, and whether an update finished", cmd_boot)

    ms = _group(cs, "model", "models installed on the module")
    smp(ms, "list", "installed models", cmd_model_list)
    smp(ms, "info", "one model", cmd_model_info).add_argument("name")
    p = smp(ms, "push", "install a .hlm package", cmd_model_push)
    p.add_argument("package", help="a .hlm file")
    p.add_argument("--name", help="file name on the module (default: this file's). The model "
                                  "keeps the name in its package")
    p.add_argument("--activate", action="store_true", help="also make it the active model")
    smp(ms, "activate", "load a model on the NPU; it stays active after a restart",
        _named("activate", "activated")).add_argument("name")
    smp(ms, "deactivate", "unload the active model", cmd_model_deactivate)
    smp(ms, "rm", "delete a model", _named("remove_model", "removed")).add_argument("name")

    fs = _group(cs, "fw", "the module's firmware")
    p = smp(fs, "update", "install signed firmware and check that it stays", cmd_fw_update,
            description="Sends the image, restarts the module, and reports success only when "
                        "the new version runs, is confirmed and has been copied to slot 0. "
                        "This is the module's firmware; `healthypi fw update` is the "
                        "HealthyPi 6's.")
    p.add_argument("--image", required=True, help="signed image, zephyr.signed.bin")
    p.add_argument("--wait", type=_positive(float), default=90.0, metavar="S",
                   help="seconds to wait for the restart (default 90)")
    p.add_argument("--promote-wait", type=_positive(float), default=60.0, metavar="S",
                   help="seconds to wait for the copy to slot 0 (default 60)")
    p.add_argument("--no-reset", action="store_true", help="stage it, but do not restart")
    smp(fs, "promote", "retry the copy to slot 0 after an update", cmd_fw_promote)

    ls = _group(cs, "link", "the HLink data link, for bench tests")

    def hlink(name, help_text, func, **kw):
        p = ls.add_parser(name, help=help_text, **kw)
        p.add_argument("--port", help="the module's first serial port (found by USB id if omitted)")
        p.add_argument("--timeout", type=_positive(float), default=2.0, metavar="S",
                       help="reply timeout, seconds (default 2)")
        p.add_argument("--json", action="store_true", help="machine-readable output")
        p.add_argument("-v", "--verbose", action="store_true", help="log every frame to stderr")
        p.set_defaults(func=func)
        return p

    hlink("ping", "echo, with round-trip times", cmd_link_ping).add_argument(
        "-n", "--count", type=_positive(int), default=5)
    hlink("info", "protocol and firmware version, capabilities", cmd_link_info)
    hlink("status", "engine, active model, counters", cmd_link_status)
    hlink("models", "installed models", cmd_link_models).add_argument(
        "-l", "--long", action="store_true", help="also each model's tensors and window")
    p = hlink("activate", "load a model and wait until it is active", cmd_link_activate)
    p.add_argument("name")
    p.add_argument("--wait", type=_positive(float), default=20.0, metavar="S")
    hlink("deactivate", "unload the active model", cmd_link_deactivate)
    p = hlink("run", "run a test set on the active model and compare", cmd_link_run,
              description="Passes only if every answer matches the test set's reference. It "
                          "tests the module, not how accurate the model is.")
    p.add_argument("--testset", required=True, help="a test set file (magic HLTS)")
    p.add_argument("-n", "--count", type=int, default=100, help="records to run, 0 = all (default 100)")
    p.add_argument("--print-every", type=int, default=0, metavar="N",
                   help="also print every Nth run; the first five and any mismatch always are")
    p = hlink("stream", "push ECG in real time and collect results", cmd_link_stream,
              description="Beats in a recording come from --beats, or else from a simple "
                          "detector in this tool. That detector is not the HealthyPi 6's and "
                          "is not validated: draw no conclusion about beats from it.")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--synthetic", type=_positive(float), metavar="SECONDS",
                     help="a made-up ECG with known beats")
    src.add_argument("--hp6", metavar="FILE", help="a .HP6 recording or stream capture")
    p.add_argument("--beats", metavar="FILE", help="R-peak sample indices for --hp6")

    ps = _group(cs, "package", ".hlm model packages (no module needed)")

    def offline(name, help_text, func, **kw):
        p = ps.add_parser(name, help=help_text, **kw)
        p.add_argument("--json", action="store_true", help="machine-readable output")
        p.set_defaults(func=func)
        return p

    offline("inspect", "show a package", cmd_package_inspect).add_argument("package")

    def naming(p):
        p.add_argument("--name", help="model name")
        p.add_argument("--model-version", help="model version (default: the manifest's, or 1.0.0)")
        p.add_argument("--manifest", help="YAML file: inputs, outputs, labels")
        p.add_argument("-o", "--output", help="the .hlm to write")

    p = offline("pack", "wrap an already generated relocatable binary", cmd_package_pack)
    p.add_argument("binary", help="<name>_rel.bin from ST Edge AI Core")
    p.add_argument("--params", help="<name>_rel_params.bin, if the weights were split off")
    p.add_argument("--rt-version", help="NPU runtime it was generated for, e.g. 1.1.3-275")
    p.add_argument("--sdk", help="or: the module firmware checkout it is for")
    naming(p)

    needs = ("Needs ST Edge AI Core 4.0 (STEDGEAI_CORE_DIR), arm-none-eabi-gcc and make, and a "
             "checkout of the module's firmware. None of them come with this tool.")
    p = offline("build", "a quantized .tflite or .onnx into a package", cmd_package_build,
                description=needs)
    p.add_argument("model", help="quantized .tflite or .onnx")
    p.add_argument("--sdk", required=True, help="module firmware checkout")
    naming(p)
    p.add_argument("--profile", default="hlc", help="compiler profile in the checkout (default hlc)")
    p.add_argument("--reloc-options", default="", help="passed to --reloc, e.g. split")
    p.add_argument("--workspace", help="build folder (default: one that is deleted afterwards)")
    p.add_argument("--keep-workspace", action="store_true", help="do not delete it")
    p.add_argument("--keep-report", action="store_true", help="keep ST's reports beside the package")
    p.add_argument("--force", action="store_true", help="build even for another runtime version")
    p.add_argument("-v", "--verbose", action="store_true", help="show the command that is run")
    p = offline("doctor", "can this machine build packages", cmd_package_doctor, description=needs)
    p.add_argument("--sdk", help="module firmware checkout")
