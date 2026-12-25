"""Scope: the host-side API for scripts and AI assistants.

    from opentrace import Scope
    sc = Scope.sim("uart")                  # or Scope.device() for the real scope
    sc.configure(timebase="auto", trigger={"slope": "fall", "level": "auto"})
    rec = sc.grab()
    print(sc.measure(rec)); print(sc.decode(rec=rec))

Everything returns plain dicts / lists / numpy arrays (JSON friendly through ``opentrace._json``).
"""
from __future__ import annotations

import re
import sys
import time
from dataclasses import dataclass, field

import numpy as np

from . import _tb, compress as cz, measure as ms, storage
from .record import Record
from .trigger import TriggerMixin
from .horizontal import HorizontalMixin
from .vertical import VerticalError, VerticalMixin, VerticalValueError
from .transport import OwndTransport, SimTransport, Transport, TransportError

NSAMP = _tb.NSAMP
_TRIG_TYPES = {"edge": _tb.TRIG_EDGE, "pulse": _tb.TRIG_PULSE, "overtime": _tb.TRIG_OVERTIME}
SLOPES = {"rise": 0, "rising": 0, "up": 0, "pos": 0, "fall": 1, "falling": 1, "down": 1, "neg": 1}


def struct_pack(fmt, *a):
    import struct
    return struct.pack(fmt, *a)


def _cursor_dict(r, struct):
    on, sel, step, t1, t2, v1, v2 = struct.unpack_from("<BBBhhhh", r, 1)
    dt, f_mhz, dv, v1mv, v2mv, per, t1ns, t2ns = struct.unpack_from("<QQiiiIqq", r, 12)
    return {"on": bool(on), "selected": sel, "step": step, "t1": t1, "t2": t2, "v1": v1, "v2": v2, "dt_ns": dt, "freq_hz": f_mhz / 1000.0,
            "dv_v": dv / 1000.0, "v1_v": v1mv / 1000.0, "v2_v": v2mv / 1000.0, "sample_period_ns": per, "t1_ns": t1ns, "t2_ns": t2ns}


class AcquisitionTimeout(IOError):
    """No record arrived (normal trigger and no event, or the device did not answer)."""


class AnalysisMissing(ImportError):
    """tools/analysis (signal classification and bus decoders) is not available."""


def _analysis():
    try:
        import analysis
        from analysis import assist, buses  # noqa: F401
        return analysis
    except Exception as exc:
        raise AnalysisMissing(
            "tools/analysis is not available (it provides insights() and decode()); "
            f"expected the package at {_tb.TOOLS / 'analysis'}: {exc}") from exc


def despike(x, thr=12):
    """Replace single-sample outliers (> thr counts away from the median of three) by that median."""
    x = np.asarray(x)
    y = ms.despike(x)
    bad = np.abs(x.astype(float) - y) > thr
    if not bad.any():
        return x.copy()
    out = x.copy()
    out[bad] = np.rint(y[bad]).astype(x.dtype)
    return out


@dataclass
class SweepResult:
    param: str
    values: list
    metrics: list
    rows: list = field(default_factory=list)

    def column(self, name):
        return [r.get(name) for r in self.rows]

    def to_dict(self):
        return {"param": self.param, "values": self.values, "metrics": self.metrics, "rows": self.rows}

    def table(self):
        cols = [self.param] + [m for m in self.rows[0] if m != self.param] if self.rows else [self.param]

        def fmt(v):
            if v is None:
                return "-"
            if isinstance(v, float):
                return f"{v:.6g}"
            return str(v)
        cells = [[fmt(r.get(c)) for c in cols] for r in self.rows]
        w = [max(len(c), *(len(row[i]) for row in cells)) if cells else len(c) for i, c in enumerate(cols)]
        lines = ["  ".join(c.rjust(w[i]) for i, c in enumerate(cols))]
        lines += ["  ".join(v.rjust(w[i]) for i, v in enumerate(row)) for row in cells]
        return "\n".join(lines)


@dataclass
class SearchResult:
    hits: list
    scanned: int
    timeouts: int
    elapsed_s: float
    condition: str

    def to_dict(self, samples="none"):
        return {"condition": self.condition, "scanned": self.scanned, "timeouts": self.timeouts,
                "elapsed_s": self.elapsed_s,
                "hits": [{**{k: v for k, v in h.items() if k != "record"}, "record": h["record"].to_dict(samples)}
                         for h in self.hits]}


def find_glitches(x, thr=20, max_width=8, min_width=2, include_single=False, trigger_index=None, guard=(40, 120)):
    """Short pulses that deviate from the local median (window 2*max_width+1) by more than ``thr`` counts and last
    ``min_width``..``max_width`` samples.  Single-sample outliers are front-end spikes and are skipped unless
    ``include_single``.  ``trigger_index``: the neighbourhood of the trigger edge (``guard`` = samples before, after) is left out, the overshoot
    and ringing of the edge that triggered is not a glitch.  -> list of {index, width, height}"""
    x = np.asarray(x, dtype=float)
    h = max_width                                     # median window 2*max_width+1 removes pulses up to max_width wide
    pad = np.pad(x, h, mode="edge")
    win = np.lib.stride_tricks.sliding_window_view(pad, 2 * h + 1)
    dev = x - np.median(win, axis=1)
    mask = np.abs(dev) > thr
    out = []
    i, n = 0, len(x)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j] and np.sign(dev[j]) == np.sign(dev[i]):
                j += 1
            w = j - i
            near_trigger = trigger_index is not None and trigger_index - guard[0] <= i <= trigger_index + guard[1]
            if (w >= min_width or include_single) and w <= max_width and i > 0 and j < n and not near_trigger:
                k = i + int(np.argmax(np.abs(dev[i:j])))
                out.append({"index": int(i), "width": int(w), "height": float(dev[k])})
            i = j
        else:
            i += 1
    return out


def find_runts(x, low=None, high=None, lo_frac=0.3, hi_frac=0.75):
    """Pulses that leave the low level but never reach ``hi_frac`` of the swing."""
    xd = ms.despike(x)
    lo = low if low is not None else float(np.percentile(xd, 0.5))
    hi = high if high is not None else float(np.percentile(xd, 99.5))
    span = hi - lo
    if span < 12:
        return []
    above = xd > lo + 0.2 * span
    out, i, n = [], 0, len(xd)
    while i < n:
        if above[i]:
            j = i
            while j < n and above[j]:
                j += 1
            peak = float(xd[i:j].max())
            if i > 0 and j < n and j - i >= 2 and lo + lo_frac * span <= peak < lo + hi_frac * span:
                out.append({"index": int(i), "width": int(j - i), "peak_frac": round((peak - lo) / span, 2)})
            i = j
        else:
            i += 1
    return out


_METRIC_RE = re.compile(r"^(freq|vpp|vmean|vrms|duty|edges|rise|fall|overshoot)\s*(<|>)\s*([-+0-9.eE]+)$")
_METRIC_KEYS = {"freq": "freq_hz", "vpp": "vpp", "vmean": "vmean", "vrms": "vrms", "duty": "duty", "edges": "edges",
                "rise": "rise_ns", "fall": "fall_ns", "overshoot": "overshoot_pct"}


class Scope(VerticalMixin, TriggerMixin, HorizontalMixin):
    DEFAULT_TIMEBASE = 14

    def __init__(self, transport: Transport | None = None, vdiv=None, probe=(1.0, 1.0)):
        """vdiv: volts per division of CH1 / CH2 for the volt conversion. Not given (None): with a scope that can be read (vertical_state) the real range and
        probe factor are used; fixed by the user: used as given (software factor)."""
        self.transport = transport if transport is not None else SimTransport("sine")
        self._vinit(vdiv is not None)
        self.vdiv = (1.0, 1.0) if vdiv is None else (tuple(vdiv) if not np.isscalar(vdiv) else (float(vdiv), float(vdiv)))
        self.probe = tuple(probe)
        self.timebase = None
        self.slope = 0
        self.auto = True
        self.level = None           # counts, None = unchanged on the device
        self.sens = _tb.SENS_DEFAULT
        self.trig_type = "edge"     # 'edge' | 'pulse' | 'overtime'
        self.trig_neg = 0           # pulse / overtime polarity: 0 pos (high pulse), 1 neg (low pulse)
        self.trig_when = ">"        # pulse condition '=', '!=', '>', '<'
        self.trig_width_ns = 1000   # pulse / overtime time, 20 ns .. 4 s
        self.holdoff_clocks = None  # trigger hold-off in clocks of 10 ns; None = not set by this script (the scope keeps its own, 50 = 500 ns by default)
        self.last = None
        self.index = 0
        self.stats = {"records": 0, "timeouts": 0, "forced": 0}

    @classmethod
    def sim(cls, source="sine", **opts):
        """Scope on the simulator.  opts: transport options (seed, noise, source2, sync ...) and source options."""
        tkeys = {"seed", "noise", "spike_rate", "spike_amp", "sync", "usb_ms", "source2", "frontend", "relay_window_s"}
        t = {k: opts.pop(k) for k in list(opts) if k in tkeys}
        vd = opts.pop("vdiv", None)
        return cls(SimTransport(source, **t, **opts), vdiv=vd)

    @classmethod
    def device(cls, **kw):
        return cls(OwndTransport(), **kw)

    def close(self):
        self.transport.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _pairing(self, store=None):
        from .pairing import Pairing
        return Pairing(self.transport.pair_request, store, sleep=self.transport.sleep)

    def pair(self, label=None, timeout=40.0, progress=None, store=None):
        """Ask the scope for shell access: it shows a large question and blinks one key (MATH); the user presses it at the scope. Waits for the answer
        (``timeout`` seconds, ``progress(seconds_left, text)`` at every look) and keeps the token for this scope in ~/.config/opentrace/tokens.json.
        Raises PairingError when it is refused, times out, is locked out or the list is full. Only the shell command needs this: measuring does not."""
        return self._pairing(store).pair(label, timeout, progress)

    def pairings(self, store=None):
        """the clients paired with this scope (labels and times, no tokens); needs this PC's token"""
        return self._pairing(store).list()

    def unpair(self, store=None):
        """this PC's token revokes itself and is removed from the store (all clients at once: only in the menu at the scope)"""
        return self._pairing(store).revoke()

    def clock(self):
        """Seconds: simulated time for the simulator, wall clock for the device."""
        return self.transport.now_ns * 1e-9 if isinstance(self.transport, SimTransport) else time.time()

    @property
    def period_ns(self):
        return float(_tb.sample_period_ns(self.timebase)) if self.timebase is not None else None

    def sync_from_device(self):
        """Take over time base, trigger and vertical settings from the scope (STATUS), so that nothing is assumed and nothing the user set at the
        panel is overwritten.  -> True if the scope was read (False on transports that are no scope, e.g. the simulator)."""
        if not getattr(self.transport, "reflects_device", False):
            return False
        try:
            p = self.transport.status_payload()
        except Exception:
            return False
        if p is None or len(p) < 106 or not _tb.TB_MIN <= p[2] <= _tb.TB_MAX:
            return False
        self.device_state = ("run", "stopped", "single armed", "single done")[p[0]] if p[0] < 4 else "unknown"
        self.timebase, self.slope, self.auto = int(p[2]), int(p[3]), bool(p[8])
        self.level = float(int.from_bytes(p[4:6], "little", signed=True))
        self.sens = int.from_bytes(p[6:8], "little")
        self.trig_type = next((k for k, v in _TRIG_TYPES.items() if v == p[99]), self.trig_type)
        self.trig_neg = int(p[100])
        self.trig_when = next((k for k, v in _tb.WHEN_CODE.items() if v == p[101]), self.trig_when)
        self.trig_width_ns = int.from_bytes(p[102:106], "little")
        if len(p) >= 312:
            self.holdoff_clocks = int.from_bytes(p[308:312], "little")
        self.vertical_refresh(force=True)
        return True

    def settings(self):
        """What is set, in physical units: time per division, volts per division, 0 V position and trigger level of the channels, trigger."""
        from_scope = self.sync_from_device()
        if not from_scope:
            self.vertical_refresh()
        tpd = None if self.timebase is None else _tb.time_per_div_s(self.timebase)
        warn = []
        if self.vdiv_source != "device":
            warn.append("volts are NOT reliable: " + self.vdiv_note)
        if not from_scope:
            warn.append("time base and trigger are this script's values, not read from a scope")
        chans = {}
        for i in (0, 1):
            c = self._vstate["channels"][f"ch{i + 1}"] if self._vstate and self._vstate["range_known"] else None
            vd = c["vdiv_nominal_v"] if c else self.vdiv[i]               # the volts per division written on the screen
            pd = c["position_div"] if c else 0.0
            chans[f"ch{i + 1}"] = {"volts_per_div": vd, "zero_position_div": pd, "visible_range_v": [round((-4 - pd) * vd, 6), round((4 - pd) * vd, 6)],
                                   "volts_per_adc_count": self.vdiv[i] / _tb.COUNTS_PER_DIV, "zero_adc_count": self.vzero[i],
                                   "on": c["enabled"] if c else None, "coupling": c["coupling"] if c else None,
                                   "probe": self.probe_known[i] if self.probe_known else None}
        lv = None if self.level is None else round((self.level - self.vzero[0]) / _tb.COUNTS_PER_DIV * self.vdiv[0], 6)
        return {"read_from": "scope" if from_scope else "this script", "run_state": getattr(self, "device_state", None) if from_scope else None,
                "time_per_div_s": tpd, "timebase_index": self.timebase, "channels": chans, "volts_source": self.vdiv_source,
                "trigger": {"source": "ch1", "type": self.trig_type, "slope": "fall" if self.slope else "rise",
                            "mode": "auto" if self.auto else "normal", "level_v": lv}, "warnings": warn}

    def configure(self, timebase=None, trigger=None, vdiv=None, probe=None):
        """timebase: index 9..31 (9..22 verified on the device) or 'auto'.
        trigger: dict with slope ('rise'|'fall'), mode ('auto'|'normal'), level (counts, 25 per division, or 'auto'),
        level_v (volts, uses vdiv of CH1), sens (sensitivity DAC), and the trigger type:
        type ('edge'|'pulse'|'overtime'), when ('='|'!='|'>'|'<', pulse only), width_ns (20 .. 4e9, also 'time_ns'),
        polarity ('pos' = high pulse | 'neg' = low pulse).  Example: trigger={'type': 'pulse', 'when': '>',
        'width_ns': 40000, 'polarity': 'pos'}.  The trigger source is always CH1."""
        if vdiv is not None:
            self.vdiv = tuple(vdiv) if not np.isscalar(vdiv) else (float(vdiv), float(vdiv))
            self.vdiv_manual = True
            self.vertical_refresh(force=True)             # a readable scope overrides it (the value is only a fallback)
        if probe is not None:
            self.probe = tuple(probe) if not np.isscalar(probe) else (float(probe), float(probe))
        trig = dict(trigger or {})
        if not self.sync_from_device():                # what is not given stays as it is on the scope
            self.vertical_refresh()
        src = trig.pop("source", "ch1")
        if str(src).lower() not in ("ch1", "1"):
            raise ValueError("the device triggers on CH1 only (trigger source register is not reachable)")
        if "slope" in trig:
            s = trig.pop("slope")
            if s not in SLOPES:
                raise ValueError(f"slope must be one of {sorted(SLOPES)}")
            self.slope = SLOPES[s]
        if "type" in trig:
            ty = str(trig.pop("type")).lower()
            if ty not in _TRIG_TYPES:
                raise ValueError(f"type must be one of {sorted(_TRIG_TYPES)}")
            self.trig_type = ty
        if "polarity" in trig:
            pol = trig.pop("polarity")
            if pol not in SLOPES:
                raise ValueError(f"polarity must be one of {sorted(SLOPES)}")
            self.trig_neg = SLOPES[pol]
        if "when" in trig:
            wh = trig.pop("when")
            if wh not in _tb.WHEN_CODE:
                raise ValueError(f"when must be one of {sorted(_tb.WHEN_CODE)}")
            self.trig_when = wh
        wn = trig.pop("width_ns", None)
        tn = trig.pop("time_ns", None)
        if wn is not None or tn is not None:
            w = float(wn if wn is not None else tn)
            if not _tb.TIME_MIN_NS <= w <= _tb.TIME_MAX_NS:
                raise ValueError(f"width_ns must be {_tb.TIME_MIN_NS} .. {_tb.TIME_MAX_NS}")
            self.trig_width_ns = int(round(w))
        if "mode" in trig:
            m = trig.pop("mode")
            if m not in ("auto", "normal"):
                raise ValueError("mode must be 'auto' or 'normal'")
            self.auto = m == "auto"
        if "level_v" in trig:
            self.level = trig.pop("level_v") / self.vdiv[0] * _tb.COUNTS_PER_DIV + self.vzero[0]
        want_auto_level = False
        if "level" in trig:
            lv = trig.pop("level")
            if lv == "auto":
                want_auto_level = True
            else:
                self.level = float(lv)
        if "sens" in trig:
            self.sens = trig.pop("sens")
        if trig:
            raise ValueError(f"unknown trigger option(s) {sorted(trig)}")
        info = {}
        if timebase == "auto":
            info = self.auto_timebase()
            timebase = info["timebase"]
            want_auto_level = want_auto_level or self.level is None
        if timebase is not None:
            if not isinstance(timebase, (int, np.integer)) or not _tb.TB_MIN <= timebase <= _tb.TB_MAX:
                raise ValueError(f"timebase must be an index {_tb.TB_MIN}..{_tb.TB_MAX} or 'auto'")
            self.timebase = int(timebase)
        elif self.timebase is None:
            self.timebase = self.DEFAULT_TIMEBASE
        if want_auto_level:
            self._write()
            self.level = self._mid_level()
        self._write()
        return {"timebase": self.timebase, "sample_period_ns": self.period_ns, "record_ns": self.period_ns * NSAMP,
                "slope": "fall" if self.slope else "rise", "mode": "auto" if self.auto else "normal",
                "level": self.level, **self._trig_info(), **({"auto_timebase": info} if info else {})}

    def _trig_dict(self):
        """trigger type for the register image (None = edge)"""
        if self.trig_type == "edge":
            return None
        return {"type": _TRIG_TYPES[self.trig_type], "neg": self.trig_neg, "when": self.trig_when,
                "time_ns": self.trig_width_ns}

    def _trig_info(self):
        if self.trig_type == "edge":
            return {"type": "edge"}
        d = {"type": self.trig_type, "polarity": "neg" if self.trig_neg else "pos", "width_ns": self.trig_width_ns}
        if self.trig_type == "pulse":
            d["when"] = self.trig_when
        return d

    def _write(self):
        self.transport.write_regs(_tb.config_sequence(self.timebase, self.slope, self.auto, self.level, self.sens,
                                                      trigger=self._trig_dict(), holdoff=self.holdoff_clocks))
        sync = getattr(self.transport, "sync_config", None)          # the device service keeps its own copy of the setup
        if sync is not None:
            if self.holdoff_clocks is None:
                sync(self.timebase, self.slope, self.auto, self.level, self.sens, trigger=self._trig_dict())
            else:
                sync(self.timebase, self.slope, self.auto, self.level, self.sens, trigger=self._trig_dict(), holdoff=self.holdoff_clocks)

    def _mid_level(self):
        r = self._acquire_one(raw=False)
        x = ms.despike(r.ch1)
        return float(round((np.percentile(x, 0.5) + np.percentile(x, 99.5)) / 2, 1))

    def arm(self):
        """Arming happens inside every acquisition (the device acquires on request); kept for script symmetry.
        Makes sure the timebase/trigger registers have been written."""
        if self.timebase is None:
            self.configure()
        return self

    def _acquire_one(self, raw=False, timeout_ms=3000):
        if not self.sync_from_device() and self.timebase is None:
            self.configure()
        info, c1, c2 = self.transport.acquire(_tb.DELAYS_US.get(self.timebase, 0), timeout_ms)
        self.vertical_refresh()                           # the real range and probe factor of the scope (cached for a second)
        if c1 is None:
            self.stats["timeouts"] += 1
            raise AcquisitionTimeout(f"no record within {timeout_ms} ms (normal trigger, no event?) {info}")
        ts = info.get("time_ns")
        rec = Record(c1 if raw else despike(c1), c2 if raw else despike(c2), self.timebase, float(self.period_ns),
                     _tb.TRIGGER_INDEX, bool(info.get("status", 0) & 0x40), ts * 1e-9 if ts is not None else self.clock(),
                     dict(info), c1, c2, vdiv=self.vdiv, zero=self.vzero, index=self.index, probe=self.probe_known, vdiv_source=self.vdiv_source)
        rec.info["vgen"] = self._vgen
        self.index += 1
        self.stats["records"] += 1
        self.stats["forced"] += not rec.triggered
        self.last = rec
        return rec

    def capture(self, n=1, raw=False, timeout_ms=3000, skip_timeouts=False):
        """Acquire ``n`` records -> list of Record.  raw=True keeps the front-end spikes (single-sample outliers)
        in ch1/ch2; otherwise they are removed (the untouched data stays in raw1/raw2).  A timeout raises
        AcquisitionTimeout unless skip_timeouts is set."""
        out = []
        for _ in range(n):
            try:
                out.append(self._acquire_one(raw, timeout_ms))
            except AcquisitionTimeout:
                if not skip_timeouts:
                    raise
        return out

    def grab(self, raw=False, timeout_ms=3000):
        """One record."""
        return self._acquire_one(raw, timeout_ms)

    def _rec(self, rec):
        if rec is not None:
            return rec
        return self.last if self.last is not None else self.grab()

    HISTORY_SEARCH = {"wider": 0, "narrower": 1, "glitch": 2, "runt": 3, "edges": 4, "level": 5, "differs": 6}

    def _history(self, payload):
        import struct
        r = self.transport.history_request(bytes(payload))
        if not r:
            raise IOError("history: empty reply (device service too old?)")
        return r[0], r, struct

    def history_info(self):
        """State of the history ring: count, capacity, newest rec_seq, stored since start, shown position (0 = live),
        flags, stride, search state / type / hits, records skipped by the stride, copy time per record (us)."""
        res, r, struct = self._history([0])
        if res != 0 or len(r) < 29:
            raise IOError(f"history info failed (result {res})")
        count, cap, newest, total, view = struct.unpack_from("<HHIIH", r, 1)
        flags, stride, st, typ, hits, skipped, copy_us = struct.unpack_from("<BBBBHII", r, 15)
        return {"count": count, "capacity": cap, "newest_seq": newest, "stored_total": total, "view": view,
                "storing": bool(flags & 1), "browsing": bool(flags & 2), "stride": stride,
                "search_state": ("idle", "running", "done")[st] if st < 3 else st, "search_type": typ, "hits": hits,
                "skipped": skipped, "copy_us": copy_us}

    def history_goto(self, pos):
        """Show a stored record on the device (stops the acquisition); 0 returns to the live record, -1 = newest."""
        import struct
        res, r, _ = self._history(struct.pack("<BH", 1, 0xFFFF if pos < 0 else pos))
        if res:
            raise IndexError(f"history goto {pos}: {('ok', 'bad index', 'history empty', 'bad request')[res] if res < 4 else res}")
        return struct.unpack_from("<HH", r, 1)[0]

    def history_header(self, pos):
        """Header of the stored record at position pos (1 = oldest .. count, or -1 = newest) as a dict."""
        import struct
        if pos < 0:
            pos = self.history_info()["count"] + pos + 1
        res, r, _ = self._history(struct.pack("<BH", 2, max(pos, 0)))
        if res or len(r) < 61:
            raise IndexError(f"history header {pos}: {('ok', 'bad index', 'history empty', 'bad request')[res] if res < 4 else res}")
        keys = (("pos", "H"), ("idx", "I"), ("rec_seq", "I"), ("t_ms", "I"), ("age_ms", "I"), ("status", "H"), ("count", "H"),
                ("void", "H"), ("tdc", "B"), ("cnt", "I"), ("tb", "B"), ("slope", "B"), ("level", "h"), ("sens", "H"),
                ("autotrig", "B"), ("trig_type", "B"), ("pulse_neg", "B"), ("pulse_when", "B"), ("pulse_time_ns", "I"),
                ("period_ns", "I"), ("read_us", "I"), ("blind_us", "I"), ("hit", "B"), ("score", "I"))
        vals = struct.unpack("<" + "".join(k for _, k in keys), r[1:61])
        return {n: v for (n, _), v in zip(keys, vals)}

    def history_get(self, index=-1, chunk=2032):
        """Fetch a stored record from the device without measuring anew -> Record.  index: position 1 (oldest) .. count, negative
        from the newest (-1 = newest)."""
        import struct
        h = self.history_header(index)
        chans = []
        for ch in (0, 1):
            buf = bytearray()
            while len(buf) < NSAMP:
                n = min(chunk, NSAMP - len(buf))
                res, r, _ = self._history(struct.pack("<BHBHH", 3, h["pos"], ch, len(buf), n))
                if res or len(r) < 8 + n:
                    raise IOError(f"history samples failed (result {res})")
                buf += r[8:8 + n]
            chans.append(np.frombuffer(bytes(buf), dtype=np.int8).copy())
        info = dict(h)
        info.update({"ok": True, "from_history": True})
        return Record(chans[0], chans[1], h["tb"], float(h["period_ns"]), _tb.TRIGGER_INDEX, bool(h["status"] & 0x40),
                      h["t_ms"] * 1e-3, info, chans[0], chans[1], vdiv=self.vdiv, zero=self.vzero, index=h["pos"])

    def history_search(self, kind, threshold, channel=1, include_current=False, timeout_s=10.0, step=64):
        """Search the history on the device.  kind: 'wider' / 'narrower' / 'glitch' (threshold in ns), 'runt' (percent of the swing the
        pulse stays below), 'edges' (more than N edges), 'level' (counts, negative: below), 'differs' (counts of deviation from the
        previous record).  Returns {'hits': [positions], 'best': position, 'best_score': n, 'records': n, 'current': bool}."""
        import struct
        typ = self.HISTORY_SEARCH[kind] if isinstance(kind, str) else int(kind)
        res, r, _ = self._history(struct.pack("<BBBBIB", 4, 0, typ, channel - 1, int(threshold) & 0xFFFFFFFF, 1 if include_current else 0))
        if res:
            raise ValueError(f"history search: bad parameter (kind {kind!r}, threshold {threshold})")
        cur_hit = bool(r[2])
        t0 = time.time()
        while True:
            _, r, _ = self._history(struct.pack("<BBH", 4, 1, step))
            state, done, total, hits, bpos, bscore = struct.unpack_from("<BHHHHI", r, 1)
            if state != 1:
                break
            if time.time() - t0 > timeout_s:
                raise TimeoutError("history search did not finish")
        out, first = [], 0
        while first < hits:
            _, r, _ = self._history(struct.pack("<BBHH", 4, 2, first, 200))
            n = struct.unpack_from("<H", r, 5)[0]
            if not n:
                break
            out += list(struct.unpack_from(f"<{n}H", r, 7))
            first += n
        return {"hits": out, "best": bpos or None, "best_score": bscore, "records": total, "current": cur_hit}

    LIVE_MODES = {"off": 0, "stop": 1, "count": 2}

    def history_live(self, mode, kind="glitch", threshold=50000, channel=1, every=0):
        """Software trigger on the device (0x75 op 6): every new record of the run mode is tested with the condition of the search
        (kind / threshold / channel as in history_search).  mode: 'off', 'stop' (stop on match: the device stops, the hit record is shown and
        in the history) or 'count' (counts hits, keeps the last 32 hit records).  every: test at least every n-th record (0 / 1 = all, the
        device raises n itself if the test would cost more than 20 % of the record interval).  Returns {'mode', 'state', 'every'}."""
        import struct
        if isinstance(mode, str) and mode not in self.LIVE_MODES or isinstance(kind, str) and kind not in self.HISTORY_SEARCH:
            raise ValueError(f"history live: unknown mode {mode!r} or kind {kind!r}")
        m = self.LIVE_MODES[mode] if isinstance(mode, str) else int(mode)
        typ = self.HISTORY_SEARCH[kind] if isinstance(kind, str) else int(kind)
        res, r, _ = self._history(struct.pack("<BBBBIB", 6, m, typ, channel - 1, int(threshold) & 0xFFFFFFFF, every))
        if res:
            raise ValueError(f"history live: bad parameter (mode {mode!r}, kind {kind!r}, threshold {threshold}, every {every})")
        return {"mode": r[1], "state": ("off", "watching", "matched")[r[2]] if r[2] < 3 else r[2], "every": r[3]}

    def history_live_info(self):
        """State of the software trigger: mode, state, checked / skipped records, hits, hit rate per second, hits in the hit list."""
        import struct
        res, r, _ = self._history([7, 0])
        if res or len(r) < 41:
            raise IOError(f"history live info failed (result {res})")
        thr, checked, hits, skipped, ms, rate, score, cost = struct.unpack_from("<8I", r, 9)
        return {"mode": ("off", "stop", "count")[r[1]], "state": ("off", "watching", "matched")[r[2]], "type": r[3], "channel": r[4] + 1,
                "every": r[5], "min_every": r[6], "listed": r[7], "capacity": r[8], "threshold": thr, "checked": checked, "hits": hits,
                "skipped": skipped, "elapsed_s": ms * 1e-3, "rate_per_s": rate / 100.0, "last_score": score, "cost_us": cost}

    def history_live_get(self, k):
        """Hit record k of the hit list (1 = oldest of the last 32) -> Record (same layout as history_get)."""
        import struct
        res, r, _ = self._history(struct.pack("<BBH", 7, 1, k))
        if res or len(r) < 61:
            raise IndexError(f"history live hit {k}: result {res}")
        keys = (("pos", "H"), ("idx", "I"), ("rec_seq", "I"), ("t_ms", "I"), ("age_ms", "I"), ("status", "H"), ("count", "H"),
                ("void", "H"), ("tdc", "B"), ("cnt", "I"), ("tb", "B"), ("slope", "B"), ("level", "h"), ("sens", "H"),
                ("autotrig", "B"), ("trig_type", "B"), ("pulse_neg", "B"), ("pulse_when", "B"), ("pulse_time_ns", "I"),
                ("period_ns", "I"), ("read_us", "I"), ("blind_us", "I"), ("hit", "B"), ("score", "I"))
        h = {n: v for (n, _), v in zip(keys, struct.unpack("<" + "".join(c for _, c in keys), r[1:61]))}
        chans = []
        for ch in (0, 1):
            buf = bytearray()
            while len(buf) < NSAMP:
                n = min(2032, NSAMP - len(buf))
                res, r, _ = self._history(struct.pack("<BBHBHH", 7, 2, k, ch, len(buf), n))
                if res or len(r) < 8 + n:
                    raise IOError(f"history live samples failed (result {res})")
                buf += r[8:8 + n]
            chans.append(np.frombuffer(bytes(buf), dtype=np.int8).copy())
        info = dict(h)
        info.update({"ok": True, "from_history": True})
        return Record(chans[0], chans[1], h["tb"], float(h["period_ns"]), _tb.TRIGGER_INDEX, bool(h["status"] & 0x40),
                      h["t_ms"] * 1e-3, info, chans[0], chans[1], vdiv=self.vdiv, zero=self.vzero, index=k)

    def history_live_clear(self):
        """Reset the counters and the hit list of the software trigger."""
        self._history([7, 3])

    def history_next(self, previous=False):
        """Show the next (or previous) search hit on the device; returns its position or None."""
        res, r, struct = self._history([4, 3, 1 if previous else 0])
        return struct.unpack_from("<H", r, 1)[0] if res == 0 else None


    def screen(self, rle=True):
        """The picture of the scope's screen (Experimental): a screen.Screen with .rgb (480 x 800 x 3), .png(), .save(path) and .info.
        Link command 0x66 of otd: the screen as SAVE TO USB composes it (back buffer with menus and overlays, plus the traces; no cursors, references, persistence),
        never read from /dev/fb0. It takes a snapshot on the scope once, then reads it in pieces; rle=True sends it run-length coded (about 8 times smaller)."""
        return self.transport.screen(rle=rle)

    def _dev(self, cmd, payload, what):
        import struct
        r = self.transport.device_request(cmd, bytes(payload))
        if not r:
            raise IOError(f"{what}: empty reply (device service too old?)")
        if r[0]:
            raise IOError(f"{what}: refused (result {r[0]})")
        return r, struct

    def _log_info(self, op, what):
        r, struct = self._dev(0x76, [op], what)
        keys = ("interval_ms", "flush_ms", "max_bytes", "size", "old_size", "rows", "writes", "rotations", "dropped")
        d = {"running": bool(r[1])}
        d.update(zip(keys, struct.unpack_from("<9I", r, 2)))
        d["pending"], d["device_ms"] = struct.unpack_from("<HI", r, 38)
        return d

    def log_info(self):
        """State of the measurement log: running, interval and flush interval (ms), size of the file (with the rows not yet written),
        size of the rotated file, rows taken, file writes, rotations, rows dropped, device clock (ms)."""
        return self._log_info(0, "log info")

    def log_start(self):
        """Start logging one row of the stable values per interval (default 1 s) into /own/log/measure.csv (written every 10 s)."""
        return self._log_info(1, "log start")

    def log_stop(self):
        return self._log_info(2, "log stop")

    def log_clear(self):
        """Delete the log files and the rows in RAM."""
        return self._log_info(3, "log clear")

    def log_read(self, which="current", chunk=2000):
        """The log file as bytes ('current' with the rows not yet written, or 'old' = the rotated file), fetched in chunks."""
        w = {"current": 0, "old": 1}[which]
        out = bytearray()
        while True:
            r, struct = self._dev(0x76, struct_pack("<BBIH", 4, w, len(out), chunk), "log read")
            total = struct.unpack_from("<I", r, 1)[0]
            data = r[9:]
            out += data
            if not data or len(out) >= total:
                return bytes(out)

    def log_rows(self, which="current"):
        """The log as a list of dicts (t_ms, f1_mhz, pp1_mv, rms1_mv, mean1_mv, f2_mhz, ...)."""
        lines = self.log_read(which).decode("ascii", "replace").splitlines()
        if not lines:
            return []
        keys = lines[0].split(",")
        return [dict(zip(keys, (int(v) for v in ln.split(",")))) for ln in lines[1:] if ln.count(",") == len(keys) - 1]

    def cursor_get(self):
        """Cursors: on, selected, T1 / T2 (samples from the trigger point), V1 / V2 (counts) and the values dt_ns, freq_hz (1/dt), dv_mv, v1_mv, v2_mv."""
        r, struct = self._dev(0x77, [0], "cursor get")
        return _cursor_dict(r, struct)

    def cursor_set(self, on=None, t1=None, t2=None, v1=None, v2=None, selected=None):
        """Set the cursors (None = keep). T in samples from the trigger point (-1600 .. 1599, 5 samples = 1 pixel), V in counts (-99 .. 99, 25 per division)."""
        k = lambda v: 0x7FFF if v is None else int(v)
        pl = struct_pack("<BBBhhhh", 1, 0xFF if on is None else int(bool(on)), 0xFF if selected is None else int(selected), k(t1), k(t2), k(v1), k(v2))
        r, struct = self._dev(0x77, pl, "cursor set")
        return _cursor_dict(r, struct)

    MEASUREMENTS = ("freq", "pkpk", "shape", "period", "duty", "pulse_pos", "pulse_neg", "rise", "fall", "overshoot", "mean", "rms", "min", "max")

    def measurements(self):
        """The table of all stable measurements of both channels as seen on the device: {"ch1": {"period": {"value", "unit", "ok", "unstable",
        "unresolved", "shown", "spread", "n"}, ...}, ...}. Units: freq Hz, times s, duty / overshoot %, voltages V (1 V/div, 25 counts per division)."""
        r, struct = self._dev(0x77, [2], "measurements")
        period_ns = struct.unpack_from("<I", r, 1)[0]
        out = {"sample_period_ns": period_ns, "cards": [self.MEASUREMENTS[m] for m in r[5:11]]}
        scale = {"freq": (1e-3, "Hz"), "pkpk": (1e-3, "V"), "mean": (1e-3, "V"), "rms": (1e-3, "V"), "min": (1e-3, "V"), "max": (1e-3, "V"),
                 "period": (1e-12, "s"), "pulse_pos": (1e-12, "s"), "pulse_neg": (1e-12, "s"), "rise": (1e-12, "s"), "fall": (1e-12, "s"),
                 "duty": (0.1, "%"), "overshoot": (0.1, "%"), "shape": (1, "")}
        pos = 11
        for ch in ("ch1", "ch2"):
            d = {}
            for name in self.MEASUREMENTS:
                fl, n = r[pos], r[pos + 1]
                v, sd = struct.unpack_from("<qI", r, pos + 2)
                f, unit = scale[name]
                d[name] = {"value": v * f, "unit": unit, "ok": bool(fl & 1), "unstable": bool(fl & 2), "unresolved": bool(fl & 4), "shown": bool(fl & 8),
                           "spread": sd, "n": n}
                pos += 14
            out[ch] = d
        return out

    def measurement_card(self, channel, slot, name):
        """Choose which measurement the card `slot` (1..3) of the right column of channel 1 or 2 shows (channel 3 = the math channel M: its cards replace the CH2 column while the Math page says CARDS CH1 + M)."""
        self._dev(0x77, struct_pack("<BBBB", 3, channel - 1, slot - 1, self.MEASUREMENTS.index(name)), "measurement card")

    # Slots are numbered 1..4 here (R1..R4 on the device); the link uses 0..3.
    MASK_ACTIONS = {"count": 0, "stop": 1, "log": 2}
    MASK_CHANNELS = {1: 1, 2: 2, "ch1": 1, "ch2": 2, "both": 3, 3: 3}
    _REF_ERRORS = {1: "bad parameter", 2: "slot empty or no record", 3: "bad operation", 5: "file not written"}

    def _slot(self, slot):
        if not isinstance(slot, (int, np.integer)) or not 1 <= slot <= 4:
            raise ValueError(f"reference slot {slot!r}: 1..4 (R1..R4)")
        return int(slot) - 1

    def _refcmd(self, cmd, payload, what, ok=(0,)):
        r = self.transport.device_request(cmd, bytes(payload))
        if not r:
            raise IOError(f"{what}: empty reply (device service too old?)")
        if r[0] not in ok:
            err = self._REF_ERRORS.get(r[0], f"result {r[0]}")
            raise (ValueError if r[0] in (1, 3) else LookupError if r[0] == 2 else IOError)(f"{what}: {err}")
        return r

    def ref_info(self):
        """The four reference slots: [{'slot', 'stored', 'shown', 'matches' (time base equals the shown record's), 'saved' (file in /own/ref),
        'timebase', 'slope', 'level', 'sens', 'period_ns', 't_ms'}], read from the device."""
        import struct
        r = self._refcmd(0x78, [0], "reference info")
        out = []
        for i in range(r[1]):
            fl, tb, slope, level, sens, period, t_ms = struct.unpack_from("<BBBhHII", r, 3 + 15 * i)
            out.append({"slot": i + 1, "stored": bool(fl & 1), "shown": bool(fl & 2), "matches": bool(fl & 4), "saved": bool(fl & 8),
                        "timebase": tb, "slope": slope, "level": level, "sens": sens, "period_ns": period, "t_ms": t_ms})
        return out

    def ref_store(self, slot, source="shown"):
        """Store a record as reference `slot` (1..4): source 'shown' (what the display shows: live or from the history), 'live' or a history
        position (1 = oldest). The curve is saved in /own/ref/ (the only flash write; the files are loaded at start) and shown. Returns
        {'slot', 'saved'}; saved False = stored in RAM only (the file could not be written)."""
        src = {"shown": 0xFFFF, "live": 0}.get(source, source) if isinstance(source, str) else int(source)
        if not isinstance(src, int) or not 0 <= src <= 0xFFFF:
            raise ValueError(f"reference source {source!r}: 'shown', 'live' or a history position")
        r = self._refcmd(0x78, struct_pack("<BBH", 1, self._slot(slot), src), "reference store", ok=(0, 5))
        return {"slot": int(slot), "saved": r[0] == 0}

    def ref_show(self, slot, on=True):
        """Draw a reference (or hide it, on=False): thin and dim behind the live traces, only at its own time base."""
        self._refcmd(0x78, struct_pack("<BB", 2 if on else 3, self._slot(slot)), "reference show")

    def ref_hide(self, slot):
        self.ref_show(slot, False)

    def ref_clear(self, slot):
        """Empty a slot and delete its file."""
        self._refcmd(0x78, struct_pack("<BB", 4, self._slot(slot)), "reference clear")

    def ref_get(self, slot, chunk=2032):
        """Read a stored reference from the device -> Record (both channels, its time base)."""
        import struct
        s = self._slot(slot)
        meta = [m for m in self.ref_info() if m["slot"] == slot][0]
        if not meta["stored"]:
            raise LookupError(f"reference R{slot} is empty")
        chans = []
        for ch in (0, 1):
            buf = bytearray()
            while len(buf) < NSAMP:
                n = min(chunk, NSAMP - len(buf))
                r = self._refcmd(0x78, struct_pack("<BBBHH", 5, s, ch, len(buf), n), "reference read")
                if len(r) < 7 + n:
                    raise IOError("reference read: short reply")
                buf += r[7:7 + n]
            chans.append(np.frombuffer(bytes(buf), dtype=np.int8).copy())
        info = dict(meta)
        info.update({"ok": True, "reference": slot})
        return Record(chans[0], chans[1], meta["timebase"], float(meta["period_ns"]), _tb.TRIGGER_INDEX, True, meta["t_ms"] * 1e-3, info,
                      chans[0], chans[1], vdiv=self.vdiv, zero=self.vzero, index=slot)

    def ref_put(self, slot, ch1, ch2=None, timebase=None, chunk=2000):
        """Write a curve to the device as reference `slot`: ch1 / ch2 are 4064 int8 values (a Record also works: its channels and time base are taken;
        ch2 None = flat zero line). The slot is emptied first, shown and saved at the end."""
        if isinstance(ch1, Record):
            rec = ch1
            ch1, ch2, timebase = rec.ch1, rec.ch2, rec.timebase if timebase is None else timebase
        if timebase is None:
            raise ValueError("ref_put: timebase missing")
        a = np.asarray(ch1, dtype=np.int8)
        b = np.zeros(NSAMP, dtype=np.int8) if ch2 is None else np.asarray(ch2, dtype=np.int8)
        if a.shape != (NSAMP,) or b.shape != (NSAMP,):
            raise ValueError(f"ref_put: {NSAMP} samples per channel expected")
        s = self._slot(slot)
        self._refcmd(0x78, struct_pack("<BBBBBHH", 6, s, 1, int(timebase), 0, 0, 0), "reference write begin")
        for ch, x in ((0, a), (1, b)):
            for off in range(0, NSAMP, chunk):
                part = x[off:off + chunk].tobytes()
                last = ch == 1 and off + chunk >= NSAMP
                r = self._refcmd(0x78, struct_pack("<BBBBBHH", 6, s, 2 if last else 0, int(timebase), ch, off, len(part)) + part,
                                 "reference write", ok=(0, 5))
        return {"slot": int(slot), "saved": r[0] == 0}

    def mask_set(self, reference=1, x=4, y=4, action="count", channels="both", every=0, max_out=4):
        """Start the mask test: every new record of the run mode is compared with the tolerance band around reference R<reference>: +-x counts
        (25 per division) vertically and +-y samples horizontally. action: 'count' (count, mark the fail records in the history and the hit list),
        'stop' (stop and show the fail record) or 'log' (count and append a row to /own/log/mask.csv). channels 'ch1', 'ch2' or 'both'. every: test at
        least every n-th record (the device raises n itself if a test costs more than 20 % of the record interval). max_out (0..255, default 4): samples
        outside the band that a record may have and still pass (summed over the tested channels); a single sample that sticks out and differs from both
        neighbours by more than half the band width is a spike and is not counted at all. Returns the mask info."""
        if action not in self.MASK_ACTIONS or channels not in self.MASK_CHANNELS:
            raise ValueError(f"mask: unknown action {action!r} or channels {channels!r}")
        if not (0 <= int(x) <= 127 and 0 <= int(y) <= 200 and 0 <= int(every) <= 64 and 0 <= int(max_out) <= 255):
            raise ValueError(f"mask: x 0..127 counts, y 0..200 samples, every 0..64, max_out 0..255 (got {x}, {y}, {every}, {max_out})")
        pl = struct_pack("<BBBBHBBB", 0, self._slot(reference), self.MASK_CHANNELS[channels], int(x), int(y), self.MASK_ACTIONS[action], int(every), int(max_out))
        return self._mask_info(self._refcmd(0x79, pl, "mask set"))

    def mask_clear(self):
        """Mask test off."""
        return self._mask_info(self._refcmd(0x79, [1], "mask clear"))

    def _mask_info(self, r):
        import struct
        st = ("off", "testing", "stopped")
        y, = struct.unpack_from("<H", r, 6)
        cost, = struct.unpack_from("<I", r, 12)
        return {"on": bool(r[1]), "state": st[r[2]] if r[2] < 3 else r[2], "reference": r[3] + 1, "channels": {1: "ch1", 2: "ch2", 3: "both"}.get(r[4], r[4]),
                "x": r[5], "y": y, "action": {v: k for k, v in self.MASK_ACTIONS.items()}.get(r[8], r[8]), "every_min": r[9], "every": r[10],
                "timebase_matches": bool(r[11]), "cost_us": cost, "max_out": r[16] if len(r) > 16 else 4}

    def mask_info(self):
        """Settings of the mask test (see mask_set) and its state: 'off', 'testing' or 'stopped' (after a fail with action 'stop')."""
        return self._mask_info(self._refcmd(0x79, [2], "mask info"))

    def mask_status(self, reset=False):
        """Counters: pass, fail, skipped (records not tested because of `every`), other_timebase (records of another time base, not tested),
        fail_rate (0..1), last_fail_counts (worst deviation outside the band), last_fail_ms / last_fail_seq, log_rows, log_dropped,
        last_violations (samples outside the band in the last tested record), max_violations (the most in one record since the reset)."""
        import struct
        r = self._refcmd(0x79, [3, 1 if reset else 0], "mask status")
        p, f, sk, nb, rate, dev, ms_, seq, rows, drop = struct.unpack_from("<10I", r, 2)
        return {"state": ("off", "testing", "stopped")[r[1]] if r[1] < 3 else r[1], "pass": p, "fail": f, "skipped": sk, "other_timebase": nb,
                "fail_rate": rate / 1000.0, "last_fail_counts": dev, "last_fail_ms": ms_, "last_fail_seq": seq, "log_rows": rows, "log_dropped": drop,
                "last_violations": struct.unpack_from("<I", r, 44)[0] if len(r) >= 52 else 0, "max_violations": struct.unpack_from("<I", r, 48)[0] if len(r) >= 52 else 0}

    def mask_log_read(self, chunk=2000):
        """/own/log/mask.csv as bytes (with the rows not yet written)."""
        import struct
        out = bytearray()
        while True:
            r = self._refcmd(0x79, struct_pack("<BIH", 4, len(out), chunk), "mask log read")
            total, = struct.unpack_from("<I", r, 1)
            data = r[9:]
            out += data
            if not data or len(out) >= total:
                return bytes(out)

    def mask_log_rows(self):
        """The mask log as a list of dicts (t_ms, rec_seq, fail_no, chan, first_sample, dev_counts, violations)."""
        lines = self.mask_log_read().decode("ascii", "replace").splitlines()
        if not lines:
            return []
        keys = lines[0].split(",")
        return [dict(zip(keys, (int(v) for v in ln.split(",")))) for ln in lines[1:] if ln.count(",") == len(keys) - 1]

    # Set through the tail of CONFIG (0x70), read from STATUS (0x71, offsets 231..272), 0x77 op 4 (table of M), 0x7a SPEC and 0x7b TREND.
    # The simulator has none of this: its transport raises TransportError "not supported by simulator".
    MATH_OPS = ("sub", "add", "mul", "div", "diff1", "diff2", "int1", "int2")
    MATH_OP_TEXT = ("CH1 - CH2", "CH1 + CH2", "CH1 x CH2", "CH1 / CH2", "d/dt CH1", "d/dt CH2", "int CH1", "int CH2")
    FILTER_TYPES = ("off", "lowpass", "highpass", "median")
    _SPEC_SOURCES = {"ch1": 0, "ch2": 1, "m": 2, "math": 2, 1: 0, 2: 1, 0: 0}
    _SPEC_WINDOWS = {"rect": 0, "rectangular": 0, "hann": 1}
    _MEAS_SCALE = {"freq": 1e-3, "pkpk": 1e-3, "mean": 1e-3, "rms": 1e-3, "min": 1e-3, "max": 1e-3, "period": 1e-12, "pulse_pos": 1e-12,
                   "pulse_neg": 1e-12, "rise": 1e-12, "fall": 1e-12, "duty": 0.1, "overshoot": 0.1, "shape": 1}

    def _config_tail(self, what, **f):
        """CONFIG with everything kept except the tail fields given (None / missing = keep)."""
        keep8 = 0xFF
        v = lambda k: keep8 if f.get(k) is None else int(f[k])
        head = struct_pack("<BBhHBBIBBBI", 0xFF, 0xFF, 0x7FFF, 0xFFFF, 0xFF, 0xFF, 0xFFFFFFFF, 0xFF, 0xFF, 0xFF, 0xFFFFFFFF)
        n1 = 0xFFFF if f.get("n1") is None else int(f["n1"])
        n2 = 0xFFFF if f.get("n2") is None else int(f["n2"])
        tail = struct_pack("<BBBBBBHBHBBBBBBB", v("on"), v("op"), v("scale"), v("cards"), v("detect"), v("t1"), n1, v("t2"), n2,
                           v("window"), v("source"), v("peaks"), v("trend_popup"), v("tchan"), v("tmeas"), v("popup"))
        # layout from offset 19: math on, op, scale, cards, detect, 24 t1, 25 n1 (u16), 27 t2, 28 n2 (u16), 30 window, 31 source, 32 peaks popup, 33 trend popup, 34 tchan, 35 tmeas, 36 spectrum popup
        r = self.transport.device_request(0x70, head + tail)
        if not r or r[0]:
            raise ValueError(f"{what}: refused by the device (result {r[0] if r else 'none'})")

    def _status(self):
        r = self.transport.device_request(0x71, b"")
        if not r or len(r) < 272:
            raise IOError("device service too old: STATUS has no math / filter / trend fields (length %d)" % len(r or b""))
        return r

    def math_set(self, op="sub", scale="auto", on=True, cards=None, detect=None):
        """Switch the math channel M on (magenta trace) with an operation: 'sub' CH1-CH2, 'add', 'mul' (a x b / 128), 'div' (a x 32 / b), 'diff1' / 'diff2' (d/dt of
        CH1 / CH2, four times the slope in counts per sample) or 'int1' / 'int2' (running sum of the AC part / 16). The inputs are the FILTERED channels. scale: 'auto'
        or a shift -4 .. +4 (M = value x 2^shift, limited to 8 bits); cards: the CH2 cards show M instead of CH2; detect: the recognition (DETECT) analyses M.
        Returns math_info()."""
        if op is not None and op not in self.MATH_OPS:
            raise ValueError(f"math op {op!r}: one of {self.MATH_OPS}")
        sc = None if scale is None else 0 if scale == "auto" else int(scale) + 5
        if sc is not None and not 0 <= sc <= 9:
            raise ValueError("math scale: 'auto' or a shift -4 .. +4")
        self._config_tail("math", on=None if on is None else int(bool(on)), op=None if op is None else self.MATH_OPS.index(op), scale=sc,
                          cards=None if cards is None else int(bool(cards)), detect=None if detect is None else int(bool(detect)))
        return self.math_info()

    def math_off(self):
        """Math channel off (the settings stay)."""
        return self.math_set(op=None, scale=None, on=False)

    def math_info(self):
        """{'on', 'op', 'op_text', 'scale' ('auto' or the shift), 'shift' (in use), 'gain' (2**shift: M = value x gain), 'cards_on_m', 'detect_on_m', 'measurements' (card values of M, stable)}."""
        import struct
        st = self._status()
        on, op, sc, sh, cards, det = struct.unpack_from("<BBBbBB", st, 231)
        f, pp, rms, shape = struct.unpack_from("<QhHB", st, 259)
        return {"on": bool(on), "op": self.MATH_OPS[op] if op < len(self.MATH_OPS) else op, "op_text": self.MATH_OP_TEXT[op] if op < len(self.MATH_OP_TEXT) else "?",
                "scale": "auto" if sc == 0 else sc - 5, "shift": sh, "gain": 2.0 ** sh, "cards_on_m": bool(cards), "detect_on_m": bool(det),
                "freq_hz": f / 1000.0, "pkpk_counts": pp, "rms_counts": rms / 100.0, "shape": ("signal", "sine", "square")[shape] if shape < 3 else shape}

    def math_measurements(self):
        """The table of all stable measurements of M like measurements()['ch1'] (voltages in V of the displayed M, i.e. 40 mV per count; empty values while M is off)."""
        r, struct = self._dev(0x77, [4], "math measurements")
        period_ns, on, shift = struct.unpack_from("<IBb", r, 1)
        out = {"sample_period_ns": period_ns, "math_on": bool(on), "shift": shift}
        pos = 7
        for name in self.MEASUREMENTS:
            fl, n = r[pos], r[pos + 1]
            v, sd = struct.unpack_from("<qI", r, pos + 2)
            out[name] = {"value": v * self._MEAS_SCALE[name], "ok": bool(fl & 1), "unstable": bool(fl & 2), "unresolved": bool(fl & 4), "shown": bool(fl & 8), "spread": sd, "n": n}
            pos += 14
        return out

    def filter_set(self, channel, kind="lowpass", n=8):
        """Digital filter of a channel (1, 2 or 'both') in front of the display, measurements, spectrum and M: 'lowpass' (IIR of the first order, time constant n sample
        periods, 2..256), 'highpass' (signal minus the low-pass), 'median' (3 samples, against single-sample spikes) or 'off'. The raw data in the history, the references and
        the mask test stay unchanged. Returns filter_info()."""
        if kind not in self.FILTER_TYPES:
            raise ValueError(f"filter {kind!r}: one of {self.FILTER_TYPES}")
        if not 2 <= int(n) <= 256:
            raise ValueError("filter n: 2 .. 256 sample periods")
        chans = (1, 2) if channel in ("both", 0) else (int(channel),)
        for c in chans:
            if c not in (1, 2):
                raise ValueError("filter channel: 1, 2 or 'both'")
            self._config_tail("filter", **{("t1" if c == 1 else "t2"): self.FILTER_TYPES.index(kind), ("n1" if c == 1 else "n2"): int(n)})
        return self.filter_info()

    def filter_off(self, channel="both"):
        return self.filter_set(channel, "off")

    def filter_info(self):
        """{'ch1': {'type', 'n', 'cutoff_hz'}, 'ch2': {...}}: n in sample periods; cutoff_hz = 1 / (2 pi n T) of the low-pass (None for off / median)."""
        import struct
        import math
        st = self._status()
        t1, n1, t2, n2 = struct.unpack_from("<BHBH", st, 237)
        per = struct.unpack_from("<I", st, 27)[0]
        out = {}
        for k, t, n in (("ch1", t1, n1), ("ch2", t2, n2)):
            name = self.FILTER_TYPES[t] if t < len(self.FILTER_TYPES) else t
            out[k] = {"type": name, "n": n, "cutoff_hz": 1e9 / (2 * math.pi * n * per) if name in ("lowpass", "highpass") and per and n else None}
        return out

    def spectrum_config(self, window=None, source=None, peaks_popup=None, popup=None):
        """Spectrum settings of the display: window 'hann' / 'rect', source of the peak table 'ch1' / 'ch2' / 'm', the peak table popup and the spectrum popup on / off."""
        w = None if window is None else self._SPEC_WINDOWS[window]
        s_ = None if source is None else self._SPEC_SOURCES[source]
        self._config_tail("spectrum", window=w, source=s_, peaks=None if peaks_popup is None else int(bool(peaks_popup)),
                          popup=None if popup is None else int(bool(popup)))
        import struct
        st = self._status()
        w, src, pk, tr = st[243], st[244], st[245], st[246]
        cost = struct.unpack_from("<I", st, 247)[0]
        return {"window": "hann" if w else "rect", "source": ("ch1", "ch2", "m")[src] if src < 3 else src, "peaks_popup": bool(pk), "trend_popup": bool(tr),
                "popup": bool(st[82] & 2), "cost_us": cost}

    def spectrum_peaks(self, source="ch1", window="hann"):
        """The peak table of the 512 point spectrum of the shown record on the device (0x7a SPEC op 0): the 5 largest peaks with frequency (sub-bin interpolation), level in dB
        relative to the largest and the THD estimate (2nd .. 5th harmonic of the largest peak) in percent. source 'ch1' / 'ch2' / 'm' (the math channel), window 'hann' /
        'rect' (None = the setting of the menu). {'peaks': [{'freq_hz', 'level_db', 'magnitude', 'bin'}], 'thd_percent' (None if not available), 'harmonics', 'bin_hz', ...}"""
        import struct
        src = self._SPEC_SOURCES[source]
        win = 0xFF if window is None else self._SPEC_WINDOWS[window]
        r = self.transport.device_request(0x7a, bytes([0, src, win]))
        if not r:
            raise IOError("spectrum peaks: empty reply (device service too old?)")
        if r[0]:
            raise IOError(f"spectrum peaks: refused (result {r[0]}: {'bad parameter' if r[0] == 1 else 'source not available (M off?)' if r[0] == 2 else 'bad operation'})")
        n, thd_ok, thd, harm, per, bin_mhz = struct.unpack_from("<BBHBIQ", r, 3)
        peaks = []
        for i in range(n):
            f, db, mag, b = struct.unpack_from("<QhHH", r, 20 + 14 * i)
            peaks.append({"freq_hz": f / 1000.0, "level_db": db / 10.0, "magnitude": mag, "bin": b})
        return {"source": ("ch1", "ch2", "m")[r[1]], "window": "hann" if r[2] else "rect", "sample_period_ns": per, "bin_hz": bin_mhz / 1000.0, "harmonics": harm,
                "thd_percent": thd / 100.0 if thd_ok else None, "peaks": peaks}

    def spectrum_bins(self, source="ch1", window="hann", first=0, count=256):
        """The linear magnitudes of the FFT bins first .. first+count-1 (0x7a SPEC op 1; bin k is at k x bin_hz) -> (numpy uint16 array, bin_hz)."""
        import struct
        r = self.transport.device_request(0x7a, struct_pack("<BBBHH", 1, self._SPEC_SOURCES[source], 0xFF if window is None else self._SPEC_WINDOWS[window], first, count))
        if not r or r[0]:
            raise IOError(f"spectrum bins: refused (result {r[0] if r else 'none'})")
        per, bin_mhz = struct.unpack_from("<IQ", r, 7)
        n = struct.unpack_from("<H", r, 5)[0]
        return np.frombuffer(bytes(r[19:19 + 2 * n]), dtype="<u2").copy(), bin_mhz / 1000.0

    def _trend_info(self, r):
        import struct
        chan, meas, n, cap, valid, interval, seq, last, now = struct.unpack_from("<BBHHHIIII", r, 1)
        lo, hi, mean = struct.unpack_from("<qqq", r, 25)
        name = self.MEASUREMENTS[meas] if meas < len(self.MEASUREMENTS) else meas
        k = self._MEAS_SCALE.get(name, 1)
        return {"channel": ("ch1", "ch2", "m")[chan] if chan < 3 else chan, "measurement": name, "count": n, "capacity": cap, "valid": valid, "interval_s": interval / 1000.0,
                "taken": seq, "age_s": (now - last) / 1000.0 if seq else None, "min": lo * k, "max": hi * k, "mean": mean * k}

    def trend_info(self):
        """State of the trend ring: channel, measurement, values in the ring (600 at most: 10 minutes at 1 value per second), usable values, min / max / mean (in the
        units of measurements(): Hz, V, s, %) of the usable values."""
        r, _ = self._dev(0x7b, [0], "trend info")
        return self._trend_info(r)

    def trend_select(self, channel="ch1", measurement="freq"):
        """Choose the channel ('ch1', 'ch2', 'm') and the measurement (one of MEASUREMENTS) of the trend; the ring is emptied when the selection changes."""
        if measurement not in self.MEASUREMENTS:
            raise ValueError(f"trend measurement {measurement!r}: one of {self.MEASUREMENTS}")
        r, _ = self._dev(0x7b, bytes([2, self._SPEC_SOURCES[channel], self.MEASUREMENTS.index(measurement)]), "trend select")
        return self._trend_info(r)

    def trend_clear(self):
        r, _ = self._dev(0x7b, [3], "trend clear")
        return self._trend_info(r)

    def trend_show(self, on=True):
        """The trend popup (300 x 100) on the display."""
        self._config_tail("trend", trend_popup=int(bool(on)))

    def trend_read(self, chunk=200):
        """The values of the ring, oldest first: {'values': numpy float array (NaN where there was no usable value), 'interval_s', 'measurement', 'channel'}."""
        import struct
        info = self.trend_info()
        k = self._MEAS_SCALE.get(info["measurement"], 1)
        vals = []
        while len(vals) < info["count"]:
            r, _ = self._dev(0x7b, struct_pack("<BHH", 1, len(vals), chunk), "trend read")
            got = struct.unpack_from("<H", r, 3)[0]
            if not got:
                break
            for i in range(got):
                ok = r[5 + 9 * i]
                v, = struct.unpack_from("<q", r, 6 + 9 * i)
                vals.append(v * k if ok else float("nan"))
        return {"values": np.array(vals, dtype=float), "interval_s": info["interval_s"], "measurement": info["measurement"], "channel": info["channel"]}

    def measure(self, rec=None, channel=1):
        """Frequency, Vpp, RMS, duty, rise/fall time ... channel 1, 2 or 'both'."""
        rec = self._rec(rec)
        if channel == "both":
            return {"ch1": self.measure(rec, 1), "ch2": self.measure(rec, 2)}
        return ms.measure(rec.channel(channel), rec.period_ns, rec.vdiv[channel - 1], zero=rec.zero_of(channel))

    def fft(self, rec=None, channel=1, window="hann", peaks=6, full=False):
        rec = self._rec(rec)
        x = ms.despike(rec.channel(channel))
        sp = ms.spectrum(x, rec.period_ns, window)
        pk = ms.spectrum_peaks(sp, peaks)
        out = {"window": window, "bin_hz": sp["bin_hz"], "nyquist_hz": 0.5e9 / rec.period_ns, "peaks": pk,
               "thd_pct": ms.thd(sp, pk[0]["freq_hz"]) if pk and pk[0]["freq_hz"] > 0 else None}
        if full:
            keep = slice(None, None, 8)       # 8x zero padding -> one point per FFT bin
            out["freq_hz"], out["amp"], out["db"] = sp["freq_hz"][keep], sp["amp"][keep], sp["db"][keep]
        return out

    def histogram(self, rec=None, channel=1, bins=64):
        rec = self._rec(rec)
        return ms.histogram(rec.channel(channel), bins)

    def insights(self, rec=None):
        """Insight cards from tools/analysis (what is on the channels, buses found, suggested actions)."""
        A = _analysis()
        rec = self._rec(rec)
        cap = A.assist.analyze_capture(self._raw(rec, 1), self._raw(rec, 2) if rec.ch2 is not None else None,
                                       period_ns=rec.period_ns, index=rec.timebase)
        return [i.to_dict() for i in A.assist.build_insights(cap, current_index=rec.timebase)]

    @staticmethod
    def _raw(rec, ch):
        raw = rec.raw1 if ch == 1 else rec.raw2
        return raw if raw is not None else rec.channel(ch)

    _DECODERS = {"uart": "decode_uart", "can": "decode_can", "dmx": "decode_dmx", "ws2812": "decode_ws2812",
                 "onewire": "decode_onewire", "i2c": "decode_i2c", "spi": "decode_spi"}

    def decode(self, protocol="auto", rec=None, channel=1, min_confidence=0.3, **opts):
        """Decode buses.  protocol 'auto' ranks all decoders; otherwise one of uart, can, dmx, ws2812, onewire,
        i2c, spi.  Single-line protocols use ``channel`` (1|2); i2c/spi use both channels (CH1 = SDA/CLK order is
        tried both ways).  Extra opts go to the decoder (e.g. baud=115200).  -> list of result dicts."""
        A = _analysis()
        rec = self._rec(rec)
        a, b = self._raw(rec, 1), self._raw(rec, 2)
        res = []
        if protocol == "auto":
            det = A.buses.detect_buses(a, b, rec.period_ns)
            res = [r for r in A.buses.flat(det) if r.confidence >= min_confidence]
        else:
            from analysis import buses as B
            name = self._DECODERS.get(protocol)
            if name is None:
                raise ValueError(f"unknown protocol {protocol!r}; choose auto or {sorted(self._DECODERS)}")
            fn = getattr(B, name)
            if protocol in ("i2c", "spi"):
                tries = [fn(a, b, rec.period_ns, **opts), fn(b, a, rec.period_ns, **opts)]
                res = [max((r for r in tries if r is not None), key=lambda r: r.confidence, default=None)]
            else:
                x = a if channel == 1 else b
                kw = dict(opts)
                kw["source"] = f"ch{channel}"
                res = [fn(x, rec.period_ns, **kw)]
        out = []
        for r in res:
            if r is None:
                continue
            out.append({"protocol": r.protocol, "label": r.label(), "confidence": round(float(r.confidence), 3),
                        "source": r.source, "variant": r.variant, "params": r.params, "text": r.text,
                        "partial": r.partial, "reasons": r.reasons, "notes": r.notes,
                        "n_frames": len(r.frames), "frames": r.frames[:200]})
        return out

    # setup used when no timebase was configured yet: sample period that resolves the simulator source, edge that starts a message
    SIM_DECODE_TB = {"uart": 15, "can": 14, "dmx": 15, "i2c": 15, "spi": 12, "ws2812": 12}
    SIM_DECODE_SLOPE = {"uart": "fall", "can": "fall", "dmx": "fall", "i2c": "fall", "spi": "rise", "ws2812": "rise"}

    def _history_records(self, n=None):
        """The newest ``n`` records of the device history (all if None), oldest first -> list of Record."""
        count = self.history_info()["count"]
        k = count if n is None else min(int(n), count)
        return [self.history_get(i) for i in range(count - k + 1, count + 1)]

    def decode_long(self, records=20, protocol="auto", channel=None, history=False, can_db=None, timeout_ms=3000,
                    as_object=False, **opts):
        """Stitched decode (tools/analysis/stitch.py): decode a series of records and join them at idle states.

        records: an int (capture that many records now), a list of ``Record`` / dicts, or with ``history=True`` the newest
        ``records`` entries of the device history (None = all; fetched with ``history_get``).  protocol: auto | uart | can | dmx |
        ws2812 | i2c | spi, channel: 1 | 2 | 'pair' | None (detect).  can_db: path / dict of CAN signal names.  Further options go to
        ``stitch_records`` (``idle_chars``, ``uart_mode``, ``dmx_slots``, ``leds``, ``min_conf`` ...).  Records are not gapless:
        every gap is marked as an unseen gap and the result carries the coverage map.
        -> dict (``to_dict()`` of the ``StitchResult``), or the object itself with as_object=True."""
        A = _analysis()
        from analysis import stitch
        if isinstance(records, (list, tuple)):
            recs = list(records)
        elif history:
            recs = self._history_records(records)
        else:
            if self.timebase is None:
                src = getattr(getattr(self.transport, "source", None), "name", None)
                key = protocol if protocol != "auto" else src
                self.configure(timebase=self.SIM_DECODE_TB.get(key, self.DEFAULT_TIMEBASE),
                               trigger={"slope": self.SIM_DECODE_SLOPE.get(key, "rise")})
            recs = self.capture(int(records), raw=True, timeout_ms=timeout_ms, skip_timeouts=True)
        res = stitch.stitch_records(recs, protocol, channel, can_db=can_db, **opts)
        return res if as_object else res.to_dict()

    def find_pattern(self, pattern, rec=None, channel=1, threshold=0.8, bit_ns=None, max_matches=20):
        """Find a pattern in one record.

        pattern: numpy array (template waveform, any scale), a string of '0'/'1' (needs bit_ns: ideal NRZ template),
        or bytes/str text (searched in the decoded stream of a UART/CAN/... decode, needs tools/analysis).
        Waveform matches use normalised cross-correlation; -> list of {index, time_ns (re. trigger), score}."""
        rec = self._rec(rec)
        if isinstance(pattern, (bytes, bytearray)) or (isinstance(pattern, str) and set(pattern) - {"0", "1"}):
            needle = bytes(pattern) if isinstance(pattern, (bytes, bytearray)) else pattern.encode()
            hits = []
            for d in self.decode("auto", rec, min_confidence=0.2):
                txt = d["text"].encode(errors="replace")
                k = txt.find(needle)
                if k >= 0:
                    hits.append({"protocol": d["label"], "offset": k, "confidence": d["confidence"]})
            return hits
        if isinstance(pattern, str):
            if bit_ns is None:
                raise ValueError("a bit string needs bit_ns")
            spb = bit_ns / rec.period_ns
            x = ms.despike(rec.channel(channel))
            lo, hi = np.percentile(x, 0.5), np.percentile(x, 99.5)
            tmpl = np.repeat([float(c) for c in pattern], max(int(round(spb)), 1))
            tmpl = lo + (hi - lo) * tmpl
        else:
            tmpl = np.asarray(pattern, dtype=float)
        x = ms.despike(rec.channel(channel)).astype(float)
        m = len(tmpl)
        if m < 4 or m > len(x):
            raise ValueError("template length must be 4..record length")
        t = tmpl - tmpl.mean()
        tn = np.sqrt((t ** 2).sum())
        if tn == 0:
            raise ValueError("template is flat")
        cs = np.concatenate([[0], np.cumsum(x)])
        cs2 = np.concatenate([[0], np.cumsum(x * x)])
        nwin = len(x) - m + 1
        mean = (cs[m:] - cs[:-m]) / m
        var = (cs2[m:] - cs2[:-m]) - m * mean ** 2
        corr = np.correlate(x, t, mode="valid")
        score = corr / (tn * np.sqrt(np.maximum(var, 1e-9)))
        out = []
        for k in np.argsort(-score):
            if score[k] < threshold or len(out) >= max_matches:
                break
            if all(abs(k - o["index"]) >= m // 2 for o in out):
                out.append({"index": int(k), "time_ns": float((k - rec.trigger_index) * rec.period_ns),
                            "score": round(float(score[k]), 3)})
        return sorted(out, key=lambda o: o["index"])[:nwin]

    def signal_integrity(self):
        """Signal integrity of both channels as the device measured it on calm records (rise / fall separately with N edges, overshoot, ringing, noise, jitter,
        droop, plateau glitches, clipping, crosstalk, hum; each with uncertainty and grade).  Needs the device transport; format: docs/host_api.md section 10."""
        from . import integrity
        if not hasattr(self.transport, "device_request"):
            raise RuntimeError("signal_integrity needs the device (the measurement runs in the scope firmware)")
        return integrity.decode(self.transport.device_request(0x6E, bytes([40, 0])))

    def _condition(self, cond, channel):
        """Turn a condition (callable or string) into f(rec) -> None | reason."""
        if callable(cond):
            def f(r):
                v = cond(r)
                return None if not v else (v if isinstance(v, (str, dict)) else "match")
            return f, getattr(cond, "__name__", "callable")
        c = str(cond).strip()
        if c == "glitch":
            def f(r):
                g = find_glitches(self._raw(r, channel), trigger_index=2022)        # the overshoot of the trigger edge is not a glitch
                return {"glitches": g} if g else None
        elif c == "runt":
            def f(r):
                g = find_runts(self._raw(r, channel))
                return {"runts": g} if g else None
        elif c in ("no_trigger", "forced"):
            def f(r):
                return "forced by auto trigger (no trigger event)" if not r.triggered else None
        elif c.startswith("bytes="):
            needle = c[6:].encode()

            def f(r):
                h = self.find_pattern(needle, r)
                return {"decoded": h} if h else None
        else:
            m = _METRIC_RE.match(c)
            if not m:
                raise ValueError(f"unknown condition {c!r}; use glitch, runt, forced, bytes=TEXT, <metric><|>number "
                                 f"(freq vpp vmean vrms duty edges rise fall overshoot) or a callable")
            key, op, val = _METRIC_KEYS[m.group(1)], m.group(2), float(m.group(3))

            def f(r):
                v = ms.measure(r.channel(channel), r.period_ns, r.vdiv[channel - 1], zero=r.zero_of(channel)).get(key)
                if v is None:
                    return None
                return {key: v} if (v < val if op == "<" else v > val) else None
        return f, c

    def search(self, condition, max_records=200, max_time_s=None, stop_after=1, channel=1, raw=True, timeout_ms=500):
        """Capture records until ``condition`` matches (or the budget is used).  Conditions: 'glitch', 'runt',
        'forced', 'bytes=TEXT', 'freq<1000', 'vpp>120', 'duty<0.3' ... or a callable(rec) -> truthy / dict.
        Records between two acquisitions are missed (dead time ~10 ms on the device).  -> SearchResult"""
        f, label = self._condition(condition, channel)
        t0 = self.clock()
        hits, scanned, to = [], 0, 0
        while scanned + to < max_records:
            if max_time_s is not None and self.clock() - t0 > max_time_s:
                break
            try:
                r = self._acquire_one(raw, timeout_ms)
            except AcquisitionTimeout:
                to += 1
                continue
            scanned += 1
            why = f(r)
            if why:
                hits.append({"record_index": r.index, "time_s": r.timestamp_s, "reason": why, "record": r})
                if len(hits) >= stop_after:
                    break
        return SearchResult(hits, scanned, to, self.clock() - t0, label)

    def _apply(self, param, value):
        if param == "timebase":
            self.configure(timebase=int(value))
        elif param == "level":
            self.configure(trigger={"level": value})
        elif param == "level_v":
            self.configure(trigger={"level_v": value})
        elif param == "slope":
            self.configure(trigger={"slope": value})
        elif param == "mode":
            self.configure(trigger={"mode": value})
        elif param.startswith("sim."):
            if not isinstance(self.transport, SimTransport):
                raise ValueError("sim.* parameters only exist on the simulator")
            self.transport.set_source(**{param[4:]: value})
        else:
            raise ValueError(f"unknown sweep parameter {param!r} (timebase, level, level_v, slope, mode, sim.<option>, "
                             "or pass setter=callable)")

    def sweep(self, param, values, metrics=("freq_hz", "vpp", "duty"), channel=1, records=1, setter=None):
        """Walk ``param`` through ``values``, capture ``records`` records each and tabulate ``metrics`` (median).
        param: timebase | level | level_v | slope | mode | sim.<source option> | any name with setter=f(value)."""
        res = SweepResult(param, list(values), list(metrics))
        for v in values:
            (setter or (lambda val: self._apply(param, val)))(v)
            row = {param: v}
            if param == "timebase":
                row["sample_period_ns"] = self.period_ns
            try:
                recs = self.capture(records, raw=False, timeout_ms=1000)
            except AcquisitionTimeout:
                row.update({m: None for m in metrics})
                row["note"] = "timeout"
                res.rows.append(row)
                continue
            ms_ = [ms.measure(r.channel(channel), r.period_ns, r.vdiv[channel - 1], zero=r.zero_of(channel)) for r in recs]
            for m in metrics:
                vals = [x[m] for x in ms_ if x.get(m) is not None]
                row[m] = float(np.median(vals)) if vals else None
            row["triggered"] = sum(r.triggered for r in recs)
            res.rows.append(row)
        return res

    def watch(self, records=None, duration_s=None, metrics=("freq_hz", "vpp", "duty", "vmean"), tol=0.05, baseline=5,
              channel=1, glitches=True, on_event=None, max_events=1000, timeout_ms=500):
        """Fetch records continuously and report changes against a baseline (median of the first ``baseline``
        records): a metric leaving +-tol (relative; absolute 1 count for level-like metrics) is one 'change'
        event, coming back is a 'recovered' event.  Also reported: 'timeout' (no trigger), 'forced' (auto trigger
        fired without a real trigger), 'glitch'.  Stops after ``records`` records, ``duration_s`` (scope clock) or
        ``max_events``.  -> {"baseline", "events", "records", "elapsed_s"}"""
        if records is None and duration_s is None:
            records = 100
        events, base, hist = [], {}, []
        out_of_range = set()
        t0 = self.clock()
        n = 0

        def emit(ev):
            events.append(ev)
            if on_event:
                on_event(ev)
        while True:
            if records is not None and n >= records:
                break
            if duration_s is not None and self.clock() - t0 >= duration_s:
                break
            if len(events) >= max_events:
                break
            n += 1
            try:
                r = self._acquire_one(True, timeout_ms)
            except AcquisitionTimeout:
                emit({"type": "timeout", "record": n - 1, "time_s": self.clock()})
                continue
            if not r.triggered:
                emit({"type": "forced", "record": r.index, "time_s": r.timestamp_s})
            m = ms.measure(despike(r.channel(channel)), r.period_ns, r.vdiv[channel - 1], zero=r.zero_of(channel))
            if len(hist) < baseline:
                hist.append(m)
                if len(hist) == baseline:
                    for k in metrics:
                        v = [h[k] for h in hist if h.get(k) is not None]
                        base[k] = float(np.median(v)) if v else None
                continue
            for k in metrics:
                b, v = base.get(k), m.get(k)
                if b is None and v is None:
                    continue
                bad = (b is None) != (v is None) or (abs(v - b) > max(tol * abs(b), 1.0 if k in ("vpp", "vmean", "vrms") else 1e-9))
                if bad and k not in out_of_range:
                    out_of_range.add(k)
                    emit({"type": "change", "metric": k, "value": v, "baseline": b, "record": r.index, "time_s": r.timestamp_s})
                elif not bad and k in out_of_range:
                    out_of_range.discard(k)
                    emit({"type": "recovered", "metric": k, "value": v, "baseline": b, "record": r.index, "time_s": r.timestamp_s})
            if glitches:
                g = find_glitches(r.channel(channel))
                if g:
                    emit({"type": "glitch", "glitches": g, "record": r.index, "time_s": r.timestamp_s})
        return {"baseline": base, "events": events, "records": n, "elapsed_s": self.clock() - t0}

    def auto_timebase(self, channel=1, candidates=(12, 15, 18, 21, 9)):
        """Choose a timebase for the signal on ``channel``: scan one index per decade, take the first one that shows
        a regular frequency (then place about 4 periods in the record) or else many edges (then at least ~6 samples
        in the shortest pulse).  Uses tools/analysis' suggestion when it can classify the signal.  The trigger
        keeps its current setting.  -> {"timebase", "reason", "tried"}"""
        keep = self.timebase
        tried = []
        best = None
        for idx in candidates:
            self.timebase = idx
            self._write()
            try:
                r = self._acquire_one(False, 800)
            except AcquisitionTimeout:
                tried.append({"timebase": idx, "result": "timeout"})
                continue
            m = ms.measure(r.channel(channel), r.period_ns)
            tried.append({"timebase": idx, "freq_hz": m["freq_hz"], "edges": m["edges"], "kind": m["kind_hint"]})
            if m["kind_hint"] == "flat":
                continue
            if m["freq_hz"] and m.get("regular", True):
                periods = r.record_ns * m["freq_hz"] * 1e-9
                if periods >= 2 and r.period_ns * m["freq_hz"] * 1e-9 < 0.25:
                    best = (idx, m, r)
                    break
            if best is None and 4 <= m["edges"] <= 800:
                best = (idx, m, r)
        self.timebase = keep
        if best is None:
            return {"timebase": self.DEFAULT_TIMEBASE, "reason": "no signal found, default timebase", "tried": tried}
        idx, m, r = best
        new, reason = idx, None
        try:                                           # tools/analysis knows buses and packet lengths
            A = _analysis()
            cap = A.assist.analyze_capture(self._raw(r, channel), None, period_ns=r.period_ns, index=idx)
            bus = next(iter(A.buses.flat(cap.buses)), None)
            if bus is not None and bus.confidence > 0.7:
                sug = A.assist.suggest_timebase(bus, idx)
                if sug is not None:
                    new, reason = sug.index, f"analysis ({bus.label()}): " + sug.reason
        except Exception:
            pass
        if reason is None and m["freq_hz"] and m.get("regular", True):
            new = _tb.tb_index_for_period(1e9 / m["freq_hz"] * 4 / NSAMP)
            reason = f"{m['freq_hz']:.6g} Hz -> about 4 periods in the record"
        elif reason is None:
            rising, falling, _ = ms.schmitt_edges(r.channel(channel))
            e = np.sort(np.concatenate([rising, falling]))
            if len(e) > 2:
                w = float(np.percentile(np.diff(e), 10)) * r.period_ns        # short pulse width in ns
                new = _tb.tb_index_for_period(max(w / 6, 10))
                reason = f"shortest pulses ~{w:.0f} ns -> about 6 samples each"
            else:
                reason = "few edges, keeping the scan timebase"
        return {"timebase": int(new), "reason": reason, "tried": tried}

    def autodetect(self, candidates=(11, 13, 15, 17, 19, 21), records=2, slope="rise", apply=True, refine=True,
                   timeout_ms=800):
        """Find out what is on the channels and which timebase shows it best.

        Captures ``records`` records (1-2) at every candidate timebase, runs all decoders on them
        (tools/analysis ``autodetect``), picks the timebase with the best confidence / coverage and, with ``refine``,
        also tries the timebase the best card suggests.  With ``apply`` the scope is left configured with the found
        timebase, edge and level (the trigger source is always CH1; ``setting['source']`` names the channel that
        carries the signal).  ``slope`` is the edge used while probing.
        -> {"timebase", "sample_period_ns", "slope", "level", "source", "reason", "agreement", "best", "insights",
        "per_timebase", "applied"}; ``timebase`` is None when nothing recognisable was found (the scope is then
        restored to its previous setting)."""
        A = _analysis()
        keep = (self.timebase, self.slope, self.auto, self.level)
        keep_type = (self.trig_type, self.trig_neg, self.trig_when, self.trig_width_ns)
        recs = {}

        def probe(tb):
            try:
                self.configure(timebase=int(tb), trigger={"type": "edge", "slope": slope, "mode": "auto", "level": "auto"})
                got = self.capture(max(1, min(int(records), 2)), raw=True, timeout_ms=timeout_ms, skip_timeouts=True)
            except AcquisitionTimeout:
                got = []
            if got:
                recs[int(tb)] = got

        for tb in candidates:
            probe(tb)
        res = A.autodetect(recs) if recs else None
        if res is not None and refine and res.best is not None:
            sug = (res.best.action or {}).get("timebase_index")
            if sug is not None and sug not in recs and _tb.TB_MIN <= sug <= 22:
                probe(sug)
                res = A.autodetect(recs)
        out = {"timebase": None, "sample_period_ns": None, "slope": None, "level": None, "source": None,
               "reason": "no signal captured" if res is None else res.reason, "agreement": 0.0, "best": None,
               "insights": [], "per_timebase": [] if res is None else res.per_timebase, "applied": False}
        if res is not None and res.index is not None:
            st = res.setting
            out.update({"timebase": res.index, "sample_period_ns": st["sample_period_ns"], "slope": st["slope"],
                        "level": st["level_counts"], "source": st["source"], "agreement": res.agreement,
                        "best": res.best.to_dict(), "insights": [i.to_dict() for i in res.insights]})
            if apply:
                self.configure(timebase=res.index, trigger={"slope": st["slope"], "mode": "auto", "level": st["level_counts"]})
                out["applied"] = True
        if not out["applied"]:
            self.timebase, self.slope, self.auto, self.level = keep
            self.trig_type, self.trig_neg, self.trig_when, self.trig_width_ns = keep_type
            if keep[0] is not None:
                self._write()
        return out

    def compress(self, rec=None, mode="lossless", channel=1, **kw):
        """Compact bytes for one channel: lossless | minmax (k=16) | edges."""
        rec = self._rec(rec)
        return cz.compress(rec.channel(channel), mode, **kw)

    @staticmethod
    def decompress(buf):
        return cz.decompress(buf)

    def compression_report(self, rec=None, channel=1):
        """Sizes / ratios / error of every mode for one record."""
        rec = self._rec(rec)
        x = rec.channel(channel)
        rows = []
        for label, mode, kw in (("lossless", "lossless", {}), ("minmax:8", "minmax", {"k": 8}),
                                ("minmax:16", "minmax", {"k": 16}), ("minmax:64", "minmax", {"k": 64}),
                                ("edges", "edges", {})):
            z = cz.compress(x, mode, **kw)
            y = cz.decompress(z)
            rows.append({"mode": label, "bytes": len(z), "ratio": round(x.nbytes / len(z), 2),
                         "max_error": int(np.abs(y.astype(int) - x.astype(int)).max()), "lossless": bool((y == x).all())})
        return rows

    def record(self, path, n=10, raw=True, samples="full", skip_timeouts=True):
        """Capture ``n`` records and save them (.npz or .jsonl)."""
        recs = self.capture(n, raw=raw, skip_timeouts=skip_timeouts)
        storage.save(recs, path, samples, meta=self.info())
        return {"path": str(path), "records": len(recs)}

    @staticmethod
    def load(path):
        return storage.load(path)

    def profile_info(self):
        """What the firmware determined about the unit: {state: supported | readonly | unknown | unchecked, reason, fingerprint, profile, name, why, read, ...}.
        `unchecked` / no detail: older firmware or the simulator. Never writes."""
        from . import profile as P
        try:
            st = P.status_profile(self.transport.status_payload())
        except TransportError:
            st = None
        if st is None:
            return {"state": "unchecked", "reason": P.STATE_TEXT["unchecked"], "reason_code": None, "fingerprint": None, "profile": None, "name": None, "why": "", "read": ""}
        try:
            d = P.parse_info(self.transport.device_request(0x6E, b"\x29"))
        except TransportError:
            d = None
        if d:
            return d
        return {**st, "profile": "simulator" if st["reason_code"] == 1 else None, "name": None, "why": "", "read": ""}

    def info(self):
        settings = self.settings()
        p = self.period_ns
        return {"settings": settings, "transport": self.transport.info(), "timebase": self.timebase, "sample_period_ns": p,
                "record_ns": p * NSAMP if p else None, "time_per_div_s": _tb.time_per_div_s(self.timebase) if self.timebase is not None else None,
                "trigger": {"source": "ch1", "slope": "fall" if self.slope else "rise", "mode": "auto" if self.auto else "normal",
                            "level_counts": self.level, "trigger_index": _tb.TRIGGER_INDEX},
                "vdiv": list(self.vdiv), "counts_per_div": _tb.COUNTS_PER_DIV, "samples": NSAMP,
                "stats": dict(self.stats), "tbtrig": _tb.HAVE_TBTRIG,
                "analysis": _have_analysis()}


def _have_analysis():
    try:
        _analysis()
        return True
    except AnalysisMissing:
        return False
