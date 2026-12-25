"""MCP server for the scope: JSON-RPC 2.0 over stdio, standard library only (``python3 -m opentrace mcp --sim sine`` or ``--device``).

One JSON message per line on stdin / stdout; diagnostics go to stderr. Protocol versions 2024-11-05 and 2025-03-26.

Safety: the tools use only the ``Scope`` API; there is no register, shell, file-system or firmware access. The vertical tools use the guarded firmware paths, never open
the gate of the analog writer, and are limited by confirmation, relay quota, changes per session (default 20) and minimum time between calls. Requests, answers, records,
samples and call rate are limited; tool errors come back as results with ``isError`` and a hint. Details: docs/host_api.md, section "MCP server".
"""
from __future__ import annotations

import base64
import collections
import json
import math
import sys
import time

import numpy as np

from . import _tb
from . import compress as cz
from . import events as _events
from . import measure as ms
from ._json import to_jsonable
from .scope import NSAMP, AcquisitionTimeout, AnalysisMissing, Scope
from .sources import SOURCES
from .transport import TransportError
from .trigger import TriggerError
from .events import EventParamError
from .vertical import VerticalError
from .horizontal import HorizontalError, HorizontalUnsupported

SERVER_NAME = "opentrace"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")          # newest first; the first one is the fallback answer

MAX_REQUEST_BYTES = 1 << 20          # one input line
MAX_RESULT_CHARS = 256 * 1024        # one tool result
MAX_RECORDS = 20                     # records per capture / measure call
MAX_RAW_RECORDS = 4                  # records per call when sample data is requested
MAX_POINTS = NSAMP                   # sample values per channel and record
MAX_SEARCH_RECORDS = 500
MAX_SEARCH_SECONDS = 30.0
MAX_EVENT_RECORDS = 3000            # records per find_event / count_events call
MAX_EVENT_SECONDS = 120.0           # seconds of scope time per find_event / count_events call
DEFAULT_RATE_PER_S = 30              # tool calls per second (0 = unlimited)
CALL_LOG_SIZE = 200
DEFAULT_MAX_VERTICAL_CHANGES = 20      # hardware changes of the vertical front end per server session
TOOL_MIN_INTERVAL_S = {"screenshot": 0.5, "vertical_state": 0.2, "set_vertical": 1.0, "autorange": 5.0, "restore_vertical": 2.0}   # minimum time between two calls of a tool
PROTOCOLS = ("auto", "uart", "can", "i2c", "spi", "dmx", "ws2812", "onewire")

UNITS = {"n": "samples", "period_ns": "ns", "vmin": "counts", "vmax": "counts", "vpp": "counts", "vmean": "counts",
         "vrms": "counts", "vac_rms": "counts", "raw_min": "counts", "raw_max": "counts", "vpp_v": "V",
         "vmean_v": "V", "vrms_v": "V", "vac_rms_v": "V", "freq_hz": "Hz", "period_s": "s", "duty": "fraction 0..1",
         "rise_ns": "ns", "fall_ns": "ns", "overshoot_pct": "%", "edges": "count", "vdiv_v": "V per division as shown on the scope (range x probe)",
         "probe": "probe factor set on the scope (null: unknown)"}


class ToolError(Exception):
    """A failure the caller can fix; ``hint`` says how."""

    def __init__(self, message, hint=None, kind="invalid_parameters"):
        super().__init__(message)
        self.hint, self.kind = hint, kind


_TYPES = {"string": lambda v: isinstance(v, str), "boolean": lambda v: isinstance(v, bool),
          "integer": lambda v: isinstance(v, int) and not isinstance(v, bool) or (isinstance(v, float) and v.is_integer()),
          "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v),
          "object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list), "null": lambda v: v is None}


def validate(value, schema, path="arguments"):
    """-> error text or None."""
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_TYPES[x](value) for x in types):
            return f"{path}: expected {' or '.join(types)}, got {type(value).__name__} ({json.dumps(value)[:40]})"
    if "enum" in schema and value not in schema["enum"]:
        return f"{path}: must be one of {schema['enum']}, got {json.dumps(value)[:40]}"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return f"{path}: must be >= {schema['minimum']}, got {value}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{path}: must be <= {schema['maximum']}, got {value}"
    if isinstance(value, str) and "maxLength" in schema and len(value) > schema["maxLength"]:
        return f"{path}: longer than {schema['maxLength']} characters"
    if isinstance(value, list):
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return f"{path}: more than {schema['maxItems']} items"
        if "minItems" in schema and len(value) < schema["minItems"]:
            return f"{path}: fewer than {schema['minItems']} items"
        if "items" in schema:
            for i, v in enumerate(value):
                e = validate(v, schema["items"], f"{path}[{i}]")
                if e:
                    return e
    if isinstance(value, dict):
        for k in schema.get("required", ()):
            if k not in value:
                return f"{path}: missing required parameter {k!r}"
        props = schema.get("properties", {})
        for k, v in value.items():
            if k in props:
                e = validate(v, props[k], f"{path}.{k}")
                if e:
                    return e
            elif schema.get("additionalProperties") is False:
                return f"{path}: unknown parameter {k!r} (known: {sorted(props)})"
            elif isinstance(schema.get("additionalProperties"), dict):
                e = validate(v, schema["additionalProperties"], f"{path}.{k}")
                if e:
                    return e
    return None


def _obj(props=None, required=()):
    return {"type": "object", "properties": props or {}, "required": list(required), "additionalProperties": False}


_CH = {"type": "integer", "enum": [1, 2], "description": "Channel 1 or 2."}
_NEW = {"type": "boolean", "description": "true (default): acquire a new record first; false: use the last record "
                                          "(an error if there is none yet)."}
_RAW = {"type": "string", "enum": ["none", "decimated", "minmax", "edges", "lossless_b64"],
        "description": "Sample data to return: none (default, statistics only), decimated (every k-th sample), minmax "
                       "(minimum and maximum per bucket, keeps glitches), edges (threshold crossings with 1/16 sample "
                       "position), lossless_b64 (compressed, exact, base64; see docs/host_api.md section Compression)."}
_MAXP = {"type": "integer", "minimum": 8, "maximum": MAX_POINTS,
         "description": f"Largest number of values per channel for decimated / minmax / edges (default 256, max {MAX_POINTS})."}
class _Image:
    """result of a tool that returns a picture: PNG bytes and a small dict of facts (sent as the text block)"""
    def __init__(self, png, meta):
        self.png, self.meta = png, meta


_RO = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_ACQ = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
_CFG = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_VERT = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False}      # switches relays of the analog input stage


def _units_for(d):
    return {k: UNITS[k] for k in d if k in UNITS}


def _clean_measure(m):
    d = to_jsonable(m)
    d["clipped"] = bool(m.get("raw_min") is not None and (m["raw_min"] <= -127 or m["raw_max"] >= 127))
    return d


def _edge_times(rec, ch, limit):
    """Threshold crossings of one channel: counts and times in ns relative to the trigger point."""
    rising, falling, mid = ms.schmitt_edges(rec.channel(ch))
    ev = sorted([(float(p), "rising") for p in rising] + [(float(p), "falling") for p in falling])
    t = [(p - rec.trigger_index) * rec.period_ns for p, _ in ev]
    gaps = np.diff([p for p, _ in ev]) * rec.period_ns if len(ev) > 1 else np.array([])
    d = {"channel": ch, "count": len(ev), "rising": int(len(rising)), "falling": int(len(falling)),
         "threshold_counts": float(mid),
         "edges": [{"time_ns": round(tt, 1), "kind": k} for tt, (_, k) in zip(t[:limit], ev[:limit])],
         "truncated": len(ev) > limit}
    if len(gaps):
        d["interval_ns"] = {"min": float(gaps.min()), "median": float(np.median(gaps)), "max": float(gaps.max())}
    return d


def _samples(rec, ch, mode, max_points):
    """Bounded sample data of one channel -> dict (JSON friendly)."""
    x = rec.channel(ch)
    if mode == "decimated":
        k = max(1, math.ceil(len(x) / max_points))
        return {"mode": "decimated", "step": k, "step_ns": k * rec.period_ns, "first_index": 0, "values": x[::k].astype(int).tolist()}
    if mode == "minmax":
        k = max(1, math.ceil(len(x) / max(max_points // 2, 1)))
        mn, mx = cz.decimate_minmax(x, k)
        return {"mode": "minmax", "bucket": k, "bucket_ns": k * rec.period_ns, "min": mn.tolist(), "max": mx.tolist()}
    if mode == "edges":
        e = cz.edge_list(x)
        e = dict(e)
        e["edges"] = e["edges"][:max_points]
        e["note"] = "edges: [sample position, direction +1 rising / -1 falling]; time = (position - trigger_index) * period_ns"
        return e
    if mode == "lossless_b64":
        return {"mode": "lossless_b64", "bytes": base64.b64encode(cz.compress_lossless(x)).decode(),
                "decoder": "opentrace.compress.decompress (base64 first)"}
    raise ToolError(f"unknown raw mode {mode!r}")


def _record_head(rec):
    return {"index": rec.index, "timebase": rec.timebase, "sample_period_ns": rec.period_ns, "record_ns": rec.record_ns,
            "time_per_div_s": _tb.time_per_div_s(rec.timebase), "samples": rec.n, "trigger_index": rec.trigger_index,
            "triggered": rec.triggered, "timestamp_s": rec.timestamp_s, "vdiv": list(rec.vdiv), "vdiv_v": list(rec.vdiv),
            "probe": list(rec.probe) if rec.probe else None, "vdiv_source": rec.vdiv_source}


def _record_summary(sc, rec, raw, max_points, max_edges):
    d = _record_head(rec)
    chs = {}
    for ch in (1, 2):
        if (rec.ch1 if ch == 1 else rec.ch2) is not None:
            m = _clean_measure(ms.measure(rec.channel(ch), rec.period_ns, rec.vdiv[ch - 1], zero=rec.zero_of(ch)))
            m["vdiv_v"], m["probe"] = rec.vdiv[ch - 1], (rec.probe[ch - 1] if rec.probe else None)
            c = {"stats": m, "edge_list": _edge_times(rec, ch, max_edges)}
            if raw != "none":
                c["samples"] = _samples(rec, ch, raw, max_points)
            chs[f"ch{ch}"] = c
    d["channels"] = chs
    d["units"] = {"stats": _units_for(next(iter(chs.values()))["stats"]) if chs else {},
                  "time_ns": "ns relative to the trigger point", "samples": "ADC counts, 25 per division, range -128..127"}
    return d


class McpServer:
    def __init__(self, scope, sim=False, rate_per_s=DEFAULT_RATE_PER_S, max_request_bytes=MAX_REQUEST_BYTES,
                 max_result_chars=MAX_RESULT_CHARS, max_vertical_changes=DEFAULT_MAX_VERTICAL_CHANGES, tool_min_interval_s=None):
        self.scope = scope
        self.max_vertical_changes = max_vertical_changes
        scope.vertical_change_limit = max_vertical_changes
        self.tool_min_interval_s = dict(TOOL_MIN_INTERVAL_S) if tool_min_interval_s is None else dict(tool_min_interval_s)
        self._tool_last = {}
        self._vbase = self._vprev = None
        self._audit = None
        self._audit_event = None
        self._changed = False
        self.sim = bool(sim)
        self.rate_per_s = rate_per_s
        self.max_request_bytes = max_request_bytes
        self.max_result_chars = max_result_chars
        self.initialized = False
        self.protocol = None
        self.calls = collections.deque(maxlen=CALL_LOG_SIZE)     # audit trail of tool calls
        self._stamps = collections.deque()
        self.n_calls = 0
        self._tools = {}
        self._build_tools()

    def _tool(self, name, description, schema, fn, annotations):
        self._tools[name] = {"def": {"name": name, "description": description, "inputSchema": schema, "annotations": annotations},
                             "fn": fn}

    def _build_tools(self):
        T = self._tool
        T("describe",
          "What this scope and this server can do and cannot do: channels, resolution, record length, timebase table, trigger "
          "options, decode protocols, search conditions, limits, and hints for working with it. Call this first. Does not touch the scope.",
          _obj(), self.t_describe, _RO)
        T("explain_state",
          "Current setup and the last record in plain words plus numbers: timebase, what the trigger waits for, level in counts "
          "and volts, statistics of the scope session, and why a number may not be trustworthy (forced trigger, clipping, record "
          "cuts the signal, volts assume the configured V/div). Does not acquire.",
          _obj(), self.t_explain_state, _RO)
        T("set_timebase",
          "Set the timebase (time per division) and optionally the volts-per-division used to convert counts to volts. "
          "Index 9..22 are verified (10 ns .. 200 us per sample, record 40 us .. 0.8 s), 23..31 untested; 'auto' scans for a "
          "setting that shows the signal. vdiv is only a fallback conversion factor for volts: when the scope's real range can be read (vertical_state) "
          "that range and the probe factor are used instead; vdiv never changes the analog front end (use set_vertical for that).",
          _obj({"timebase": {"type": ["integer", "string"], "description": "Index 9..31, or the string 'auto'."},
                "vdiv": {"type": "number", "minimum": 0.001, "maximum": 1000,
                         "description": "Fallback volts per division (as shown on the scope) used only while the real range cannot be read (default 1)."}},
               ["timebase"]), self.t_set_timebase, _CFG)
        T("set_trigger",
          "Set the HARDWARE trigger (FPGA, source CH1 only). edge: slope + level. pulse: pulse width condition when '<' '>' '=' '!=' against width_ns "
          "(also width_us / width_ms; 20 ns .. 4 s) with polarity pos (high pulse) / neg (low pulse). overtime (alias timeout): the signal stays in one state "
          "longer than the width. mode 'auto' free-runs after about 50 ms (records marked not triggered), 'normal' waits for the event (capture then times "
          "out). level_counts (ADC counts, 25 per division, -128..127), level_v (volts of CH1) or level 'auto'. holdoff_ms / holdoff_ns set the trigger hold-off "
          "(100 ns .. 10 s, default 500 ns; Experimental). The hardware has NO trigger "
          "coupling, noise rejection or other source than CH1: asking for them fails with kind not_supported_by_hardware and says what to do instead. "
          "Glitch, runt, wider, narrower, edge count, level and differs are SOFTWARE events: use find_event (stop on match) or count_events. The result shows the "
          "trigger as the scope has it, with level in counts and volts and warnings (for example a pulse longer than the part of the record before the trigger point).",
          _obj({"type": {"type": "string", "enum": ["edge", "pulse", "overtime", "timeout"], "description": "Hardware trigger type; timeout = overtime."},
                "slope": {"type": "string", "enum": ["rise", "fall"], "description": "Edge trigger slope."},
                "mode": {"type": "string", "enum": ["auto", "normal"]},
                "level": {"type": ["number", "string"], "description": "Counts (-128..127) or the string 'auto' (mid level of a fresh record)."},
                "level_counts": {"type": "number", "description": "Level in ADC counts (-128..127, 25 per division)."},
                "level_v": {"type": "number", "description": "Level in volts of CH1 (uses the volts per division of the scope, see vertical_state)."},
                "sensitivity": {"type": "string", "enum": ["high", "mid", "low"], "description": "Edge trigger hysteresis (the only noise filter the trigger has)."},
                "when": {"type": "string", "enum": ["=", "!=", ">", "<"], "description": "Pulse width condition: < narrower than, > wider than, = about equal (95..105 %), != not equal."},
                "width_ns": {"type": "number", "minimum": 20, "maximum": 4e9, "description": "Pulse / timeout width in ns (20 .. 4e9, steps of 10 ns)."},
                "width_us": {"type": "number", "minimum": 0.02, "maximum": 4e6, "description": "The same in microseconds."},
                "width_ms": {"type": "number", "minimum": 2e-5, "maximum": 4000, "description": "The same in milliseconds."},
                "polarity": {"type": "string", "enum": ["pos", "neg"], "description": "pos = high pulse (timeout: stays high), neg = low pulse (stays low)."},
                "source": {"type": "string", "enum": ["ch1", "ch2", "ext"], "description": "Only ch1 exists in the hardware; ch2 / ext fail with an explanation."},
                "coupling": {"type": "string", "enum": ["dc", "ac", "hf_reject", "lf_reject"], "description": "Not available in the hardware: fails with an explanation."},
                "noise_reject": {"type": "boolean", "description": "Not available in the hardware: true fails with an explanation."},
                "holdoff_ms": {"type": "number", "minimum": 0, "maximum": 10000, "description": "Trigger hold-off in milliseconds (100 ns .. 10 s, steps of 10 ns; default 0.0005 = 500 ns). Experimental; the event software hold-off is holdoff_s of find_event / count_events."},
                "holdoff_ns": {"type": "number", "minimum": 0, "maximum": 1e10, "description": "The same in nanoseconds (100 .. 1e10)."}}),
          self.t_set_trigger, _CFG)
        T("get_horizontal_position",
          "READ ONLY. Horizontal position, zoom and window of the scope's display (Experimental): where the trigger point sits right of the screen centre in samples, seconds "
          "and divisions, the zoom (x1 .. x32), the visible samples, the limits at this zoom and the hold-off. A display setting only: the record always holds 4064 samples with "
          "the trigger point at sample 2022. Does not acquire.",
          _obj(), self.t_get_horizontal, _RO)
        T("set_horizontal_position",
          "Move or zoom the window that the scope's screen shows over the record (Experimental; display only: nothing is written to the FPGA, the acquisition and the trigger "
          "stay, measurements use the whole record). Give at most one of position_div (divisions of 200 samples), position_us, position_samples or delay_us "
          "(= minus position: the time at the screen centre relative to the trigger), and/or zoom (1, 2, 4, 8, 16, 32), or center=true (position 0, the press of the "
          "knob). Positive position moves the waveform right and shows more of the time before the trigger. With x1 the range is -2.2 .. +2.1 divisions (-442 .. +422 "
          "samples). A true trigger delay is not part of this. Returns the horizontal state; call get_horizontal_position to read it.",
          _obj({"position_div": {"type": "number", "minimum": -40, "maximum": 40, "description": "Position of the trigger point from the screen centre in divisions (+ = waveform right)."},
                "position_us": {"type": "number", "description": "The same in microseconds (the time axis of the present time base)."},
                "position_samples": {"type": "integer", "minimum": -2000, "maximum": 2000, "description": "The same in samples (one sample = the sample period)."},
                "delay_us": {"type": "number", "description": "Minus the position: the time at the screen centre relative to the trigger point, in microseconds."},
                "zoom": {"type": "integer", "enum": [1, 2, 4, 8, 16, 32], "description": "Window of 3200 / zoom samples around the screen centre."},
                "center": {"type": "boolean", "description": "true: position 0 (the zoom stays)."}}),
          self.t_set_horizontal, _CFG)
        T("capture",
          "Acquire one or more records (4064 samples per channel, trigger at index 2022) and return a short summary: statistics "
          "in counts and volts, frequency, duty, rise/fall time, edge count and the first edges (time in ns re. trigger). Sample "
          "data only on request (raw), always bounded and compressed or decimated.",
          _obj({"records": {"type": "integer", "minimum": 1, "maximum": MAX_RECORDS, "description": f"Number of records (max {MAX_RECORDS}, max {MAX_RAW_RECORDS} with raw data)."},
                "raw": _RAW, "max_points": _MAXP, "max_edges": {"type": "integer", "minimum": 0, "maximum": 200, "description": "Edges listed per channel (default 16)."},
                "keep_spikes": {"type": "boolean", "description": "Keep single-sample front-end spikes (default false: removed)."},
                "timeout_ms": {"type": "integer", "minimum": 50, "maximum": 10000, "description": "Wait per record (default 3000)."}}),
          self.t_capture, _ACQ)
        T("measure",
          "Measure frequency, Vpp, RMS, mean, duty, rise/fall time, overshoot on a channel (or both) over one or more records. "
          "Values in counts (25 per division) and, where the V/div is set, in volts; the units are listed in the result.",
          _obj({"channel": {"type": ["integer", "string"], "enum": [1, 2, "both"], "description": "1, 2 or 'both' (default both)."},
                "records": {"type": "integer", "minimum": 1, "maximum": MAX_RECORDS},
                "new": _NEW}), self.t_measure, _ACQ)
        T("insights",
          "What is on the channels: analysis cards with a title, evidence lines, severity, confidence and a suggested action "
          "(timebase, trigger). Key facts and bus recognition from tools/analysis. Acquires a record unless new=false.",
          _obj({"new": _NEW, "max_cards": {"type": "integer", "minimum": 1, "maximum": 50}}), self.t_insights, _ACQ)
        T("decode",
          "Decode a bus from one record: uart, can, i2c, spi, dmx, ws2812, onewire, or 'auto' to rank all decoders. Single-line "
          "protocols use 'channel'; i2c and spi use both channels. Returns text, confidence, reasons and frames (bounded). "
          "One record rarely holds a whole message; look at 'partial'.",
          _obj({"protocol": {"type": "string", "enum": list(PROTOCOLS)}, "channel": _CH,
                "min_confidence": {"type": "number", "minimum": 0, "maximum": 1, "description": "Auto mode: drop results below this (default 0.3)."},
                "options": {"type": "object", "description": "Decoder options, e.g. {\"baud\": 115200}. Scalars only, at most 8.",
                            "additionalProperties": {"type": ["number", "string", "boolean"]}},
                "max_frames": {"type": "integer", "minimum": 0, "maximum": 200, "description": "Frames returned per result (default 40)."},
                "new": _NEW}), self.t_decode, _ACQ)
        T("find_edges",
          "List the threshold crossings of one channel with time (ns relative to the trigger point), direction and the intervals "
          "between them. Use it for pulse widths, bit timing and missing pulses.",
          _obj({"channel": _CH, "max_edges": {"type": "integer", "minimum": 1, "maximum": 1000, "description": "Default 100."}, "new": _NEW}),
          self.t_find_edges, _ACQ)
        T("search",
          "Acquire records until a condition matches or the budget is used. Conditions: 'glitch', 'runt', 'forced' (no trigger event), "
          "'bytes=TEXT' (text in a decoded stream), or '<metric><|><number>' with metric freq (Hz), vpp (counts), vmean, vrms, duty (0..1), "
          "edges, rise (ns), fall (ns), overshoot (%). Example: 'freq<900'. Blind time between records (about 10 ms on the device) is not searched.",
          _obj({"condition": {"type": "string", "maxLength": 80}, "channel": _CH,
                "max_records": {"type": "integer", "minimum": 1, "maximum": MAX_SEARCH_RECORDS, "description": "Default 100."},
                "max_time_s": {"type": "number", "minimum": 0.01, "maximum": MAX_SEARCH_SECONDS},
                "stop_after": {"type": "integer", "minimum": 1, "maximum": 10, "description": "Stop after this many hits (default 1)."}},
               ["condition"]), self.t_search, _ACQ)
        _EV = {"condition": {"type": "string", "enum": list(_events.CONDITIONS),
                             "description": "wider / narrower: a complete high pulse wider / narrower than width_ns. glitch: a pulse of at most width_ns that is at most a quarter as wide as its neighbours. "
                                            "runt: an excursion above 25 % of the swing whose peak stays below runt_pct percent. edges: more than edge_count edges in the record. "
                                            "level: the maximum reaches level_counts (>= 0) or the minimum reaches it (< 0); level_v works too. differs: deviation from the previous record of at least delta_counts."},
               "width_ns": {"type": "number", "minimum": 20, "maximum": 4e9, "description": "wider / narrower / glitch: width threshold in ns."},
               "runt_pct": {"type": "number", "minimum": 10, "maximum": 99, "description": "runt: the peak stays below this percentage of the swing."},
               "edge_count": {"type": "number", "minimum": 1, "maximum": 4000, "description": "edges: more than this many edges."},
               "level_counts": {"type": "number", "minimum": -127, "maximum": 127, "description": "level: counts; >= 0 the maximum reaches it, < 0 the minimum reaches it."},
               "level_v": {"type": "number", "description": "level: volts of the channel (converted with the volts per division of the scope)."},
               "delta_counts": {"type": "number", "minimum": 1, "maximum": 254, "description": "differs: counts of deviation from the previous record."},
               "channel": _CH,
               "holdoff_s": {"type": "number", "minimum": 0, "maximum": 3600, "description": "Software hold-off: events closer than this after a counted event are ignored (the hardware hold-off is not settable)."},
               "backend": {"type": "string", "enum": ["auto", "host", "device"], "description": "host: every record is fetched and tested here (dead time about 12 ms per record on the real scope). device: the firmware's own "
                                                                                                   "software trigger in the scope's loop (less dead time, needs the device service; leaves the scope stopped on the hit). auto: device on the real scope, host on the simulator."}}
        T("find_event",
          "SOFTWARE trigger with stop on match: take records until one contains the event, then return it (with the position of the event in the record, in ns relative to the trigger "
          "point, and its time on the scope clock). Use it for rare events the hardware trigger cannot describe: glitch, runt, wider / narrower pulses, edge count, level, change against "
          "the previous record, on CH1 or CH2. For a pulse width or timeout you can state exactly, set_trigger (pulse / overtime) is better: the FPGA watches continuously. "
          "The result ALWAYS states the dead time: between two records the scope is blind (about 12 ms on the real scope, more than 85 % of the time at fast timebases), so a rare event "
          "can be missed; stats.observed_fraction is the chance of seeing a single occurrence, stats.occurrences_for_90_percent how many occurrences you need. "
          "Budget: max_records records and timeout_s seconds of scope time. raw gives sample data of the first hit.",
          _obj({**_EV, "max_records": {"type": "integer", "minimum": 1, "maximum": MAX_EVENT_RECORDS, "description": "Records to look through (default 300)."},
                "timeout_s": {"type": "number", "minimum": 0.01, "maximum": MAX_EVENT_SECONDS, "description": "Seconds of scope time to look (default: no limit besides max_records)."},
                "stop": {"type": "boolean", "description": "true (default): stop at the first hit; false: collect up to max_hits."},
                "max_hits": {"type": "integer", "minimum": 1, "maximum": 20, "description": "Hit records to collect when stop is false (default 1)."},
                "raw": _RAW, "max_points": _MAXP},
               ["condition"]), self.t_find_event, _ACQ)
        T("count_events",
          "Count how often an event happens within duration_s seconds of scope time and report the rate and the intervals between events. With a software condition (as find_event) "
          "every record is tested; without condition the records of the HARDWARE trigger are counted (set_trigger pulse / overtime / edge with mode normal): each triggered record is "
          "one event and the scope is blind only for the read-out after it. Result: count, rate_per_s_seen, rate_per_s_estimate (+- rate_uncertainty_per_s), intervals_s, the "
          "events with time, and stats with the dead time (observed_fraction): events in the blind gaps are not counted, so the number is a lower bound unless the note says otherwise. "
          "Example: 'how often does the glitch happen': count_events(condition='glitch', width_ns=2000, duration_s=20).",
          _obj({**{k: v for k, v in _EV.items() if k != "condition"}, "condition": {**_EV["condition"], "description": "Software event (see find_event). Omit to count the hardware trigger."},
                "duration_s": {"type": "number", "minimum": 0.01, "maximum": MAX_EVENT_SECONDS, "description": "Seconds of scope time (default 10)."},
                "max_records": {"type": "integer", "minimum": 1, "maximum": MAX_EVENT_RECORDS, "description": "Record budget (default 2000)."},
                "max_events": {"type": "integer", "minimum": 1, "maximum": 500, "description": "Events listed in the answer (default 50); the count is always complete."}}),
          self.t_count_events, _ACQ)
        T("autoset",
          "Find a setting that shows the signal. mode 'timebase' (default): scan timebases, pick one with about 4 periods per record "
          "and set an automatic trigger level. mode 'detect': try several timebases, run all decoders and leave the scope on the best "
          "one (also reports what was recognised). Changes the timebase and trigger of the scope.",
          _obj({"mode": {"type": "string", "enum": ["timebase", "detect"]}, "channel": _CH,
                "apply": {"type": "boolean", "description": "detect only: leave the found setting applied (default true)."}}),
          self.t_autoset, _CFG)
        T("signal_integrity",
          "READ ONLY. Signal integrity of both channels as the scope measured it on calm records: rise and fall time separately (each averaged over N edges of many records, with "
          "uncertainty; 'unresolved' = an upper bound), asymmetry of the edges, overshoot and undershoot (percent and volts), ringing (amplitude, frequency, damping), settling, noise "
          "(rms, pk-pk, SNR), jitter, duty, levels, droop, plateau glitches (delay after the edge, how many records of how many), clipping, crosstalk and mains hum, each with a grade "
          "good / ok / poor against a threshold table. Needs the device; the simulator has no such measurement. Does not change anything.",
          _obj(), self.t_signal_integrity, _RO)
        T("screenshot",
          "Experimental. The picture of the scope's screen as a PNG image (800 x 480): the menus, cards and overlays the user sees plus the traces, as SAVE TO USB composes it "
          "(no cursors, references or persistence layers). Read-only, does not wake the screen and never reads /dev/fb0; costs one pass over the screen buffer on the scope. "
          "On the simulator the picture is a plain grid with the last record. Needs the firmware otd with command 0x66 (an older one answers 'cannot give a picture').",
          _obj(), self.t_screenshot, _RO)
        T("vertical_state",
          "READ ONLY. The vertical front end of both channels: range (V/div as shown, range at the input, probe factor), coupling, 20 MHz bandwidth limit, "
          "position, channel on / off, invert; the relay change count and the REMAINING relay quota (40 per 10 minutes), whether the gate of the analog writer is open "
          "(and why not), and the session's change budget. Call it before set_vertical. Does not change or acquire anything.",
          _obj(), self.t_vertical_state, _RO)
        T("set_vertical",
          "Change ONE vertical setting of one channel through the guarded firmware paths (the same as the knobs): exactly one of vdiv_v, coupling, bw_limit_20mhz, "
          "position_div, enabled, probe_factor, invert per call. Relays switch for range changes across 200 mV/div at the input, coupling and bandwidth: the quota is 40 "
          "changes per 10 minutes and a session allows a limited number of changes. Waits for the relays, reads the state back and returns it. Needs confirm=true. "
          "The gate is never opened by this tool: if it is closed the call fails with kind gate_closed and a human has to act. Keep unknown signals away from the input: "
          "check vertical_state first, change one thing at a time.",
          _obj({"channel": _CH, "confirm": {"type": "boolean", "enum": [True], "description": "Must be true: you have read vertical_state and want this hardware change."},
                "vdiv_v": {"type": "number", "minimum": 0.002, "maximum": 500, "description": "Volts per division as shown on the scope (input range x probe factor), a 1-2-5 value, e.g. 0.5 for the 50 mV range with a 10x probe."},
                "coupling": {"type": "string", "enum": ["dc", "ac", "gnd"], "description": "gnd and dc are only reached through ac (two relay changes)."},
                "bw_limit_20mhz": {"type": "boolean", "description": "true: 20 MHz bandwidth limit on."},
                "position_div": {"type": "number", "minimum": -4, "maximum": 4, "description": "Vertical position in divisions, + up (the visible grid is +-4)."},
                "enabled": {"type": "boolean", "description": "Show the channel's trace (software only)."},
                "probe_factor": {"type": "integer", "enum": [1, 10, 100], "description": "What the scope assumes your probe divides by; scales every volt value (software only)."},
                "invert": {"type": "boolean", "description": "Invert the channel's view (software only)."},
                "allow_sensitive": {"type": "boolean", "description": "Allow the ranges below 20 mV/div at the input (2, 5, 10 mV): default false."},
                "max_relay_changes": {"type": "integer", "minimum": 0, "maximum": 4, "description": "Refuse when the change needs more relay changes than this (default 2)."}},
               ["channel", "confirm"]), self.t_set_vertical, _VERT)
        T("autorange",
          "Choose V/div of one channel automatically so that the signal fills 60 to 80 % of the grid without clipping. Measures, then changes the range at most "
          "max_changes times (default 4), stops cleanly at the relay limit, the session limit or the end of the usable ranges, and returns the protocol of every step. "
          "Touches only the range; needs confirm=true. Never changes coupling, position or the gate.",
          _obj({"channel": _CH, "confirm": {"type": "boolean", "enum": [True], "description": "Must be true."},
                "max_changes": {"type": "integer", "minimum": 1, "maximum": 8, "description": "Largest number of range changes (default 4)."},
                "fill_min_pct": {"type": "number", "minimum": 30, "maximum": 70, "description": "Lower end of the wanted fill of the grid height (default 60)."},
                "fill_max_pct": {"type": "number", "minimum": 50, "maximum": 90, "description": "Upper end (default 80)."},
                "allow_sensitive": {"type": "boolean", "description": "Allow ranges below 20 mV/div at the input (default false)."},
                "use_last_record": {"type": "boolean", "description": "Start from the last record when it was taken with the present settings (default true)."},
                "max_relay_changes": {"type": "integer", "minimum": 0, "maximum": 4, "description": "Refuse a step that needs more relay changes (default 2)."}},
               ["channel", "confirm"]), self.t_autorange, _VERT)
        T("restore_vertical",
          "Bring the vertical settings of both channels back to a snapshot the server took itself: 'session_start' (before the first change of this session) or "
          "'before_last_change'. Checks the relay quota for all changes first and changes nothing when it would not suffice. Needs confirm=true.",
          _obj({"confirm": {"type": "boolean", "enum": [True], "description": "Must be true."},
                "to": {"type": "string", "enum": ["session_start", "before_last_change"], "description": "Default session_start."}}, ["confirm"]),
          self.t_restore_vertical, _VERT)
        T("read_log",
          "Read logs. source 'server' (default): the audit trail of this server's tool calls (what changed the scope and when). "
          "source 'device': the measurement log of the scope (read only, newest rows last); not available on the simulator.",
          _obj({"source": {"type": "string", "enum": ["server", "device"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "Newest N entries (default 50)."}}),
          self.t_read_log, _RO)
        if self.sim:
            T("sim_set_source",
              "Simulator only: switch the simulated signal source (sine, square, uart, can, ...) or change its options "
              "(for example {\"freq\": 2000}). Not available on the real scope.",
              _obj({"source": {"type": "string", "enum": sorted(SOURCES)},
                    "options": {"type": "object", "additionalProperties": {"type": ["number", "string", "boolean"]}}}),
              self.t_sim_set_source, _CFG)

    @staticmethod
    def _error(id_, code, message, data=None):
        e = {"code": code, "message": message}
        if data is not None:
            e["data"] = data
        return {"jsonrpc": "2.0", "id": id_, "error": e}

    def handle_line(self, line):
        """One input line (str or bytes) -> output line (str) or None (nothing to answer)."""
        raw = line if isinstance(line, (bytes, bytearray)) else line.encode("utf-8", "replace")
        if len(raw) > self.max_request_bytes:
            return json.dumps(self._error(None, -32600, f"request too large ({len(raw)} bytes, limit {self.max_request_bytes})"))
        if not raw.strip():
            return None
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            return json.dumps(self._error(None, -32700, f"parse error: {e}"))
        if isinstance(msg, list):                       # JSON-RPC batch
            if not msg:
                return json.dumps(self._error(None, -32600, "empty batch"))
            if len(msg) > 20:
                return json.dumps(self._error(None, -32600, "batch too large (limit 20)"))
            out = [r for r in (self._handle_message(m) for m in msg) if r is not None]
            return json.dumps(out) if out else None
        r = self._handle_message(msg)
        return json.dumps(r, separators=(",", ":")) if r is not None else None

    def _handle_message(self, msg):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            if isinstance(msg, dict) and ("result" in msg or "error" in msg):
                return None                              # a response from the client: nothing to do
            return self._error(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request (need jsonrpc 2.0 and a method)")
        has_id = "id" in msg
        id_ = msg.get("id")
        if has_id and (isinstance(id_, bool) or not isinstance(id_, (str, int))):
            return self._error(None, -32600, "invalid request: id must be a string or an integer")
        method, params = msg["method"], msg.get("params") or {}
        if not isinstance(params, dict):
            return self._error(id_, -32602, "params must be an object") if has_id else None
        try:
            result = self._dispatch(method, params, has_id)
        except _RpcError as e:
            return self._error(id_, e.code, e.message, e.data) if has_id else None
        except Exception as e:                           # never let a bug kill the server
            print(f"opentrace mcp: internal error in {method}: {type(e).__name__}: {e}", file=sys.stderr)
            return self._error(id_, -32603, f"internal error: {type(e).__name__}: {e}") if has_id else None
        if not has_id:
            return None
        return {"jsonrpc": "2.0", "id": id_, "result": result}

    def _dispatch(self, method, params, has_id):
        if method == "initialize":
            want = params.get("protocolVersion")
            self.protocol = want if want in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            self.initialized = True
            return {"protocolVersion": self.protocol,
                    "capabilities": {"tools": {"listChanged": False}, "resources": {"subscribe": False, "listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    "instructions": ("Oscilloscope tools (2 channels, 8 bit, 4064 samples per record). Call describe first, then "
                                     "explain_state. Values are in ADC counts (25 per division) unless a name ends in _v, _hz, _ns, _s. "
                                     "Statistics before samples: ask for raw data only when the summary is not enough. The vertical front end (V/div, coupling, "
                                     "bandwidth, position) is read with vertical_state and changed with set_vertical / autorange / restore_vertical: relays switch, "
                                     "the quota is limited (vertical_state.relay.remaining), every change needs confirm=true, one at a time.")}
        if method == "ping":
            return {}
        if method.startswith("notifications/"):
            return None
        if not self.initialized:
            raise _RpcError(-32002, "server not initialized: send 'initialize' first")
        if method == "tools/list":
            return {"tools": [t["def"] for t in self._tools.values()]}
        if method == "tools/call":
            return self._call_tool(params)
        if method == "resources/list":
            return {"resources": [
                {"uri": "opentrace://state", "name": "state", "description": "Current setup and explanation (same as the explain_state tool)", "mimeType": "application/json"},
                {"uri": "opentrace://capabilities", "name": "capabilities", "description": "Limits and options of the scope and server (same as the describe tool)", "mimeType": "application/json"}]}
        if method == "resources/templates/list":
            return {"resourceTemplates": []}
        if method == "resources/read":
            uri = params.get("uri")
            fn = {"opentrace://state": self.t_explain_state, "opentrace://capabilities": self.t_describe}.get(uri)
            if fn is None:
                raise _RpcError(-32002, f"resource not found: {uri!r}", {"uri": uri})
            return {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(to_jsonable(fn({})), separators=(",", ":"))}]}
        raise _RpcError(-32601, f"method not found: {method}")

    def _call_tool(self, params):
        name = params.get("name")
        if not isinstance(name, str):
            raise _RpcError(-32602, "tools/call needs a string 'name'")
        tool = self._tools.get(name)
        if tool is None:
            raise _RpcError(-32602, f"unknown tool {name!r}", {"known": sorted(self._tools)})
        args = params.get("arguments")
        args = {} if args is None else args
        t0 = time.monotonic()
        self._audit = None
        self._audit_event = None
        self._changed = False
        try:
            if not isinstance(args, dict):
                raise ToolError("arguments must be an object")
            err = validate(args, tool["def"]["inputSchema"])
            if err:
                raise ToolError(err, "see the tool's inputSchema (tools/list)")
            self._rate_check()
            self._tool_interval_check(name)
            data = tool["fn"](args)
            image = None
            if isinstance(data, _Image):
                image, data = data.png, data.meta
            text = json.dumps(to_jsonable(data), separators=(",", ":"))
            if len(text) > self.max_result_chars:
                raise ToolError(f"result too large ({len(text)} characters, limit {self.max_result_chars})",
                                "ask for less: fewer records, raw='none', a smaller max_points, or a smaller max_edges / max_frames")
            ok = True
        except Exception as e:
            ok = False
            fail = self._failure(e)
            text = json.dumps(fail, separators=(",", ":"))
            if name in _VERTICAL_TOOLS:
                self._audit = {"refused": fail.get("kind"), "error": fail.get("error")[:160]}
        self.n_calls += 1
        self.calls.append({"n": self.n_calls, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": name,
                           "arguments": _short(args), "ok": ok, "ms": round((time.monotonic() - t0) * 1e3, 1),
                           "changes_setup": bool(ok and tool["def"]["annotations"]["readOnlyHint"] is False and (name in _SETUP_TOOLS or self._changed)),
                           **({"vertical": self._audit} if self._audit else {}), **({"event": self._audit_event} if self._audit_event else {})})
        content = [{"type": "text", "text": text}]
        if ok and image is not None:
            content.append({"type": "image", "data": base64.b64encode(image).decode("ascii"), "mimeType": "image/png"})
        return {"content": content, "isError": not ok}

    def _rate_check(self):
        if not self.rate_per_s:
            return
        now = time.monotonic()
        while self._stamps and now - self._stamps[0] > 1.0:
            self._stamps.popleft()
        if len(self._stamps) >= self.rate_per_s:
            wait = max(1.0 - (now - self._stamps[0]), 0.0)
            raise ToolError(f"rate limit: more than {self.rate_per_s} tool calls per second",
                            f"wait about {int(wait * 1000) + 1} ms and combine requests (capture with records, measure both channels)",
                            "rate_limited")
        self._stamps.append(now)

    def _tool_interval_check(self, name):
        gap = self.tool_min_interval_s.get(name, 0)
        if not gap:
            return
        now = time.monotonic()
        last = self._tool_last.get(name)
        if last is not None and now - last < gap:
            raise ToolError(f"rate limit: {name} may be called at most once every {gap:g} s", f"wait about {int((gap - (now - last)) * 1000) + 1} ms", "rate_limited")
        self._tool_last[name] = now

    @staticmethod
    def _failure(e):
        if isinstance(e, VerticalError):
            out = {"error": str(e), "kind": e.kind, "hint": e.hint or _VERTICAL_HINTS.get(e.kind, "nothing was changed by this call; read vertical_state")}
            st = getattr(e, "state", None)
            if isinstance(st, dict) and "relay" in st:
                out["relay"] = st["relay"]
            return out
        if isinstance(e, ToolError):
            return {"error": str(e), "kind": e.kind, "hint": e.hint or "check the parameters"}
        if isinstance(e, TriggerError):
            return {"error": str(e), "kind": e.kind, "hint": e.hint or "describe() lists the trigger types, their limits and the software events"}
        if isinstance(e, HorizontalError):
            return {"error": str(e), "kind": "invalid_parameters", "hint": e.hint or "get_horizontal_position lists the limits at the present zoom"}
        if isinstance(e, HorizontalUnsupported):
            return {"error": str(e), "kind": "not_supported", "hint": e.hint or "the horizontal position needs the device service otd; update otd on the scope"}
        if isinstance(e, EventParamError):
            return {"error": str(e), "kind": "invalid_parameters", "hint": "describe() lists the event conditions and their parameters (names carry the unit)"}
        if isinstance(e, AcquisitionTimeout):
            return {"error": str(e), "kind": "no_record",
                    "hint": "no trigger event within the timeout: set_trigger mode 'auto', lower or auto the level, flip the slope, or check that the signal is connected and the timebase fits"}
        if isinstance(e, AnalysisMissing):
            return {"error": str(e), "kind": "analysis_missing", "hint": "tools/analysis is not importable; capture, measure, find_edges and search (except bytes=) still work"}
        if isinstance(e, TransportError):
            return {"error": str(e), "kind": "transport", "hint": "the scope or simulator refused this; on the simulator some device-only functions do not exist"}
        if isinstance(e, (ValueError, TypeError, KeyError)):
            return {"error": f"{type(e).__name__}: {e}", "kind": "invalid_parameters", "hint": "check the parameter values against describe() and the tool's inputSchema"}
        if isinstance(e, (IOError, OSError)):
            return {"error": f"{type(e).__name__}: {e}", "kind": "device", "hint": "check the USB link and that the scope firmware service is running; nothing was changed by this call"}
        print(f"opentrace mcp: tool failed: {type(e).__name__}: {e}", file=sys.stderr)
        return {"error": f"{type(e).__name__}: {e}", "kind": "internal", "hint": "unexpected failure; the server is still running, try describe() or explain_state()"}

    def _record(self, new=True, raw=False, timeout_ms=3000):
        sc = self.scope
        if new:
            return sc.grab(raw=raw, timeout_ms=timeout_ms)
        if sc.last is None:
            raise ToolError("there is no record yet", "call capture first, or leave new=true")
        return sc.last

    def t_describe(self, a):
        sc = self.scope
        vsum = self._vertical_summary()                 # reads the scope once: the volt scale below is the real one
        tbs = [{"index": i, "time_per_div_s": _tb.time_per_div_s(i), "sample_period_ns": float(_tb.sample_period_ns(i)),
                "record_s": _tb.sample_period_ns(i) * NSAMP * 1e-9, "verified": i <= _tb.TB_RT_MAX,
                "mode": "real time" if i <= _tb.TB_RT_MAX else "scan/roll (untested)"} for i in range(_tb.TB_MIN, _tb.TB_MAX + 1)]
        d = {"device": "Hantek DSO5072P with OpenTrace firmware (otd)", "source": "simulator" if self.sim else "real scope",
             "channels": 2, "resolution_bits": 8, "adc_range_counts": [-128, 127], "counts_per_division": _tb.COUNTS_PER_DIV,
             "record_samples": NSAMP, "trigger_index": _tb.TRIGGER_INDEX, "pre_trigger_fraction": round(_tb.TRIGGER_INDEX / NSAMP, 3),
             "timebases": tbs,
             "trigger": {"hardware": {
                             "source": "CH1 only (no CH2 / external source in the hardware)", "types": ["edge", "pulse", "overtime"], "type_alias": {"timeout": "overtime"}, "modes": ["auto", "normal"],
                             "edge": {"slope": ["rise", "fall"], "sensitivity": ["high", "mid", "low"]},
                             "level": "level_counts: ADC counts -128..127 (25 per division); level_v: volts of CH1 (real range x probe, see volts); level 'auto'",
                             "pulse": {"when": ["=", "!=", ">", "<"], "width_ns": [_tb.TIME_MIN_NS, _tb.TIME_MAX_NS], "width_step_ns": 10, "polarity": ["pos", "neg"],
                                       "note": "'=' matches 95..105 % of the width; pos judges high pulses, neg low pulses"},
                             "overtime": {"width_ns": [_tb.TIME_MIN_NS, _tb.TIME_MAX_NS], "polarity": ["pos", "neg"], "note": "fires when the signal has stayed high (pos) / low (neg) longer than the width"},
                             "holdoff": "set_trigger holdoff_ms / holdoff_ns: 100 ns .. 10 s in steps of 10 ns (default 500 ns, Experimental; not measured on a real burst signal)",
                             "not_available": ["trigger coupling / HF / LF reject", "noise rejection", "source other than CH1", "slope / video / alternate / serial triggers",
                                               "glitch and runt as HARDWARE triggers (they exist as software events)"],
                             "trigger_point": "sample 2022 of 4064 in the record; set_horizontal_position moves the window the screen shows (display only, Experimental), there is no true trigger delay",
                             "dead_time": "after every record the scope is blind for the read-out and re-arm (about 12 ms per record over the link); the hardware trigger watches the rest of the time at full sample rate"},
                         "software_events": {
                             "tools": ["find_event (stop on match)", "count_events (count, rate, intervals)"], "channels": [1, 2],
                             "conditions": _events.describe_conditions(),
                             "dead_time": "every record is tested after it was taken; the scope is blind between records: at the fast timebases only about 10 % of the time is observed. "
                                          "Every result carries stats.observed_fraction / dead_time_fraction and occurrences_for_90_percent",
                             "holdoff": "holdoff_s ignores events closer than that after a counted one (software, not the FPGA hold-off set with set_trigger holdoff_ms)",
                             "backends": {"host": "the PC fetches and tests every record", "device": "the firmware's software trigger in the scope's loop (history live mode): less dead time; leaves the scope stopped on the hit"}}},
             "volts": {"vdiv": list(sc.vdiv), **{("vdiv_" + k if k == "source" else k): v for k, v in sc.vdiv_info().items() if k != "vdiv_v"},
                       "note": "Volts are (counts - position) / 25 * V-per-division. With a readable scope the real range and probe factor are used (vertical_state); set_timebase vdiv is only a fallback."},
             "vertical": vsum,
             "decode_protocols": list(PROTOCOLS),
             "search_conditions": ["glitch", "runt", "forced", "bytes=TEXT", "freq<N", "freq>N", "vpp<N", "vmean>N", "vrms>N", "duty<F", "edges>N", "rise>NS", "fall>NS", "overshoot>PCT"],
             "raw_modes": ["none", "decimated", "minmax", "edges", "lossless_b64"],
             "tools": sorted(self._tools),
             "limits": {"request_bytes": self.max_request_bytes, "result_chars": self.max_result_chars, "records_per_call": MAX_RECORDS,
                        "records_per_call_with_raw": MAX_RAW_RECORDS, "points_per_channel": MAX_POINTS, "search_records": MAX_SEARCH_RECORDS,
                        "search_seconds": MAX_SEARCH_SECONDS, "tool_calls_per_second": self.rate_per_s or "unlimited",
                        "vertical_changes_per_session": self.max_vertical_changes, "tool_min_interval_s": {k: v for k, v in self.tool_min_interval_s.items() if v}},
             "hints": [
                 "Start with explain_state, then capture (summary) and insights; ask for raw samples only if the summary is not enough.",
                 "A record covers 4064 samples: 2..5 periods of a periodic signal or about 8 samples per bit of a bus fit best. autoset finds a timebase.",
                 "Between records the scope is blind (about 10 ms on the device): search and watch-like tools can miss rare events.",
                 "Amplitude values are counts; names ending in _v are volts, computed with vdiv_v / probe shown next to them (the real range when the scope can be read; check vdiv_source).",
                 "The hardware trigger is on CH1. A signal on CH2 only is seen but cannot trigger; software events (find_event, count_events) can look at CH2.",
                 "Rare events: first describe them for the hardware trigger (set_trigger type pulse or overtime/timeout with mode normal, then capture / count_events without condition): the FPGA watches continuously. "
                 "A glitch, runt, edge count, level or change that the hardware trigger cannot describe: find_event (stop on match) or count_events; read stats.dead_time_fraction and note, never claim 'no such event' from a short, mostly blind search.",
                 "Timebases above 22 and the pulse / overtime triggers beyond the tested cases (see docs/manual/06-trigger.md) are not verified on the device.",
                 "This server never writes registers, files or firmware. It sets timebase and trigger, and (set_vertical, autorange, restore_vertical) the vertical front end through the guarded firmware paths: never the gate, never a cold start.",
                 "Vertical changes switch relays (quota 40 per 10 minutes, see vertical_state.relay.remaining) and need confirm=true; read vertical_state first, change one thing at a time."]}
        if self.sim:
            d["simulator_sources"] = {n: {k: v for k, v in c().describe().items() if k != "source"} for n, c in sorted(SOURCES.items())}
        return d

    def t_screenshot(self, a):
        shot = self.scope.screen(rle=True)
        return _Image(shot.png(), {"width": 800, "height": 480, "experimental": True, **shot.info})

    def t_explain_state(self, a):
        sc = self.scope
        info = sc.info()
        tb = sc.timebase
        lines, num = [], {}
        st = info["settings"]
        num["settings"] = st
        if tb is not None:
            lines.append(f"Set on the {'scope' if st['read_from'] == 'scope' else 'script'}: {st['time_per_div_s']:g} s/div, "
                         + ", ".join(f"{c.upper()} {v['volts_per_div']:g} V/div (0 V at {v['zero_position_div']:+g} div)" for c, v in st["channels"].items())
                         + ".")
        lines.extend("WARNING: " + w for w in st["warnings"])
        lines.append(f"Source: {'simulator (' + str(info['transport'].get('source', {}).get('source')) + ')' if self.sim else 'real scope'}.")
        if tb is None:
            lines.append("No setup has been sent yet: the first capture uses the default timebase 14 and the current trigger. Call set_timebase / set_trigger or autoset.")
        else:
            p = sc.period_ns
            num["timebase"] = {"index": tb, "sample_period_ns": p, "record_ns": p * NSAMP, "time_per_div_s": _tb.time_per_div_s(tb)}
            lines.append(f"Timebase {tb}: {p:g} ns per sample, {_fmt_time(p * NSAMP * 1e-9)} per record of {NSAMP} samples, {_fmt_time(_tb.time_per_div_s(tb))} per division."
                         + ("" if tb <= _tb.TB_RT_MAX else " This index is not verified on the device."))
        trig = sc._trig_info()
        lvl = sc.level
        num["trigger"] = {"source": "CH1", "slope": "fall" if sc.slope else "rise", "mode": "auto" if sc.auto else "normal",
                          "level_counts": lvl, "level_v": None if lvl is None else (lvl - sc.vzero[0]) / _tb.COUNTS_PER_DIV * sc.vdiv[0], **trig}
        if trig["type"] == "edge":
            what = f"a {'falling' if sc.slope else 'rising'} edge on CH1"
        elif trig["type"] == "pulse":
            what = f"a {'high' if trig['polarity'] == 'pos' else 'low'} pulse on CH1 with width {trig['when']} {trig['width_ns']} ns"
        else:
            what = f"CH1 staying {'low' if trig['polarity'] == 'neg' else 'high'} for more than {trig['width_ns']} ns"
        lines.append(f"Trigger: waits for {what}"
                     + (f" crossing {lvl:g} counts ({num['trigger']['level_v']:g} V at {sc.vdiv[0]:g} V/div)." if lvl is not None else " at the level the scope already has (not set by this session).")
                     + (" Mode auto: if nothing happens for about 50 ms the scope records anyway and marks the record 'not triggered'." if sc.auto
                        else " Mode normal: a capture waits for a real event and times out without one."))
        num["vdiv"] = list(sc.vdiv)
        num["volts"] = sc.vdiv_info()
        vs = self._vertical_summary()
        num["vertical"] = vs
        if vs.get("available"):
            for k, c in vs["channels"].items():
                lines.append(f"{k.upper()}: {c['vdiv_v']:g} V/div (range {c['input_vdiv_v'] * 1e3:g} mV at the input x probe {c['probe']}x), {c['coupling'].upper()}, "
                             f"bandwidth limit {'20 MHz' if c['bw_limit_20mhz'] else 'off'}, position {c['position_div']:+g} div, {'on' if c['enabled'] else 'OFF'}"
                             + ("" if c["range_known"] else " (range not verified: front end not armed)") + ".")
            lines.append(f"Relay quota: {vs['relay']['remaining']} of {vs['relay']['limit']} changes left in 10 minutes. Vertical writes: "
                         + ("allowed." if vs["gate_writable"] else f"NOT possible ({vs['gate_reason']})."))
        else:
            lines.append(f"Vertical state not readable: {vs['reason']}")
        if sc.vdiv_source != "device":
            lines.append("Volts: " + sc.vdiv_note + ".")
        num["stats"] = info["stats"]
        r = sc.last
        if r is None:
            lines.append("No record acquired yet in this session.")
        else:
            notes = []
            if not r.triggered:
                notes.append("the last record was forced by the auto trigger (no trigger event): do not trust its timing relative to the signal")
            for ch in (1, 2):
                x = r.ch1 if ch == 1 else r.ch2
                if x is None:
                    continue
                if int(x.min()) <= -127 or int(x.max()) >= 127:
                    notes.append(f"CH{ch} reaches the ADC limit: the signal is clipped, amplitude and rise time are too small")
                elif int(x.max()) - int(x.min()) < 8:
                    notes.append(f"CH{ch} swing is only {int(x.max()) - int(x.min())} counts: noise dominates, measurements are unreliable")
            m = ms.measure(r.channel(1), r.period_ns, r.vdiv[0], zero=r.zero_of(1))
            if m.get("freq_hz") is None:
                notes.append("CH1 frequency could not be determined (fewer than 2 regular periods in the record, or not periodic): try a slower timebase")
            num["last_record"] = {**_record_head(r), "ch1_freq_hz": m.get("freq_hz"), "ch1_vpp_counts": m.get("vpp"), "ch1_kind": m.get("kind_hint")}
            lines.append(f"Last record #{r.index}: {'triggered' if r.triggered else 'forced'}, CH1 {m.get('vpp')} counts peak to peak"
                         + (f", {m['freq_hz']:.6g} Hz" if m.get("freq_hz") else "") + (f", looks like {m['kind_hint']}" if m.get("kind_hint") else "") + ".")
            lines += [f"Caution: {n}." for n in notes]
            num["cautions"] = notes
        st = info["stats"]
        if st["timeouts"] or st["forced"]:
            lines.append(f"Session: {st['records']} records, {st['forced']} forced, {st['timeouts']} timeouts.")
        lines.append(f"Server: {self.n_calls} tool calls so far (read_log shows them).")
        return {"summary": " ".join(lines), "lines": lines, "numbers": num, "analysis_available": info["analysis"],
                "units": {"level_counts": "counts (25 per division)", "level_v": "V", "sample_period_ns": "ns", "record_ns": "ns", "time_per_div_s": "s"}}

    def t_set_timebase(self, a):
        sc = self.scope
        tb = a["timebase"]
        if isinstance(tb, str):
            if tb != "auto":
                raise ToolError(f"timebase must be an integer {_tb.TB_MIN}..{_tb.TB_MAX} or 'auto', got {tb!r}")
        else:
            if float(tb) != int(tb):
                raise ToolError("timebase must be an integer index")
            tb = int(tb)
            if not _tb.TB_MIN <= tb <= _tb.TB_MAX:
                raise ToolError(f"timebase {tb} is outside {_tb.TB_MIN}..{_tb.TB_MAX}", "describe() lists the timebase table")
        res = sc.configure(timebase=tb, vdiv=a.get("vdiv"))
        res["vdiv"] = list(sc.vdiv)
        if res["timebase"] > _tb.TB_RT_MAX:
            res["warning"] = f"timebase {res['timebase']} is above {_tb.TB_RT_MAX}: written but not verified on the device"
        res["units"] = {"sample_period_ns": "ns", "record_ns": "ns", "level": "counts"}
        return res

    def t_set_trigger(self, a):
        if not a:
            raise ToolError("no trigger parameter given", "pass at least one of type, slope, mode, level, level_counts, level_v, sensitivity, when, width_ns, polarity")
        lsel = [k for k in ("level", "level_counts", "level_v") if k in a]
        if len(lsel) > 1:
            raise ToolError("give either level or level_v, not both" if set(lsel) == {"level", "level_v"} else f"give only one of {lsel}")
        for k in ("level", "level_counts"):
            lv = a.get(k)
            if isinstance(lv, str) and lv != "auto":
                raise ToolError("level must be a number of counts or 'auto'")
            if isinstance(lv, (int, float)) and not -128 <= lv <= 127:
                raise ToolError("level must be within -128..127 counts", "25 counts are one division; use level_v for volts")
        kw = dict(a)
        res = self.scope.set_trigger(**kw)
        res = dict(res)
        res["level"] = res.get("level_counts")
        res.setdefault("slope", "fall" if self.scope.slope else "rise")
        res["vdiv"] = list(self.scope.vdiv)
        res["units"] = {**res.get("units", {}), "level": "counts", "width_ns": "ns", "sample_period_ns": "ns", "record_ns": "ns"}
        return res

    def t_get_horizontal(self, a):
        return self.scope.horizontal_info()

    def t_set_horizontal(self, a):
        kw = {k: a[k] for k in ("position_div", "position_samples", "zoom", "center") if k in a}
        if "position_us" in a:
            kw["position_s"] = a["position_us"] * 1e-6
        if "delay_us" in a:
            kw["delay_s"] = a["delay_us"] * 1e-6
        if not kw:
            raise ToolError("no horizontal parameter given", "pass one of position_div, position_us, position_samples, delay_us, and/or zoom, or center=true; get_horizontal_position reads the state")
        return self.scope.set_horizontal_position(**kw)

    def _event_args(self, a):
        cond = a.get("condition")
        params = {k: a[k] for k in _events.PARAM_NAMES if k in a}
        return cond, params

    def _event_audit(self, res, a):
        self._audit_event = {"condition": a.get("condition", "hardware trigger"), "matched": res.matched, "records": res.stats.get("records_checked"),
                             "backend": res.stats.get("backend")}
        if res.stats.get("backend") == "device":
            self._changed = True                         # the firmware's software trigger was armed and the scope may have been stopped

    def _event_json(self, res, a, samples="none", max_events=50):
        d = res.to_dict("none", max_events)
        for h in d["hits"]:
            r = h.get("record") or {}
            h["record"] = {k: v for k, v in r.items() if k in ("index", "timebase", "period_ns", "triggered", "timestamp_s")}
        for h, hh in zip(d["hits"][:1], res.hits[:1]):
            rec = hh.get("record")
            if rec is not None and samples != "none":
                h["record"]["samples"] = {f"ch{c}": _samples(rec, c, samples, a.get("max_points", 256)) for c in (1, 2) if (rec.ch1 if c == 1 else rec.ch2) is not None}
        d["units"] = {"time_s": "s (scope clock)", "time_ns": "ns relative to the trigger point of the record", "width_ns": "ns", "elapsed_s": "s", "samples": "ADC counts, 25 per division"}
        return d

    def t_find_event(self, a):
        cond, params = self._event_args(a)
        stop = a.get("stop", True)
        res = self.scope.arm_event_trigger(cond, params, max_records=a.get("max_records", 300), timeout_s=a.get("timeout_s"), stop=stop,
                                           channel=a.get("channel", 1), max_hits=a.get("max_hits", 1), holdoff_s=a.get("holdoff_s", 0.0),
                                           backend=a.get("backend", "auto"))
        self._event_audit(res, a)
        d = self._event_json(res, a, a.get("raw", "none"))
        d["found"] = len(res.hits)
        if not res.matched:
            d["hint"] = ("not found: the scope is blind between records (see stats.dead_time_fraction). Look longer (max_records / timeout_s), use a slower timebase so a record covers more time, "
                         "or describe the event for the hardware trigger (set_trigger pulse / overtime) which has almost no dead time")
        return d

    def t_count_events(self, a):
        cond, params = self._event_args(a)
        res = self.scope.count_events(cond, params, duration_s=a.get("duration_s", 10.0), max_records=a.get("max_records", 2000), channel=a.get("channel", 1),
                                      holdoff_s=a.get("holdoff_s", 0.0), backend=a.get("backend", "auto"))
        self._event_audit(res, {**a, "condition": cond or "hardware trigger"})
        d = self._event_json(res, a, "none", a.get("max_events", 50))
        for h in d["hits"]:
            h.pop("record", None)
        d["hits"] = d["hits"][:a.get("max_events", 50)]
        return d

    def t_capture(self, a):
        raw = a.get("raw", "none")
        n = a.get("records", 1)
        if raw != "none" and n > MAX_RAW_RECORDS:
            raise ToolError(f"raw data is limited to {MAX_RAW_RECORDS} records per call", "use raw='none' for statistics of many records, or call again")
        recs = self.scope.capture(n, raw=bool(a.get("keep_spikes", False)), timeout_ms=a.get("timeout_ms", 3000))
        mp = a.get("max_points", 256)
        out = {"records": [_record_summary(self.scope, r, raw, mp, a.get("max_edges", 16)) for r in recs]}
        out["count"] = len(recs)
        if raw != "none":
            out["note"] = "samples are ADC counts; volts = (count - zero_counts) * volts_per_count (both in the record), time_s = (i - trigger_index) * period_ns * 1e-9"
        return out

    def t_measure(self, a):
        ch = a.get("channel", "both")
        n = a.get("records", 1)
        recs = self.scope.capture(n) if a.get("new", True) else [self._record(False)]
        res = []
        for r in recs:
            m = {}
            for c in ((1, 2) if ch == "both" else (ch,)):
                x = r.ch1 if c == 1 else r.ch2
                if x is not None:
                    m[f"ch{c}"] = _clean_measure(ms.measure(x, r.period_ns, r.vdiv[c - 1], zero=r.zero_of(c)))
                    m[f"ch{c}"]["vdiv_v"], m[f"ch{c}"]["probe"] = r.vdiv[c - 1], (r.probe[c - 1] if r.probe else None)
            res.append({"record": _record_head(r), **m})
        return {"measurements": res, "units": UNITS,
                "note": "vpp, vmean, vrms ... are counts (25 per division); *_v values use vdiv; freq_hz / duty are None when the record holds fewer than 2 regular periods"}

    def t_insights(self, a):
        r = self._record(a.get("new", True), raw=True)
        cards = self.scope.insights(r)
        out = []
        for c in cards[: a.get("max_cards", 20)]:
            out.append({"id": c.get("id"), "title": c.get("title"), "severity": c.get("severity"), "confidence": c.get("confidence"),
                        "source": c.get("source"), "lines": c.get("lines"), "action": c.get("action"), "data": c.get("data")})
        return {"record": _record_head(r), "cards": out, "total_cards": len(cards)}

    def t_decode(self, a):
        proto = a.get("protocol", "auto")
        opts = a.get("options") or {}
        if len(opts) > 8:
            raise ToolError("at most 8 decoder options")
        r = self._record(a.get("new", True), raw=True)
        try:
            res = self.scope.decode(proto, r, a.get("channel", 1), a.get("min_confidence", 0.3), **opts)
        except TypeError as e:
            raise ToolError(f"decoder option rejected: {e}", "options differ per protocol") from None
        mf = a.get("max_frames", 40)
        for d in res:
            d["frames_total"] = d.pop("n_frames")
            d["frames"] = d["frames"][:mf]
            if isinstance(d.get("text"), str) and len(d["text"]) > 4000:
                d["text"] = d["text"][:4000] + "...(truncated)"
        return {"record": _record_head(r), "results": res, "recognised": bool(res),
                "note": None if res else "nothing decoded: check the timebase (about 8 samples per bit), trigger on the start edge, and the channel; insights() can suggest settings"}

    def t_find_edges(self, a):
        r = self._record(a.get("new", True), raw=False)
        ch = a.get("channel", 1)
        if (r.ch1 if ch == 1 else r.ch2) is None:
            raise ToolError(f"channel {ch} is not in the record")
        return {"record": _record_head(r), **_edge_times(r, ch, a.get("max_edges", 100)), "units": {"time_ns": "ns relative to the trigger point", "interval_ns": "ns"}}

    def t_search(self, a):
        res = self.scope.search(a["condition"], a.get("max_records", 100), a.get("max_time_s"), a.get("stop_after", 1), a.get("channel", 1))
        d = res.to_dict("none")
        for h in d["hits"]:
            h["record"] = {k: v for k, v in h["record"].items() if k in ("index", "timebase", "period_ns", "triggered", "timestamp_s")}
        d["found"] = len(d["hits"])
        d["units"] = {"time_s": "s (scope clock)", "elapsed_s": "s"}
        if not d["hits"]:
            d["note"] = "no match in the scanned records; blind time between records is not searched, try more records or a looser condition"
        return d

    def t_autoset(self, a):
        sc = self.scope
        if a.get("mode", "timebase") == "detect":
            res = sc.autodetect(apply=a.get("apply", True))
            res["per_timebase"] = res.get("per_timebase", [])[:12]
            return res
        res = sc.configure(timebase="auto", trigger={"level": "auto"})
        res["units"] = {"sample_period_ns": "ns", "record_ns": "ns", "level": "counts"}
        return res

    def _vertical_summary(self):
        try:
            s = self.scope.vertical_state()
        except Exception as e:
            return {"available": False, "reason": str(e)[:200], "volts": self.scope.vdiv_info()}
        chs = {}
        for k, c in s["channels"].items():
            chs[k] = {"vdiv_v": c["vdiv_v"], "input_vdiv_v": c["input_vdiv_v"], "probe": c["probe"], "coupling": c["coupling"], "bw_limit_20mhz": c["bw_limit"],
                      "position_div": c["position_div"], "enabled": c["enabled"], "invert": c["invert"], "range_known": c["range_known"]}
        return {"available": True, "channels": chs, "gate_writable": s["gate"]["writable"], "gate_reason": s["gate"]["reason"],
                "relay": s["relay"], "session": s["session"], "volts": self.scope.vdiv_info()}

    def t_signal_integrity(self, a):
        try:
            return {"available": True, "channels": self.scope.signal_integrity(), "units": "values carry their unit; times in ns, voltages in V, percent of the swing unless stated",
                    "notes": ["Values come from the firmware's calm gate (3 s): they change only when the signal changed.", "8 bit and 4064 samples limit every value; see flags (unresolved, estimate, not_significant)."]}
        except (RuntimeError, ValueError) as e:
            return {"available": False, "reason": str(e)[:200]}

    def t_vertical_state(self, a):
        s = self.scope.vertical_state()
        s["volts"] = self.scope.vdiv_info()
        s["notes"] = ["The analog stage is controlled only on a scope started with -K; this server never opens the gate.",
                      "Every relay change counts against the quota (relay.remaining); a range change across 200 mV/div at the input costs 1, dc <-> gnd costs 2."]
        return s

    def _vsnapshots(self):
        sc = self.scope
        if self._vbase is None:
            self._vbase = sc.vertical_snapshot()
        return sc.vertical_snapshot(), len(sc.vertical_log)

    def _vcommit(self, prev, n0):
        if len(self.scope.vertical_log) > n0:
            self._vprev = prev

    def t_set_vertical(self, a):
        keys = {"vdiv_v": "vdiv", "coupling": "coupling", "bw_limit_20mhz": "bw_limit", "position_div": "position", "enabled": "enabled", "probe_factor": "probe", "invert": "invert"}
        given = {keys[k]: a[k] for k in keys if k in a}
        if len(given) != 1:
            raise ToolError(f"give exactly one of {sorted(keys)} per call, got {sorted(k for k in keys if k in a)}", "one change per call; call again for the next setting")
        prev, n0 = self._vsnapshots()
        mr = a.get("max_relay_changes", 2)
        try:
            st = self.scope.set_vertical(a["channel"], allow_sensitive=a.get("allow_sensitive", False), max_relay_changes=mr, **given)
        finally:
            self._vcommit(prev, n0)
        ch = st["change"]
        self._audit = {"channel": a["channel"], "param": ch["param"], "from": ch["from"], "to": ch["to"], "changed": ch["changed"], "relay_changes": ch["relay_changes"],
                       "relay_remaining": st["relay"]["remaining"], "session_changes": st["session"]["changes_made"]}
        st["volts"] = self.scope.vdiv_info()
        return st

    def t_autorange(self, a):
        lo, hi = a.get("fill_min_pct", 60) / 100, a.get("fill_max_pct", 80) / 100
        if lo >= hi:
            raise ToolError("fill_min_pct must be smaller than fill_max_pct")
        prev, n0 = self._vsnapshots()
        try:
            res = self.scope.autorange(a["channel"], max_changes=int(a.get("max_changes", 4)), fill=(lo, hi), allow_sensitive=a.get("allow_sensitive", False),
                                       use_last=a.get("use_last_record", True), max_relay_changes=a.get("max_relay_changes", 2))
        finally:
            self._vcommit(prev, n0)
        self._audit = {"channel": a["channel"], "status": res["status"], "changes": res["changes"], "relay_changes": res["relay_changes"],
                       "relay_remaining": res["relay_remaining"], "vdiv_v": res["vdiv_v"]}
        res["volts"] = self.scope.vdiv_info()
        return res

    def t_restore_vertical(self, a):
        to = a.get("to", "session_start")
        snap = self._vbase if to == "session_start" else self._vprev
        if snap is None:
            raise ToolError("there is nothing to restore: no vertical change was made through this server" if to == "session_start"
                            else "no earlier state: no vertical change was made through this server", "vertical_state shows the present state")
        res = self.scope.restore_vertical(snap)
        self._audit = {"to": to, "changes": len(res["restored"]), "relay_remaining": res["state"]["relay"]["remaining"]}
        res["volts"] = self.scope.vdiv_info()
        return res

    def t_read_log(self, a):
        n = a.get("limit", 50)
        if a.get("source", "server") == "server":
            return {"source": "server", "total_calls": self.n_calls, "entries": list(self.calls)[-n:]}
        info = self.scope.log_info()
        rows = self.scope.log_rows("current")
        return {"source": "device", "info": info, "rows": rows[-n:], "rows_total": len(rows),
                "units": {"t_ms": "ms", "f1_mhz": "mHz", "pp1_mv": "mV", "rms1_mv": "mV", "mean1_mv": "mV"}}

    def t_sim_set_source(self, a):
        tr = self.scope.transport
        opts = dict(a.get("options") or {})
        try:
            tr.set_source(a.get("source"), **opts)
        except (ValueError, TypeError, KeyError) as e:
            raise ToolError(f"source option rejected: {e}", "describe() lists the options of every simulator source") from None
        return {"source": tr.source.describe()}


_SETUP_TOOLS = {"set_timebase", "set_trigger", "set_horizontal_position", "autoset", "sim_set_source", "set_vertical", "autorange", "restore_vertical"}
_VERTICAL_TOOLS = {"vertical_state", "set_vertical", "autorange", "restore_vertical"}
_VERTICAL_HINTS = {
    "gate_closed": "the analog stage is locked: it is controlled only on a scope a human starts with -K (novendor boot). Do not retry; tell the user. Nothing was changed",
    "not_armed": "the front end is not armed: it is armed by the cold start of a scope started with -K. Do not retry. Nothing was changed",
    "channel_locked": "the front end latched a fault: restart otd (a human step). Nothing more can be written",
    "relay_limit": "the relay quota (40 changes per 10 minutes) does not suffice: wait the time given or use settings that need no relay (a range change below 200 mV/div at the input, position, probe)",
    "sensitive_range": "ranges below 20 mV/div at the input need allow_sensitive=true; check that nothing large is connected",
    "session_limit": "this server session has used its allowed number of vertical changes; a human raises --max-vertical-changes when starting the server",
    "menu_busy": "a menu is open on the scope; ask the user to close it",
    "value_not_allowed": "the value is not available: vdiv_v must be a 1-2-5 range as shown on the scope, position within +-4 div",
    "verify_failed": "the state read back differs from what was written; read vertical_state before anything else",
    "unavailable": "the scope does not answer the vertical commands (old firmware, link, or the simulator front end is off)",
    "too_fast": "wait a moment and call again"}


class _RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def _short(args, n=120):
    s = json.dumps(args, default=str)
    return args if len(s) <= n else s[:n] + "..."


def _fmt_time(s):
    for unit, k in (("s", 1), ("ms", 1e-3), ("us", 1e-6), ("ns", 1e-9)):
        if s >= k:
            return f"{s / k:.4g} {unit}"
    return f"{s * 1e9:.4g} ns"


def serve(server, stdin=None, stdout=None):
    """Read lines until EOF; answer each.  Over-long lines are skipped (and answered with an error) without buffering them."""
    stdin = stdin if stdin is not None else sys.stdin.buffer
    stdout = stdout if stdout is not None else sys.stdout
    limit = server.max_request_bytes
    while True:
        line = stdin.readline(limit + 1)
        if not line:
            return
        if isinstance(line, str):
            line = line.encode("utf-8", "replace")
        if len(line) > limit and not line.endswith(b"\n"):
            while True:                                  # drop the rest of the over-long line
                rest = stdin.readline(1 << 16)
                if not rest or (rest if isinstance(rest, bytes) else rest.encode()).endswith(b"\n"):
                    break
            out = json.dumps(server._error(None, -32600, f"request too large (limit {limit} bytes)"))
        else:
            out = server.handle_line(line)
        if out is not None:
            stdout.write(out + "\n")
            stdout.flush()


def main_from_args(a):
    """Entry for ``opentrace mcp`` (a: parsed arguments of cli.py)."""
    from .cli import make_scope
    if a.device:
        print("opentrace mcp: using the real scope (read / measure / scope setup / guarded vertical changes)", file=sys.stderr)
    sc = make_scope(a)
    srv = McpServer(sc, sim=bool(a.sim), rate_per_s=a.rate_limit, max_request_bytes=a.max_request_bytes,
                    max_vertical_changes=getattr(a, "max_vertical_changes", DEFAULT_MAX_VERTICAL_CHANGES))
    try:
        serve(srv)
    finally:
        sc.close()
