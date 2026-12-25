"""Command line: python3 -m opentrace [--sim SOURCE | --device] COMMAND [options]

All commands print human readable text, or JSON with --json (machine use).  Exit codes: 0 ok, 2 usage,
3 no record (timeout), 4 tools/analysis missing, 5 device/transport error, 6 a vertical change was refused (gate closed, relay limit, ...),
7 the hardware cannot do the requested trigger setting (source, coupling, noise rejection ...), 1 find-event: no event within the budget,
8 pairing: the scope did not pair this PC (refused at the scope, timed out, locked out, list full, ...).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

from . import _tb
from ._json import dumps, to_jsonable
from .scope import AcquisitionTimeout, AnalysisMissing, Scope
from .sources import SOURCES, parse_opts, parse_value
from .transport import TransportError
from .pairing import PairingError
from .sysdump import DumpStopped
from .trigger import TriggerError, TriggerUnsupported
from .events import EventParamError
from .vertical import VerticalError, VerticalValueError
from .horizontal import HorizontalError, HorizontalUnsupported

DEFAULTS = {"sim": None, "device": False, "sim_opt": [], "sim2": None, "seed": 1, "timebase": None, "slope": None,
            "mode": None, "level": None, "level_v": None, "vdiv": None, "json": False, "raw": False}


class NoEvent(Exception):
    """find-event: the text / JSON result is printed, the exit code is 1"""


def _common():
    c = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    g = c.add_argument_group("source")
    g.add_argument("--sim", metavar="SOURCE", help="simulator: " + ", ".join(sorted(SOURCES)))
    g.add_argument("--sim-opt", action="append", metavar="K=V", help="source option, repeatable (e.g. freq=2e3)")
    g.add_argument("--sim2", metavar="SOURCE", help="simulator source for CH2 (single-ended sources)")
    g.add_argument("--seed", type=int, help="simulator random seed (default 1)")
    g.add_argument("--device", action="store_true", help="use the real scope (ownd + pyusb)")
    t = c.add_argument_group("setup")
    t.add_argument("--timebase", metavar="IDX|auto", help="timebase index 9..31 (9..22 verified) or auto")
    t.add_argument("--slope", choices=["rise", "fall"], help="trigger slope")
    t.add_argument("--mode", choices=["auto", "normal"], help="trigger mode")
    t.add_argument("--level", metavar="COUNTS|auto", help="trigger level in ADC counts (25 per division) or auto")
    t.add_argument("--level-v", type=float, help="trigger level in volts (uses --vdiv)")
    t.add_argument("--vdiv", type=float, help="fallback volts per division of CH1/CH2 for the volt conversion, used only while the range of the scope cannot be read (default 1)")
    c.add_argument("--json", action="store_true", help="JSON output")
    c.add_argument("--raw", action="store_true", help="keep front-end single-sample spikes")
    return c


def build_parser():
    common = _common()
    p = argparse.ArgumentParser(prog="opentrace", description=__doc__, parents=[common],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(name, help_, fn):
        sp = sub.add_parser(name, help=help_, parents=[common])
        sp.set_defaults(func=fn)
        return sp
    add("info", "scope / transport state and limits", cmd_info)
    add("sources", "list simulator sources and their options", cmd_sources)
    sp = add("capture", "acquire records", cmd_capture)
    sp.add_argument("-n", type=int, default=1)
    sp.add_argument("--samples", default="full", help="full | none | minmax:K | edges | lossless (JSON only, default full)")
    sp.add_argument("--measure", action="store_true", help="add measurements per channel")
    sp.add_argument("--plot", action="store_true", help="ASCII plot of CH1 (text mode)")
    sp = add("measure", "frequency, Vpp, RMS, duty, edge times", cmd_measure)
    sp.add_argument("-n", type=int, default=1)
    sp.add_argument("--channel", default="both", choices=["1", "2", "both"])
    add("insights", "analysis cards (needs tools/analysis)", cmd_insights)
    sp = add("decode", "decode buses (needs tools/analysis)", cmd_decode)
    sp.add_argument("--protocol", default="auto")
    sp.add_argument("--channel", type=int, default=1)
    sp.add_argument("--opt", action="append", default=[], metavar="K=V", help="decoder option, e.g. baud=115200")
    sp.add_argument("--min-confidence", type=float, default=0.3)
    sp = add("decode-long", "decode many records and stitch them at idle states (needs tools/analysis)", cmd_decode_long)
    sp.add_argument("--records", type=int, default=20, help="records to capture, or with --history the newest N history records")
    sp.add_argument("--history", action="store_true", help="fetch the records from the device history (--device) instead of capturing")
    sp.add_argument("--protocol", default="auto", help="auto | uart | can | dmx | ws2812 | i2c | spi")
    sp.add_argument("--channel", default=None, help="1 | 2 | pair (default: detect)")
    sp.add_argument("--can-db", metavar="FILE", help="JSON list of CAN message / signal names")
    sp.add_argument("--uart-mode", default="auto", choices=["auto", "lines", "frames"])
    sp.add_argument("--idle-chars", type=float, default=3.5, help="idle gap (character times) that ends a UART message")
    sp.add_argument("--dmx-slots", type=int, help="DMX frame length when no complete frame is in one record (e.g. 512)")
    sp.add_argument("--leds", type=int, help="LED strip length when no complete frame is in one record")
    sp.add_argument("--limit", type=int, default=60, help="telegram rows in text mode")
    sp = add("sweep", "walk a parameter through values and tabulate measurements", cmd_sweep)
    sp.add_argument("--param", required=True, help="timebase | level | level_v | slope | mode | sim.<option>")
    sp.add_argument("--values", required=True, help="a,b,c or first:last[:step] (inclusive)")
    sp.add_argument("--metrics", default="freq_hz,vpp,duty")
    sp.add_argument("--channel", type=int, default=1)
    sp.add_argument("--records", type=int, default=1)
    sp = add("watch", "fetch records continuously, report changes and anomalies", cmd_watch)
    sp.add_argument("--records", type=int)
    sp.add_argument("--duration", type=float, help="seconds of scope time")
    sp.add_argument("--tol", type=float, default=0.05)
    sp.add_argument("--baseline", type=int, default=5)
    sp.add_argument("--metrics", default="freq_hz,vpp,duty,vmean")
    sp.add_argument("--channel", type=int, default=1)
    sp = add("screenshot", "save the picture of the scope's screen as PNG (Experimental; needs otd with command 0x66)", cmd_screenshot)
    sp.add_argument("file", help="PNG file to write")
    sp.add_argument("--no-rle", action="store_true", help="transfer the raw picture (768000 bytes) instead of the run-length coded one")
    sp = add("fft", "spectrum of one channel", cmd_fft)
    sp.add_argument("--channel", type=int, default=1)
    sp.add_argument("--window", default="hann", choices=["hann", "rect", "hamming", "blackman"])
    sp.add_argument("--full", action="store_true", help="include the whole spectrum (JSON)")
    sp = add("record", "capture records into a .npz or .jsonl file", cmd_record)
    sp.add_argument("--file", required=True)
    sp.add_argument("-n", type=int, default=10)
    sp.add_argument("--samples", default="full", help="jsonl only: full | minmax:K | edges | lossless")
    sp = add("search", "capture until a condition matches (glitch, runt, forced, freq<N, bytes=TEXT ...)", cmd_search)
    sp.add_argument("--condition", required=True)
    sp.add_argument("--max-records", type=int, default=200)
    sp.add_argument("--max-time", type=float)
    sp.add_argument("--stop-after", type=int, default=1)
    sp.add_argument("--channel", type=int, default=1)
    sp.add_argument("--samples", default="none")
    sp = add("trigger", "set the hardware trigger (edge, pulse width, timeout) and optionally take records with it", cmd_trigger)
    sp.add_argument("--type", choices=["edge", "pulse", "overtime", "timeout"], help="trigger type (timeout = overtime)")
    sp.add_argument("--when", choices=["<", ">", "=", "!="], help="pulse: narrower than, wider than, about equal (95..105 %%), not equal")
    sp.add_argument("--width-ns", type=float, help="pulse / timeout width in ns (20 .. 4e9, steps of 10 ns)")
    sp.add_argument("--width-us", type=float, help="the same in microseconds")
    sp.add_argument("--width-ms", type=float, help="the same in milliseconds")
    sp.add_argument("--polarity", choices=["pos", "neg"], help="pos = high pulse / stays high, neg = low pulse / stays low")
    sp.add_argument("--sensitivity", choices=["high", "mid", "low"], help="edge trigger hysteresis")
    sp.add_argument("--level-counts", type=float, help="trigger level in ADC counts (25 per division); --level-v is volts, --level auto the middle of the signal")
    sp.add_argument("--source", help="trigger source: only ch1 exists in the hardware (others are refused with an explanation)")
    sp.add_argument("--coupling", help="not available in the hardware (refused with an explanation)")
    sp.add_argument("--noise-reject", action="store_true", help="not available in the hardware (refused with an explanation)")
    sp.add_argument("--holdoff-ms", type=float, help="trigger hold-off in ms (100 ns .. 10 s, steps of 10 ns; Experimental); the software hold-off of events is --holdoff-s of find-event / watch-event")
    sp.add_argument("--holdoff-ns", type=float, help="the same in ns")
    sp.add_argument("--capture", type=int, default=0, metavar="N", help="then take N records and report how many were triggered by the event")
    for name, fn, help_ in (("find-event", cmd_find_event, "software trigger with stop on match: take records until the event is in one (glitch, runt, wider, narrower, edges, level, differs)"),
                            ("watch-event", cmd_watch_event, "count an event over time: rate, intervals and the dead time; without --condition the hardware trigger is counted")):
        sp = add(name, help_, fn)
        sp.add_argument("--condition", choices=["wider", "narrower", "glitch", "runt", "edges", "level", "differs"], required=name == "find-event",
                        help="software event" + ("" if name == "find-event" else " (omit: count the records of the hardware trigger set with `trigger`)"))
        sp.add_argument("--width-ns", type=float, help="wider / narrower / glitch: pulse width threshold in ns")
        sp.add_argument("--runt-pct", type=float, help="runt: peak stays below this percentage of the swing (10 .. 99)")
        sp.add_argument("--edge-count", type=float, help="edges: more than this many edges in the record (1 .. 4000)")
        sp.add_argument("--event-level-counts", type=float, help="level: counts (>= 0 the maximum reaches it, < 0 the minimum reaches it)")
        sp.add_argument("--event-level-v", type=float, help="level: volts of the channel")
        sp.add_argument("--delta-counts", type=float, help="differs: deviation from the previous record in counts (1 .. 254)")
        sp.add_argument("--event-channel", type=int, default=1, choices=[1, 2], help="channel the event is looked for on (default 1)")
        sp.add_argument("--max-records", type=int, default=300 if name == "find-event" else 2000)
        sp.add_argument("--holdoff-s", type=float, default=0.0, help="software hold-off: events closer than this after a counted one are ignored")
        sp.add_argument("--backend", choices=["auto", "host", "device"], default="auto", help="host: the PC tests every record; device: the firmware's software trigger (less dead time)")
        if name == "find-event":
            sp.add_argument("--timeout", type=float, dest="timeout_s", help="seconds of scope time to look for the event")
            sp.add_argument("--max-hits", type=int, default=1)
            sp.add_argument("--no-stop", action="store_true", help="do not stop at the first hit: collect up to --max-hits")
            sp.add_argument("--samples", default="none", help="JSON: sample data of the hit records: none | full | minmax:K | edges | lossless")
            sp.add_argument("--resume", action="store_true", help="device backend: go back to RUN after the stop on match")
        else:
            sp.add_argument("--duration", type=float, default=10.0, help="seconds of scope time (default 10)")
            sp.add_argument("--follow", action="store_true", help="print every event when it is seen (text mode)")
            sp.add_argument("--max-events", type=int, default=100, help="events listed")
    sp = add("profile", "which scope is this and may OpenTrace write to it? (experimental, read only): the device profile state the firmware reports, and the report template for a model nobody has sent yet", cmd_profile)
    sp.add_argument("--report", action="store_true", help="print the report template (docs/CONTRIBUTING-DEVICES.md), filled with what can be read from the scope")
    sp.add_argument("--out", metavar="FILE", help="with --report: write the template to this file instead of printing it")
    sp = add("compress", "show compression modes for one record", cmd_compress)
    sp.add_argument("--channel", type=int, default=1)
    sp = add("diag", "support report (JSON + Markdown ticket), read only", cmd_diag)
    sp.add_argument("--out", metavar="FILE", help="file name stem (.json and .md are added; default opentrace-diag-<time> in the current directory)")
    sp.add_argument("--no-device", action="store_true", help="host and USB description only; do not open the scope")
    sp.add_argument("--ticket", action="store_true", help="also print the Markdown ticket to stdout")
    sp.add_argument("--note", action="append", default=[], metavar="TEXT", help="free text for the report, repeatable")
    sp.add_argument("--panel", metavar="FILE", help="attach a panel.json written by tools/learn_panel.py (key codes, knobs, LED lab of this model)")
    sp = add("dump-system", "copy identification, file list and (levels files / full) the software of the scope to this PC for a device profile; read only", cmd_dump_system)
    sp.add_argument("--out", metavar="DIR", default="opentrace-system", help="output folder (default ./opentrace-system); --level info|files|full chooses the stage "
                    "(info: identification and md5 of every file, default; files: plus the small files; full: plus the whole file system, fast link only)")
    sp.add_argument("--resume", action="store_true", help="continue an interrupted dump in --out")
    sp.add_argument("--dry-run", action="store_true", help="show the plan, sizes and times; the scope is not opened")
    sp.add_argument("--manifest-only", action="store_true", help="level info only: write the small manifest (a few KB) to paste into an issue")
    sp.add_argument("--yes", action="store_true", help="do not ask for the consent (you have read the text of `dump-system --dry-run`)")
    sp.add_argument("--log", metavar="FILE", help="step log, one JSON object per line (default: next to the archive)")
    sp.add_argument("--shell-token", metavar="TOKEN", help="pairing token for shell commands (or OPENTRACE_SHELL_TOKEN), for a firmware that asks for it")
    sp.add_argument("--raw-mtd", action="store_true", help="level full: also copy the raw bootloader / kernel / logo flash partitions")
    sp.add_argument("--keep-work", action="store_true", help="keep the work folder after the archive is written")
    sp.add_argument("--step-timeout", type=float, default=60.0, help="seconds without an answer before a step counts as lost (default 60)")
    sp.add_argument("--hash-timeout", type=float, default=900.0, help="seconds the scope may take to list and hash its files (default 900)")
    sp = add("vertical", "vertical front end: read the state, change ONE setting at a time (guarded), save / restore (never opens the gate)", cmd_vertical)
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("--state", action="store_true", help="read only: range, coupling, bandwidth, position, on / off, relay quota, gate")
    g.add_argument("--set", nargs="+", metavar="KEY=VALUE", help="ch=1|2 and one or more of vdiv=V (as shown on the scope), coupling=dc|ac|gnd, bw=on|off, "
                   "position=DIV, enabled=true|false, probe=1|10|100, invert=true|false; applied one after the other, stops at the first refusal")
    g.add_argument("--restore", action="store_true", help="restore the settings saved in --snapshot-file")
    sp.add_argument("--snapshot-file", default="opentrace-vertical.json", help="--set saves the state from before the first change here (kept if it exists); --restore reads it")
    sp.add_argument("--allow-sensitive", action="store_true", help="allow the ranges below 20 mV/div at the input")
    sp.add_argument("--max-relay-changes", type=int, help="refuse a change that needs more relay changes than this")
    sp = add("horizontal", "horizontal position and zoom window of the scope's display (Experimental, display only): read, set, centre", cmd_horizontal)
    sp.add_argument("--div", type=float, metavar="DIV", help="position of the trigger point from the screen centre in divisions (200 samples; + = the waveform moves right)")
    sp.add_argument("--us", type=float, metavar="US", help="the same in microseconds")
    sp.add_argument("--samples", type=int, help="the same in samples")
    sp.add_argument("--delay-us", type=float, metavar="US", help="minus the position: the time at the screen centre relative to the trigger point, in microseconds")
    sp.add_argument("--zoom", type=int, choices=[1, 2, 4, 8, 16, 32], help="window of 3200 / zoom samples around the screen centre")
    sp.add_argument("--center", action="store_true", help="position 0 (the press of the knob; the zoom stays)")
    sp.add_argument("--holdoff-ns", type=float, help="also set the trigger hold-off (100 ns .. 10 s)")
    sp = add("autorange", "choose V/div of a channel so that the signal fills 60 to 80 percent of the grid (guarded range changes)", cmd_autorange)
    sp.add_argument("--channel", type=int, default=1, choices=[1, 2])
    sp.add_argument("--max-changes", type=int, default=4, help="largest number of range changes (default 4)")
    sp.add_argument("--fill", default="60:80", help="wanted fill of the grid height in percent, LOW:HIGH (default 60:80)")
    sp.add_argument("--allow-sensitive", action="store_true")
    sp.add_argument("--snapshot-file", help="save the state from before the first change here")
    sp = add("pair", "pair this PC with the scope for shell access: the scope shows a question and blinks the MATH key, press it (needs --device or --sim)", cmd_pair)
    sp.add_argument("--label", metavar="NAME", help="the name the scope shows (1 to 24 printable ASCII characters; default opentrace@<host>)")
    sp.add_argument("--wait", type=float, default=40.0, metavar="SECONDS", help="how long to wait for the key at the scope (default 40; the question stays up for 30 s)")
    sp = add("pairings", "the pairings of this PC and of the scope: --list (default), --revoke this PC's token at the scope, --forget the local token only", cmd_pairings)
    g = sp.add_mutually_exclusive_group()
    g.add_argument("--list", action="store_true", help="the tokens kept on this PC (names, no secrets); with --device or --sim also the clients the scope knows")
    g.add_argument("--revoke", action="store_true", help="this PC's token revokes itself at the scope and is removed here (all clients at once: only in the menu at the scope)")
    g.add_argument("--forget", action="store_true", help="remove the local token without asking the scope (needs the device id from --device or --sim; --device-id gives it)")
    sp.add_argument("--device-id", metavar="HEX", help="with --forget: the id of the scope (16 hex digits, shown by --list)")
    sp = add("mcp", "MCP server on stdin/stdout for AI clients (JSON-RPC, needs --sim or --device); see docs/host_api.md", cmd_mcp)
    sp.add_argument("--rate-limit", type=int, default=30, help="tool calls per second (0 = unlimited, default 30)")
    sp.add_argument("--max-request-bytes", type=int, default=1 << 20, help="largest accepted request line (default 1 MiB)")
    sp.add_argument("--max-vertical-changes", type=int, default=20, help="hardware changes of the vertical front end per session (default 20)")
    return p


def make_scope(a, setup=True):
    if a.device and a.sim:
        raise SystemExit("choose either --sim or --device")
    if a.device:
        sc = Scope.device(vdiv=None if a.vdiv is None else (a.vdiv, a.vdiv))
    elif a.sim:
        opts = parse_opts(a.sim_opt)
        if a.sim2:
            opts["source2"] = a.sim2
        sc = Scope.sim(a.sim, seed=a.seed, vdiv=None if a.vdiv is None else (a.vdiv, a.vdiv), **opts)
    else:
        raise SystemExit("choose a source: --sim <" + "|".join(sorted(SOURCES)) + "> or --device")
    trig = {}
    if a.slope:
        trig["slope"] = a.slope
    if a.mode:
        trig["mode"] = a.mode
    if a.level is not None:
        trig["level"] = "auto" if a.level == "auto" else float(a.level)
    if a.level_v is not None:
        trig["level_v"] = a.level_v
    tb = a.timebase
    tb = "auto" if tb == "auto" else (int(tb) if tb is not None else None)
    if setup and (tb is not None or trig):          # nothing is written to the scope unless a setup option was given
        sc.configure(timebase=tb, trigger=trig)
    return sc


def fmt_val(v):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.6g}"
    return str(v)


def kv_lines(d, indent=0, skip=()):
    out = []
    pad = " " * indent
    for k, v in d.items():
        if k in skip:
            continue
        if isinstance(v, dict):
            out.append(f"{pad}{k}:")
            out += kv_lines(v, indent + 2, skip)
        elif isinstance(v, (list, tuple)) and len(v) > 12:
            out.append(f"{pad}{k}: [{len(v)} items]")
        else:
            out.append(f"{pad}{k}: {fmt_val(v)}")
    return out


def ascii_plot(x, width=100, height=12):
    x = np.asarray(x, dtype=float)
    k = max(len(x) // width, 1)
    n = len(x) // k
    mn = x[: n * k].reshape(n, k).min(axis=1)
    mx = x[: n * k].reshape(n, k).max(axis=1)
    lo, hi = float(x.min()), float(x.max())
    if hi - lo < 1:
        hi = lo + 1
    rows = []
    for r in range(height):
        top = hi - (hi - lo) * r / height
        bot = hi - (hi - lo) * (r + 1) / height
        rows.append("".join("#" if (mx[i] >= bot and mn[i] <= top) else " " for i in range(n)).rstrip())
    return "\n".join(rows)


def emit(a, data, text):
    if a.json:
        print(dumps(data, indent=None, separators=(",", ":")))
    else:
        print(text() if callable(text) else text)


def cmd_info(a):
    sc = make_scope(a)
    d = sc.info()
    emit(a, d, lambda: "\n".join(kv_lines(d)))


def cmd_sources(a):
    from .sources import make_source
    d = {n: {k: v for k, v in make_source(n).describe().items() if k != "source"} for n in sorted(SOURCES)}
    emit(a, d, lambda: "\n".join(f"{n}: " + ", ".join(f"{k}={fmt_val(v)}" for k, v in o.items() if not k.startswith("glitch"))
                                 for n, o in d.items()))


def cmd_capture(a):
    sc = make_scope(a)
    recs = sc.capture(a.n, raw=a.raw)
    out = {"info": sc.info(), "records": []}
    for r in recs:
        d = r.to_dict(a.samples if a.json else "none")
        if a.measure:
            d["measure"] = sc.measure(r, "both")
        out["records"].append(d)

    def text():
        lines = []
        for r, d in zip(recs, out["records"]):
            lines.append(f"record {r.index}: timebase {r.timebase} ({r.period_ns:g} ns/sample, {r.record_ns / 1e3:g} us), "
                         f"{'triggered' if r.triggered else 'FORCED (no trigger)'}, ch1 {r.ch1.min()}..{r.ch1.max()}")
            if a.measure:
                lines += kv_lines(d["measure"]["ch1"], 2, skip=("n",))
            if a.plot:
                lines.append(ascii_plot(r.ch1))
        return "\n".join(lines)
    emit(a, out, text)


def cmd_measure(a):
    sc = make_scope(a)
    ch = "both" if a.channel == "both" else int(a.channel)
    res = [sc.measure(r, ch) for r in sc.capture(a.n, raw=a.raw)]
    data = res[0] if a.n == 1 else res
    emit(a, data, lambda: "\n".join(
        (f"[{i}]\n" if a.n > 1 else "") + "\n".join(kv_lines(r)) for i, r in enumerate(res)))


def cmd_insights(a):
    sc = make_scope(a)
    sc.grab(raw=True)
    cards = sc.insights()
    emit(a, cards, lambda: "\n".join(f"[{c['severity']}] {c['title']}\n  " + "\n  ".join(c["lines"]) for c in cards))


def cmd_decode(a):
    sc = make_scope(a)
    sc.grab(raw=True)
    res = sc.decode(a.protocol, channel=a.channel, min_confidence=a.min_confidence, **parse_opts(a.opt))
    emit(a, res, lambda: "\n".join(f"{r['label']} (confidence {r['confidence']}, {r['source']}): {r['text']}" for r in res) or "nothing decoded")


def cmd_decode_long(a):
    if a.sim and not any(str(o).startswith("sync=") for o in a.sim_opt):
        a.sim_opt = list(a.sim_opt) + ["sync=False"]         # free-running trigger: records cut the messages anywhere
    sc = make_scope(a)
    ch = None if a.channel in (None, "auto") else (int(a.channel) if a.channel in ("1", "2") else a.channel)
    kw = {"uart_mode": a.uart_mode, "idle_chars": a.idle_chars, "dmx_slots": a.dmx_slots, "leds": a.leds}
    res = sc.decode_long(a.records, a.protocol, ch, history=a.history, can_db=a.can_db, as_object=True, **kw)
    emit(a, res.to_dict(), lambda: res.text(a.limit))


def parse_values(s):
    if ":" in s and "," not in s:
        parts = [parse_value(p) for p in s.split(":")]
        lo, hi = parts[0], parts[1]
        step = parts[2] if len(parts) > 2 else 1
        n = int(round((hi - lo) / step))
        return [lo + i * step for i in range(n + 1)] if isinstance(lo, float) or isinstance(step, float) else list(range(lo, hi + 1, step))
    return [parse_value(p) for p in s.split(",")]


def cmd_screenshot(a):
    sc = make_scope(a, setup=False)
    shot = sc.screen(rle=not a.no_rle)
    shot.save(a.file)
    d = {"file": a.file, "width": 800, "height": 480, **shot.info}
    note = " (the simulator draws a plain picture: grid and last record)" if shot.info.get("simulated") else ""
    emit(a, d, lambda: f"{a.file}: 800 x 480, {shot.info['transfer_bytes']} of {shot.info['raw_bytes']} bytes transferred in {shot.info['requests']} request(s){note}")


def cmd_sweep(a):
    sc = make_scope(a)
    res = sc.sweep(a.param, parse_values(a.values), tuple(a.metrics.split(",")), a.channel, a.records)
    emit(a, res.to_dict(), res.table)


def cmd_watch(a):
    sc = make_scope(a)
    res = sc.watch(a.records, a.duration, tuple(a.metrics.split(",")), a.tol, a.baseline, a.channel)

    def text():
        lines = [f"{res['records']} records, {res['elapsed_s']:.3f} s, baseline " +
                 ", ".join(f"{k}={fmt_val(v)}" for k, v in res["baseline"].items())]
        for e in res["events"]:
            lines.append("  " + ", ".join(f"{k}={fmt_val(v)}" for k, v in e.items()))
        if not res["events"]:
            lines.append("  no events")
        return "\n".join(lines)
    emit(a, res, text)


def cmd_fft(a):
    sc = make_scope(a)
    sc.grab()
    d = sc.fft(channel=a.channel, window=a.window, full=a.full)
    emit(a, d, lambda: "\n".join(f"{p['freq_hz']:12.2f} Hz  {p['amp_counts']:7.2f} counts  {p['db']:6.1f} dB" for p in d["peaks"])
         + f"\nbin {d['bin_hz']:.2f} Hz, Nyquist {d['nyquist_hz']:.0f} Hz, THD {fmt_val(d['thd_pct'])} %")


def cmd_record(a):
    sc = make_scope(a)
    d = sc.record(a.file, a.n, raw=True, samples=a.samples)
    emit(a, d, f"{d['records']} records -> {d['path']}")


def cmd_search(a):
    sc = make_scope(a)
    res = sc.search(a.condition, a.max_records, a.max_time, a.stop_after, a.channel)
    d = res.to_dict(a.samples if a.json else "none")
    emit(a, d, lambda: f"{len(res.hits)} hit(s) in {res.scanned} records ({res.timeouts} timeouts, {res.elapsed_s:.3f} s)\n" +
         "\n".join(f"  record {h['record_index']} at {h['time_s']:.4f} s: {fmt_val(h['reason'])}" for h in res.hits))


def _trigger_text(d):
    lines = [f"trigger: {d['type']} on CH1, mode {d['mode']}"]
    if d["type"] == "edge":
        lines[0] += f", {d['slope']}"
    else:
        lines[0] += f", {d.get('when', '>')} {d['width_ns_effective']} ns, {'low' if d['polarity'] == 'neg' else 'high'} pulse" if d["type"] == "pulse" else \
            f", stays {'low' if d['polarity'] == 'neg' else 'high'} longer than {d['width_ns_effective']} ns"
    if d.get("level_counts") is not None:
        lines.append(f"level: {d['level_counts']:g} counts = {d['level_v']:g} V (CH1, {d['units']['level_v']})")
    lines.append(f"sensitivity: {d['sensitivity']}")
    if "sample_period_ns" in d:
        lines.append(f"timebase {d['timebase']}: {d['sample_period_ns']:g} ns per sample, record {d['record_ns'] * 1e-6:g} ms (trigger point in the middle)")
    lines += [f"warning: {w}" for w in d["warnings"]]
    return "\n".join(lines)


def cmd_trigger(a):
    sc = make_scope(a, setup=False)
    if a.timebase is not None:
        sc.configure(timebase="auto" if a.timebase == "auto" else int(a.timebase))
    kw = {}
    for src, dst in (("type", "type"), ("slope", "slope"), ("mode", "mode"), ("when", "when"), ("width_ns", "width_ns"), ("width_us", "width_us"),
                     ("width_ms", "width_ms"), ("polarity", "polarity"), ("sensitivity", "sensitivity"), ("level_counts", "level_counts"),
                     ("level_v", "level_v"), ("source", "source"), ("coupling", "coupling"), ("holdoff_ms", "holdoff_ms"), ("holdoff_ns", "holdoff_ns")):
        if getattr(a, src, None) is not None:
            kw[dst] = getattr(a, src)
    if a.level is not None:
        kw["level"] = "auto" if a.level == "auto" else float(a.level)
    if getattr(a, "noise_reject", False):
        kw["noise_reject"] = True
    d = sc.set_trigger(**kw)
    if a.capture:
        recs = sc.capture(a.capture, raw=True, skip_timeouts=True)
        d["capture"] = {"requested": a.capture, "records": len(recs), "triggered": sum(bool(r.triggered) for r in recs),
                        "forced": sum(not r.triggered for r in recs), "timeouts": a.capture - len(recs)}
    emit(a, d, lambda: _trigger_text(d) + ("\n" + f"capture: {d['capture']['triggered']} of {d['capture']['requested']} records triggered, {d['capture']['forced']} forced, "
                                           f"{d['capture']['timeouts']} timeouts" if "capture" in d else ""))


def _event_params(a):
    cond = a.condition
    if cond is None:
        return None, {}
    keys = {"wider": ("width_ns", a.width_ns), "narrower": ("width_ns", a.width_ns), "glitch": ("width_ns", a.width_ns), "runt": ("runt_pct", a.runt_pct),
            "edges": ("edge_count", a.edge_count), "differs": ("delta_counts", a.delta_counts)}
    if cond == "level":
        if a.event_level_v is not None:
            return cond, {"level_v": a.event_level_v}
        return cond, {} if a.event_level_counts is None else {"level_counts": a.event_level_counts}
    k, v = keys[cond]
    return cond, {} if v is None else {k: v}


def _event_lines(res, limit=20):
    lines = []
    for h in res.hits[:limit]:
        for e in h["events"][:3]:
            extra = ", ".join(f"{k}={fmt_val(v)}" for k, v in e.items() if k in ("width_ns", "edges", "peak_pct_of_swing", "extreme_counts", "score"))
            at = f" at {e['time_ns']:+g} ns in the record" if e.get("time_ns") is not None else ""
            lines.append(f"  record {h['record_index']}, t = {e['time_s']:.6f} s{at}: {e['kind']} {extra}")
    return lines


def cmd_find_event(a):
    sc = make_scope(a)
    cond, params = _event_params(a)
    res = sc.arm_event_trigger(cond, params, max_records=a.max_records, timeout_s=a.timeout_s, stop=not a.no_stop, channel=a.event_channel,
                               max_hits=a.max_hits, holdoff_s=a.holdoff_s, backend=a.backend, resume=a.resume)
    d = res.to_dict(a.samples if a.json else "none")
    st = res.stats
    emit(a, d, lambda: "\n".join([("EVENT FOUND: " if res.matched else "no event: ") + f"{cond} {params} on CH{a.event_channel} in {st['records_checked']} records, "
                                  f"{st['elapsed_s']:.3f} s ({st['backend']})"] + _event_lines(res) + [res.note]))
    if not res.matched:
        raise NoEvent()


def cmd_watch_event(a):
    sc = make_scope(a)
    cond, params = _event_params(a)
    cb = None
    if a.follow and not a.json:
        cb = lambda e: print(f"  t = {e['time_s']:.6f} s record {e['record_index']}: {e['kind']}", flush=True)       # noqa: E731
    res = sc.count_events(cond, params, duration_s=a.duration, max_records=a.max_records, channel=a.event_channel, holdoff_s=a.holdoff_s,
                          backend=a.backend, on_event=cb)
    d = res.to_dict("none", a.max_events)
    iv = d["intervals_s"]

    def text():
        lines = [f"{d['count']} event(s) of {d['condition']} in {d['stats']['elapsed_s']:.3f} s ({d['stats']['records_checked']} records, {d['stats']['backend']})",
                 f"rate seen {d['rate_per_s_seen']:g} /s, estimate {d['rate_per_s_estimate']:g} /s"
                 + (f" +- {d['rate_uncertainty_per_s']:g}" if d['rate_uncertainty_per_s'] is not None else "")
                 + (f", if random {d['rate_per_s_if_random_arrival']:g} /s" if "rate_per_s_if_random_arrival" in d else ""),
                 f"intervals: min {fmt_val(iv['min'])} s, median {fmt_val(iv['median'])} s, max {fmt_val(iv['max'])} s",
                 f"dead time: {100 * d['stats']['dead_time_fraction']:.1f} % of the time not observed"]
        lines += _event_lines(res, 10)
        lines.append(d["note"])
        return "\n".join(lines)
    emit(a, d, text)


def cmd_compress(a):
    sc = make_scope(a)
    sc.grab()
    rows = sc.compression_report(channel=a.channel)
    emit(a, rows, lambda: "\n".join(f"{r['mode']:>10}  {r['bytes']:5d} B  x{r['ratio']:<7} max error {r['max_error']}" for r in rows))


def cmd_diag(a):
    from . import diag
    tr = None
    if a.sim:
        from .transport import SimTransport
        tr = SimTransport(a.sim, seed=a.seed, **parse_opts(a.sim_opt))
    elif a.device and a.no_device:
        raise SystemExit("choose either --device or --no-device")
    panel = None
    if a.panel:
        try:
            panel = json.loads(Path(a.panel).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            panel = f"{type(e).__name__}: {e}"
    report = diag.collect_report(tr, sim=bool(a.sim), device=True, no_device=a.no_device, notes=a.note, panel=panel)
    pj, pm = diag.write_report(report, a.out)
    if a.json:
        print(dumps(report, indent=None, separators=(",", ":")))
    elif a.ticket:
        print(diag.render_markdown(report))
    else:
        ok = sum(1 for t in report["selftest"] if t["ok"] is True)
        print(f"report written: {pj} and {pm}\n  link {'ok' if report['link']['ok'] else 'not ok'}, "
              f"self-test {ok}/{len(report['selftest'])} passed, {len(report['notes'])} finding(s)")


def _profile_text(d):
    from . import profile as P
    L = [f"profile state: {d['state']}  -  {P.STATE_TEXT.get(d['state'], '')}"]
    if d.get("reason_code") == 1:
        L = [f"profile state: {d['state']}  -  simulator: there is no device to protect, the profile check does not apply"]
    elif d.get("profile"):
        L.append(f"profile: {d['profile']} ({d['name']})")
    if d.get("reason") and d["state"] not in ("supported", "unchecked") and d.get("reason_code") != 1:
        L.append(f"reason: {d['reason']}")
    if d.get("why"):
        L.append(f"difference: {d['why']}")
    if d.get("read"):
        L.append(f"read by the firmware: {d['read']}")
    if d.get("fingerprint"):
        L.append(f"fingerprint: {d['fingerprint']}")
    if d["state"] in ("readonly", "unknown"):
        L.append("what to do: " + P.REPORT_HINT)
    return "\n".join(L)


def cmd_profile(a):
    from . import profile as P
    if a.report:
        texts, note = None, ""
        if a.device:
            try:
                sc = make_scope(a)
                texts = P.read_detect_texts(sc.transport.shell)
            except (TransportError, PairingError, OSError, SystemExit) as e:
                note = f"(the scope could not be read: {e}; the fields are left empty)"
        detected = P.detect(texts or {})
        res = P.classify(detected, P.load_profiles())
        text = P.report_text(detected, res) + (("\n" + note + "\n") if note else "")
        if a.out:
            Path(a.out).write_text(text, encoding="utf-8")
            print(f"report template written: {a.out}")
        else:
            print(text)
        return
    sc = make_scope(a)
    d = sc.profile_info()
    emit(a, d, lambda: _profile_text(d))


def cmd_dump_system(a):
    import os
    from . import sysdump
    # --level is the common option (trigger level); here it takes info | files | full
    req = a.level if isinstance(a.level, str) else "info"
    if req not in sysdump.LEVELS:
        raise SystemExit("dump-system: --level must be info, files or full")
    level = "info" if a.manifest_only else req
    if a.manifest_only and req != "info":
        raise SystemExit("--manifest-only works with --level info only")
    opts = sysdump.Options(level=level, out=a.out, resume=a.resume, manifest_only=a.manifest_only, log=a.log,
                           shell_token=a.shell_token or os.environ.get("OPENTRACE_SHELL_TOKEN") or None, raw_mtd=a.raw_mtd,
                           keep_work=a.keep_work, step_timeout=a.step_timeout, hash_timeout=a.hash_timeout)
    if a.dry_run:
        print(f"dump-system plan (level {level}; the scope is not opened, nothing is written):\n{sysdump.plan_text(level)}")
        print("\nThe sizes of a real run come from the scope; the times are estimates and are corrected while it runs.")
        print("Only with the OpenTrace firmware running (fast link) is level full possible; with the original program only level info "
              "and a small selection of files, about 150 B/s. To install OpenTrace first: ./install.sh (docs/INSTALL.md).")
        return
    if a.sim:
        raise SystemExit("dump-system reads a real scope; the simulator has no files")
    if not a.yes:
        if not sys.stdin.isatty():
            raise SystemExit("dump-system asks for your consent; run it in a terminal, or add --yes after reading `dump-system --dry-run`")
        if not sysdump.confirm(opts):
            print("not confirmed: nothing was done.")
            return
    res = sysdump.dump(opts)
    where = res.archive or res.manifest_file
    if a.json:
        print(dumps({"archive": str(res.archive) if res.archive else None, "manifest": str(res.manifest_file) if res.manifest_file else None,
                     "complete": res.complete, "log": str(res.log_file), "notes": res.notes}))
    else:
        print(f"{'done' if res.complete else 'done, but some files could not be copied (see the log; --resume retries them)'}: {where}")
        print(f"log: {res.log_file}")
        for n in res.notes:
            print("note: " + n)


def _truthy(v):
    if str(v).lower() in ("1", "true", "on", "yes"):
        return True
    if str(v).lower() in ("0", "false", "off", "no"):
        return False
    raise ValueError(f"expected on / off or true / false, got {v!r}")


def _vertical_text(s):
    out = []
    for k, c in s["channels"].items():
        out.append(f"{k.upper()}: {c['vdiv_v']:g} V/div (range {c['input_vdiv_v'] * 1e3:g} mV at the input x probe {c['probe']}x), {c['coupling'].upper()}, "
                   f"BW {'20 MHz' if c['bw_limit'] else 'full'}, position {c['position_div']:+g} div, {'on' if c['enabled'] else 'OFF'}"
                   + (", inverted" if c["invert"] else "") + ("" if c["range_known"] else "  [range not verified: front end not armed]"))
    r, g = s["relay"], s["gate"]
    out.append(f"relay quota: {r['remaining']} of {r['limit']} changes left in {r['window_s'] // 60} min" + (f", next in {r['wait_s']} s" if r["wait_s"] else ""))
    out.append("gate: " + ("writable (" + g["mode"].split(" (")[0] + ")" if g["writable"] else "CLOSED: " + str(g["reason"])))
    if "change" in s:
        c = s["change"]
        out.insert(0, f"CH{c['channel']} {c['param']}: " + (f"{c['from']} -> {c['to']} ({c['relay_changes']} relay change(s))" if c["changed"] else f"already {c['to']}"))
    return "\n".join(out)


_SET_KEYS = {"vdiv": "vdiv", "coupling": "coupling", "bw": "bw_limit", "bw_limit": "bw_limit", "position": "position", "pos": "position", "enabled": "enabled",
             "probe": "probe", "invert": "invert"}


def cmd_vertical(a):
    import json as _json
    sc = make_scope(a)
    if a.state:
        s = sc.vertical_state()
        s["volts"] = sc.vdiv_info()
        emit(a, s, lambda: _vertical_text(s))
        return
    if a.restore:
        try:
            snap = _json.loads(Path(a.snapshot_file).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ValueError(f"cannot read the snapshot {a.snapshot_file}: {e}") from None
        res = sc.restore_vertical(snap)
        emit(a, res, lambda: ("restored: " + ", ".join(f"CH{c['channel']} {c['param']} -> {c['to']}" for c in res["restored"]) if res["restored"] else "nothing to restore: the state is the saved one")
             + "\n" + _vertical_text(res["state"]))
        return
    kv = {}
    for tok in a.set:
        if "=" not in tok:
            raise ValueError(f"expected KEY=VALUE, got {tok!r}")
        k, v = tok.split("=", 1)
        kv[k.strip().lower()] = v.strip()
    ch = kv.pop("ch", kv.pop("channel", None))
    if ch is None or not kv:
        raise ValueError("--set needs ch=1|2 and at least one setting (vdiv, coupling, bw, position, enabled, probe, invert)")
    todo = []
    for k, v in kv.items():
        if k not in _SET_KEYS:
            raise ValueError(f"unknown setting {k!r} (known: ch, {', '.join(sorted(set(_SET_KEYS)))})")
        key = _SET_KEYS[k]
        val = float(v) if key in ("vdiv", "position") else int(v) if key == "probe" else v if key == "coupling" else _truthy(v)
        todo.append((key, val))
    snap_path = Path(a.snapshot_file)
    if not snap_path.exists():
        snap_path.write_text(_json.dumps(to_jsonable(sc.vertical_snapshot()), indent=1), encoding="utf-8")
    done, last = [], None
    for key, val in todo:
        try:
            last = sc.set_vertical(ch, allow_sensitive=a.allow_sensitive, max_relay_changes=a.max_relay_changes, **{key: val})
        except VerticalError as e:
            if done:
                print(f"opentrace: {len(done)} setting(s) applied before the refusal: " + ", ".join(f"{c['param']} -> {c['to']}" for c in done), file=sys.stderr)
            raise
        done.append(last["change"])
    last["changes"] = done
    emit(a, last, lambda: _vertical_text(last) + f"\nsaved start state: {snap_path} (python3 -m opentrace vertical --restore)")


def _horizontal_text(d):
    lines = [f"position {d['position_text']} = {d['position_div']:+.2f} div ({d['position_samples']:+d} samples): the trigger point is right of the screen centre by that much" if d["position_samples"] else
             "position 0: the trigger point is in the middle of the screen",
             f"zoom x{d['zoom']}: window {d['window_samples']} samples = {d['window_div']:g} div = {d['window_s'] * 1e6:g} us, first visible sample {d['first_sample']} (the trigger point is sample {d['trigger_sample']})",
             f"limits at this zoom: {d['limits_div'][0]:+.2f} .. {d['limits_div'][1]:+.2f} div ({d['limits_samples'][0]} .. {d['limits_samples'][1]} samples)",
             f"hold-off {d['holdoff_ns']:g} ns", "Experimental, display only: the acquisition and the trigger are unchanged; measurements use the whole record"]
    return "\n".join(lines)


def cmd_horizontal(a):
    sc = make_scope(a, setup=False)
    if a.timebase is not None:
        sc.configure(timebase="auto" if a.timebase == "auto" else int(a.timebase))
    kw = {}
    if a.div is not None:
        kw["position_div"] = a.div
    if a.us is not None:
        kw["position_s"] = a.us * 1e-6
    if a.samples is not None:
        kw["position_samples"] = a.samples
    if a.delay_us is not None:
        kw["delay_s"] = a.delay_us * 1e-6
    if a.zoom is not None:
        kw["zoom"] = a.zoom
    if a.center:
        kw["center"] = True
    if a.holdoff_ns is not None:
        sc.set_holdoff(ns=a.holdoff_ns)
    d = sc.set_horizontal_position(**kw) if kw else sc.horizontal_info()
    emit(a, d, lambda: _horizontal_text(d))


def cmd_autorange(a):
    import json as _json
    sc = make_scope(a)
    try:
        lo, hi = (float(x) / 100 for x in a.fill.split(":"))
    except ValueError:
        raise ValueError("--fill is LOW:HIGH in percent, e.g. 60:80") from None
    if a.snapshot_file and not Path(a.snapshot_file).exists():
        Path(a.snapshot_file).write_text(_json.dumps(to_jsonable(sc.vertical_snapshot()), indent=1), encoding="utf-8")
    res = sc.autorange(a.channel, max_changes=a.max_changes, fill=(lo, hi), allow_sensitive=a.allow_sensitive)

    def text():
        lines = [f"CH{res['channel']}: {res['status']} - {res['message']}"]
        for st in res["steps"]:
            if st["action"] == "measure":
                lines.append(f"  measure @ {st['vdiv_v']:g} V/div: {st['vpp_counts']:g} counts pk-pk = {st['fill_pct']:g} % of the grid"
                             + (", CLIPPED" if st["clipped"] else "") + f" -> {st.get('decision', '')}")
            elif st["action"] == "set_range":
                lines.append(f"  set range -> {st['to_vdiv_v']:g} V/div" + (f" REFUSED ({st['kind']})" if st.get("refused") else f" ({st['relay_changes']} relay change(s))"))
            else:
                lines.append(f"  {st['action']}: {st.get('message', '')}")
        lines.append(f"{res['changes']} change(s), {res['relay_changes']} relay change(s), {res['relay_remaining']} left of the quota; now {res['vdiv_v']:g} V/div")
        return "\n".join(lines)
    emit(a, res, text)
    return


def cmd_pair(a):
    sc = make_scope(a, setup=False)

    def progress(secs, text):
        if not a.json:
            print(f"  waiting for the key at the scope ... {secs} s", file=sys.stderr, flush=True)
    if not a.json:
        print("Look at the scope: it asks for shell access and blinks the MATH key. Press that key to ALLOW, any other key to DENY.", file=sys.stderr, flush=True)
    r = sc.pair(a.label, timeout=a.wait, progress=progress)
    emit(a, r, lambda: f"paired: scope {r['devid']} as \"{r['label']}\"; the token is kept in {r['path']} (mode 0600) and sent with every shell command")


def _ago(t, now):
    if not t:
        return "unknown"
    d = max(0, int((now or t) - t))
    return "just now" if d < 60 else f"{d // 60} min ago" if d < 3600 else f"{d // 3600} h ago" if d < 86400 else f"{d // 86400} d ago"


def cmd_pairings(a):
    from .pairing import TokenStore
    store = TokenStore()
    if a.forget:
        devid = a.device_id
        if not devid:
            sc = make_scope(a, setup=False)
            devid = sc._pairing(store).device_id()
        r = {"devid": devid, "forgotten": store.delete(devid)}
        emit(a, r, lambda: f"the token for scope {devid} was removed from {store.path}" if r["forgotten"] else f"no token for scope {devid} in {store.path}")
        return
    if a.revoke:
        sc = make_scope(a, setup=False)
        r = sc.unpair(store)
        emit(a, r, lambda: f"revoked: scope {r['devid']} no longer accepts this PC's token" + ("" if r["persistent"] else " (but the scope could not write its file: it may come back after a restart)"))
        return
    local = [{"devid": k, "label": v.get("label"), "created": v.get("created")} for k, v in sorted(store.load().items()) if isinstance(v, dict)]
    out = {"local": local, "path": str(store.path)}
    if a.device or a.sim:
        sc = make_scope(a, setup=False)
        try:
            out["scope"] = sc.pairings(store)
        except PairingError as e:
            out["scope"] = {"error": str(e)}

    def text():
        lines = [f"tokens kept on this PC ({store.path}):"]
        lines += [f"  scope {r['devid']}  \"{r['label']}\"  paired {_ago(r['created'], __import__('time').time())}" for r in local] or ["  none"]
        s = out.get("scope")
        if s and "error" in s:
            lines.append(f"clients of the scope: {s['error']}")
        elif s:
            lines.append(f"clients of scope {s['devid']} (the scope's clock {'is not set' if not s['device_time'] else 'is set'}):")
            lines += [f"  \"{c['label']}\"  paired {_ago(c['created'], s['device_time'])}, last used {_ago(c['last_used'], s['device_time'])}" + ("  <- this PC" if c["this_pc"] else "")
                      for c in s["clients"]] or ["  none"]
        return "\n".join(lines)
    emit(a, out, text)


def cmd_mcp(a):
    from . import mcp_server
    mcp_server.main_from_args(a)


def main(argv=None):
    p = build_parser()
    a = p.parse_args(argv)
    for k, v in DEFAULTS.items():
        if not hasattr(a, k):
            setattr(a, k, v)
    try:
        a.func(a)
        return 0
    except SystemExit as e:
        if e.code not in (0, None):
            print(f"opentrace: {e.code}", file=sys.stderr)
            return 2
        return 0
    except NoEvent:
        return 1
    except DumpStopped as e:
        return _fail(a, e, e.code)
    except TriggerUnsupported as e:
        return _fail(a, e, 7)
    except (TriggerError, EventParamError) as e:
        return _fail(a, e, 2)
    except VerticalValueError as e:
        return _fail(a, e, 2)
    except VerticalError as e:
        return _fail(a, e, 6)
    except AcquisitionTimeout as e:
        return _fail(a, e, 3)
    except PairingError as e:
        return _fail(a, e, 8)
    except AnalysisMissing as e:
        return _fail(a, e, 4)
    except HorizontalError as e:
        return _fail(a, e, 2)
    except (TransportError, IOError) as e:
        return _fail(a, e, 5)
    except ValueError as e:
        return _fail(a, e, 2)


def _fail(a, e, code):
    if a.json:
        print(dumps({"error": str(e), "type": type(e).__name__, **({"kind": e.kind, "hint": e.hint} if isinstance(e, (VerticalError, TriggerError)) else
                                                                  {"hint": e.hint} if isinstance(e, (HorizontalError, HorizontalUnsupported)) else {})}))
    else:
        print(f"opentrace: {type(e).__name__}: {e}", file=sys.stderr)
        if isinstance(e, (TriggerError, HorizontalError, HorizontalUnsupported)) and e.hint:
            print(f"opentrace: hint: {e.hint}", file=sys.stderr)
    return code
