"""Insights (cards with device actions) and the automatic timebase suggestion.

``analyze_capture`` runs signal classification and bus detection on one 2-channel record,
``build_insights`` turns the result into a list of :class:`Insight` cards ``{id, title, lines, severity,
action}``.  ``action`` describes the device setup (trigger, timebase index, zoom window) the UI may apply
with one key press; this module never touches hardware.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import classify as cl
from . import signal as sg
from .buses import detect_buses

TB_MIN, TB_MAX_RT = 9, 22        # real-time timebases that are understood
TB_MAX = 31
NSAMP = sg.RECORD_LEN
TRIGGER_INDEX = sg.TRIGGER_INDEX
STRONG_BUS = 0.6                 # a decoded bus at least this confident outranks every generic signal card


def tb_ps(idx):
    """Time per division in ps (same formula as tools/tbtrig.py, duplicated to stay hardware independent)."""
    return 2000 * (1, 2, 4)[idx % 3] * 10 ** (idx // 3)


def tb_sample_period_ns(idx):
    return (tb_ps(idx) // 2_000_000) * 10


def tb_index_for_period(period_ns):
    """Timebase index whose sample period is closest (log scale) to ``period_ns``."""
    return min(range(TB_MIN, TB_MAX + 1), key=lambda i: abs(np.log(tb_sample_period_ns(i) / period_ns)))


# timebase suggestion
@dataclass
class TimebaseSuggestion:
    index: int
    sample_period_ns: float
    record_ns: float
    reason: str
    periods_visible: float | None = None
    samples_per_period: float | None = None
    samples_per_bit: float | None = None
    fits: bool = True                 # the wanted structure (periods / packet) fits the record
    resolved: bool = True             # enough samples per period / bit

    def to_dict(self):
        return dict(self.__dict__)


def _hint(info, key):
    if isinstance(info, dict):
        return info.get(key)
    v = getattr(info, key, None)
    if v is None and hasattr(info, "params"):
        v = info.params.get(key)
    return v


def suggest_timebase(info, current_index=None, min_index=TB_MIN, max_index=TB_MAX_RT):
    """Choose a timebase index for a signal.

    ``info`` is a :class:`classify.SignalInfo`, a :class:`base.DecodeResult` or a dict with any of
    ``period_ns`` (periodic signal), ``packet_ns`` (burst / block length), ``bit_ns`` (shortest bit),
    ``feature_ns`` (period of the fastest feature, e.g. ringing), ``window_ns`` (length of an event to show).

    * bit known: slowest index with >= 8 samples per bit (minimum 4), then slower while a packet does not fit
    * packet known: fastest index that shows the whole packet with 20 % margin
    * period known: 2..5 periods in the record (closest to 3.5), at least 8 samples per period if possible
    * feature known: slowest index with >= 8 samples per cycle that is not slower than ``current_index``
    Returns None if nothing is known."""
    period = _hint(info, "period_ns")
    packet = _hint(info, "packet_ns")
    bit = _hint(info, "bit_ns")
    feat = _hint(info, "feature_ns")
    win = _hint(info, "window_ns")
    rng = range(min_index, max_index + 1)
    P = {i: tb_sample_period_ns(i) for i in rng}

    def mk(i, reason, **kw):
        p = P[i]
        s = TimebaseSuggestion(i, p, p * NSAMP, reason)
        if period:
            s.periods_visible = p * NSAMP / period
            s.samples_per_period = period / p
        if bit:
            s.samples_per_bit = bit / p
            s.resolved = bit / p >= 4
        if packet:
            s.fits = p * NSAMP >= packet * 1.1
        for k, v in kw.items():
            setattr(s, k, v)
        return s

    if bit:
        ok8 = [i for i in rng if bit / P[i] >= 8]
        ok4 = [i for i in rng if bit / P[i] >= 4]
        if ok8:
            i = max(ok8)
            why = f"slowest timebase with >= 8 samples per bit ({bit / P[i]:.1f})"
        elif ok4:
            i = max(ok4)
            why = f"only {bit / P[i]:.1f} samples per bit possible"
        else:
            i = min(rng)
            why = f"bit time {bit:.0f} ns is below 4 samples even at the fastest timebase"
        if packet:
            while P[i] * NSAMP < packet * 1.1 and i + 1 <= max(ok4 or [i]):
                i += 1
                why = f"slower to fit the {packet / 1e3:.1f} us packet ({bit / P[i]:.1f} samples per bit)"
        return mk(i, why)
    if packet:
        fit = [i for i in rng if P[i] * NSAMP >= packet * 1.2]
        i = min(fit) if fit else max(rng)
        return mk(i, "fastest timebase that shows the whole packet" if fit else "packet longer than the slowest record")
    if period:
        ok = [i for i in rng if 2 <= P[i] * NSAMP / period <= 5]
        if ok:
            i = min(ok, key=lambda j: abs(np.log(P[j] * NSAMP / period / 3.5)))
            why = f"{P[i] * NSAMP / period:.1f} periods in the record"
        else:
            i = min(rng, key=lambda j: abs(np.log(P[j] * NSAMP / period / 3.5)))
            why = f"no timebase gives 2..5 periods; closest has {P[i] * NSAMP / period:.1f}"
        s = mk(i, why)
        s.resolved = period / P[i] >= 8
        if not s.resolved:
            s.reason += f" (only {period / P[i]:.1f} samples per period)"
        return s
    if feat:
        ok = [i for i in rng if feat / P[i] >= 8]
        i = max(ok) if ok else min(rng)
        if current_index is not None and current_index in P and i > current_index:
            i = current_index
        s = mk(i, f"{feat / P[i]:.1f} samples per cycle of the fastest feature")
        s.resolved = feat / P[i] >= 5
        if win:
            s.fits = P[i] * NSAMP >= win
        return s
    if win:
        i = min([j for j in rng if P[j] * NSAMP >= 4 * win] or [max(rng)])
        return mk(i, "shows the event with margin")
    return None


# capture analysis
@dataclass
class CaptureAnalysis:
    period_ns: float
    index: int | None
    channels: dict
    buses: dict
    n: int = NSAMP


def analyze_capture(ch1, ch2=None, period_ns=None, index=None, decode=True):
    """Classify both channels and look for buses.  Give ``period_ns`` or the timebase ``index``."""
    if period_ns is None:
        if index is None:
            raise ValueError("period_ns or index required")
        period_ns = tb_sample_period_ns(index)
    chans = {}
    preps = {}
    for name, x in (("ch1", ch1), ("ch2", ch2)):
        if x is not None:
            p = sg.prepare(x, period_ns)
            preps[name] = p
            chans[name] = cl.analyze(x, period_ns, prep=p)
    buses = detect_buses(ch1, ch2, period_ns, preps.get("ch1"), preps.get("ch2")) if decode else {"ch1": [], "ch2": [], "pair": []}
    return CaptureAnalysis(period_ns, index, chans, buses, len(ch1))


# insights
@dataclass
class Insight:
    id: str
    title: str
    lines: list
    severity: str               # "good", "info", "warn", "error"
    action: dict | None = None
    confidence: float = 0.0
    source: str = ""
    rank: float | None = None                    # sort key (default: confidence); decoded buses rank above generic cards
    data: dict = field(default_factory=dict)     # machine readable: {"kind": "bus"|signal kind, "protocol", "params" ...}

    def to_dict(self):
        return {"id": self.id, "titel": self.title, "title": self.title, "zeilen": self.lines, "lines": self.lines,
                "severity": self.severity, "aktion": self.action, "action": self.action,
                "confidence": self.confidence, "source": self.source, "data": self.data}


def _f(hz):
    if hz >= 1e6:
        return f"{hz / 1e6:.3f} MHz" if hz < 100e6 else f"{hz / 1e6:.1f} MHz"
    if hz >= 1e3:
        return f"{hz / 1e3:.3f} kHz"
    return f"{hz:.2f} Hz"


def _t(ns):
    if ns >= 1e6:
        return f"{ns / 1e6:.3g} ms"
    if ns >= 1e3:
        return f"{ns / 1e3:.3g} us"
    return f"{ns:.3g} ns"


def _trigger(info, slope, source, mode="edge", level=None, auto=False, **kw):
    if level is None:
        lv = info.prep.levels if info is not None else None
        level = lv.mid if lv is not None and (lv.bimodal or lv.usable) else 0.0
    d = {"source": source.upper(), "mode": mode, "slope": slope, "level_counts": int(round(level)), "auto": auto}
    d.update(kw)
    return d


def _window(index_now, p_new, start_off_ns, length_ns):
    """Zoom window in samples of a record at sample period p_new, positions relative to the trigger point."""
    start = int(round(TRIGGER_INDEX + start_off_ns / p_new))
    length = int(round(length_ns / p_new))
    start = max(0, start)
    length = max(16, min(length, NSAMP - start))
    return {"start": start, "length": length}


def _action(trigger=None, tb=None, zoom=None, note=None):
    a = {}
    if trigger is not None:
        a["trigger"] = trigger
    if tb is not None:
        a["timebase_index"] = tb.index
        a["sample_period_ns"] = tb.sample_period_ns
        a["timebase_reason"] = tb.reason
    if zoom is not None:
        a["zoom"] = zoom
    if note:
        a["note"] = note
    return a


def _bus_insight(cap, r):
    src = r.source
    name = r.protocol
    params = r.params
    # trigger channel / level
    chname = src if src in ("ch1", "ch2") else "ch1"
    ch_info = cap.channels.get(chname)
    slope = "fall"
    if name == "I2C":
        chname = "ch1" if "ch1=SDA" in params.get("order", "") else "ch2"
        ch_info = cap.channels.get(chname)
    elif name == "SPI":
        chname = "ch1" if "ch1=CLK" in params.get("order", "") else "ch2"
        ch_info = cap.channels.get(chname)
        slope = "rise" if cap.channels[chname].prep.wave.init is False else "fall"
    elif name == "WS2812":
        slope = "rise"
    elif name in ("UART", "CAN") and params.get("idle_low"):
        slope = "rise"
    if name == "UART":
        title = f"UART {params['baud']:.0f} Bd {params['format']}"
        if r.text:
            t = r.text if len(r.text) <= 28 else r.text[:27] + "…"
            title += f': "{t}"'
        if r.variant.startswith("RS-"):
            title = title.replace("UART", f"UART ({r.variant.split()[0]})", 1)
    elif name == "CAN":
        ids = params.get("ids") or []
        rate = params["bitrate"]
        rs = f"{rate / 1e3:g} kbit/s" if rate < 1e6 else f"{rate / 1e6:g} Mbit/s"
        title = f"CAN {rs}" + (f" ID 0x{ids[0]:X}" if ids else "") + (f" (+{len(ids) - 1} more IDs)" if len(ids) > 1 else "")
    elif name == "WS2812":
        title = f"{r.variant or 'WS2812'}: {params['n_pixels']} LED(s) decoded"
    elif name == "DMX512":
        title = f"DMX512: start code {params.get('start_code', 0):02X}, {params.get('n_slots', 0)} slot(s)" \
            if params.get("start_code") is not None else "DMX512 (break seen)"
    elif name == "I2C":
        a = params.get("addresses") or []
        f = params.get("scl_hz")
        title = "I2C" + (f" {f / 1e3:.0f} kHz" if f else "") + (": " + ", ".join(f"0x{x:02X}" for x in a[:4]) if a else "")
    elif name == "SPI":
        title = f"SPI mode {params['mode']}, {params['clock_hz'] / 1e6:.3g} MHz"
    else:
        title = f"{name}: {r.text[:30]}"
    lines = list(r.reasons)
    if r.text and name != "UART":
        lines.append(r.text if len(r.text) < 90 else r.text[:89] + "…")
    if name == "UART" and r.text:
        lines.append(f'text: "{r.text if len(r.text) < 80 else r.text[:79] + "…"}"')
    if r.partial:
        lines.append("partial: the record cuts the message (" + "; ".join(r.notes[:1]) + ")" if r.notes else "partial record")
    sev = "good" if r.confidence >= 0.8 and not r.partial else "info"
    if r.confidence < 0.4:
        sev = "warn"
    bit = params.get("bit_ns")
    tb = suggest_timebase({"bit_ns": bit, "packet_ns": params.get("frame_ns")}) if bit else None
    trig = _trigger(ch_info, slope, chname) if ch_info is not None else None
    if name == "DMX512":
        trig = {"source": chname.upper(), "mode": "pulse", "polarity": "negative", "min_width_us": 80, "auto": False}
    elif name == "1-Wire":
        trig = {"source": chname.upper(), "mode": "edge", "slope": "fall", "level_counts": trig["level_counts"] if trig else 0, "auto": False}
    data = {"kind": "bus", "protocol": name, "variant": r.variant, "partial": bool(r.partial),
            "params": {k: v for k, v in params.items() if isinstance(v, (int, float, str, bool, list, tuple, type(None)))}}
    ins = Insight(f"{src}.{name.lower()}", title, lines, sev, _action(trig, tb), r.confidence, src, data=data)
    ins.rank = r.confidence + (1.0 if r.confidence >= STRONG_BUS else 0.0)
    return ins


def build_insights(cap: CaptureAnalysis, current_index=None, min_conf=0.4):
    """Cards for the analyzer screen, most important first."""
    cur = current_index if current_index is not None else cap.index
    out = []
    p = cap.period_ns
    # buses
    seen = set()
    allb = sorted((r for key in ("pair", "ch1", "ch2") for r in cap.buses.get(key, [])), key=lambda r: -r.confidence)
    for r in allb:
        ident = (r.protocol, r.text)
        if r.confidence >= min_conf and ident not in seen and sum(1 for i in out if i.source == r.source) < 2:
            seen.add(ident)
            out.append(_bus_insight(cap, r))
    top_bus = max((i.confidence for i in out), default=0.0)
    explained = set()
    decoded = set()                      # channels with any plausible decode (>= 0.4)
    for key in ("pair", "ch1", "ch2"):
        for r in cap.buses.get(key, []):
            chs = {"ch1", "ch2"} if key == "pair" else {key}
            if r.confidence >= STRONG_BUS:
                explained |= chs
            if r.confidence >= 0.4:
                decoded |= chs
    # per channel signal cards
    for name, info in cap.channels.items():
        lv = info.prep.levels
        tag = name.upper()
        raw = info.prep.raw
        if np.mean((raw >= 127) | (raw <= -127)) > 0.01:
            out.append(Insight(f"{name}.clipping", f"{tag}: signal clipped", [f"{np.mean((raw >= 127) | (raw <= -127)) * 100:.1f} % of samples at the ADC limit",
                                                                              "reduce sensitivity (V/div) or the offset"], "warn", None, 0.9, name))
        for c in info.candidates:
            if c.confidence < min_conf:
                continue
            if name in explained and c.kind in ("burst", "repeating_pattern", "digital_data", "step", "pulse_coded"):
                continue
            ins = None
            k = c.kind
            if k == "dc":
                ins = Insight(f"{name}.dc", f"{tag}: DC level {c.params['level']:+.0f} counts ({c.params['level'] / sg.COUNTS_PER_DIV:+.2f} div)",
                              c.reasons + (["signal is below 0.5 div: use a more sensitive V/div to see detail"] if c.params["pp"] < 12 and abs(c.params["level"]) < 12 else []),
                              "info", None, c.confidence, name)
            elif k in ("sine", "square", "pwm", "triangle", "sawtooth"):
                f = c.params["freq_hz"]
                jit = info.meas.jitter_ns
                stable = (jit is None or jit * 1e-9 * f < 0.01) if k in ("square", "pwm") else True
                nm = {"sine": "sine", "square": "square wave", "pwm": "PWM", "triangle": "triangle", "sawtooth": "sawtooth"}[k]
                title = (f"{tag}: stable frequency {_f(f)}" if stable else f"{tag}: frequency {_f(f)} (jittery)") + f", {nm}"
                lines = list(c.reasons)
                if k == "pwm":
                    lines.insert(1, f"duty cycle {c.params['duty'] * 100:.1f} %")
                m = info.meas
                if m.rise_ns is not None and k in ("square", "pwm"):
                    lines.append(f"rise {_t(m.rise_ns)}, fall {_t(m.fall_ns or 0)}" + (" (limited by sample rate)" if m.edge_time_limited else ""))
                if k == "sine" and c.params.get("thd") is not None:
                    lines.append(f"THD estimate {c.params['thd'] * 100:.1f} %")
                tb = suggest_timebase({"period_ns": 1e9 / f}, cur)
                slope = "rise"
                trig = _trigger(info, slope, name, level=lv.mid if lv.bimodal else float(np.mean(info.prep.x)))
                ins = Insight(f"{name}.{k}", title, lines, "good" if c.confidence >= 0.8 and stable else "info",
                              _action(trig, tb), c.confidence, name)
            elif k == "ringing":
                ring = info.ring
                title = f"{tag}: ringing {_f(ring.freq_hz)}, {ring.overshoot_pct:.0f} % overshoot"
                lines = list(c.reasons)
                if ring.undershoot_pct >= 5:
                    lines.append(f"first undershoot {ring.undershoot_pct:.0f} %")
                lines.append(f"settles to 2 % after {_t(ring.settle_samples * p)}")
                if ring.overshoot_pct >= 30:
                    lines.append("strong overshoot: check probe ground lead / termination / source impedance")
                tb = suggest_timebase({"feature_ns": 1e9 / ring.freq_hz, "window_ns": (ring.settle_samples + 4) * p}, cur)
                pn = tb.sample_period_ns if tb else p
                zoom = _window(cur, pn, -3 * p, (ring.peak_index - ring.edge_index + ring.settle_samples + 6) * p)
                trig = _trigger(info, "rise" if ring.edge_rising else "fall", name, level=lv.mid)
                sev = "warn" if ring.overshoot_pct >= 20 else "info"
                ins = Insight(f"{name}.ringing", title, lines, sev, _action(trig, tb, zoom, "trigger on the ringing edge, zoom on the decay"),
                              c.confidence, name)
            elif k == "burst":
                b = info.burst
                title = f"{tag}: {b.n_bursts} burst(s) of {_t(b.burst_ns)}" + (f", every {_t(b.repeat_ns)}" if b.repeat_ns else "")
                lines = list(c.reasons)
                if c.params.get("partial"):
                    lines.append("partial: burst touches the record border")
                tb = suggest_timebase({"packet_ns": b.burst_ns}, cur)
                slope = "rise"
                if lv.bimodal and b.idle_level is not None:
                    slope = "rise" if abs(b.idle_level - lv.low) < abs(b.idle_level - lv.high) else "fall"
                    level = lv.mid
                else:
                    level = (b.idle_level if b.idle_level is not None else 0) + max(6.0, 5 * lv.noise)
                trig = _trigger(info, slope, name, level=level)
                zoom = _window(cur, tb.sample_period_ns if tb else p, -3 * p, b.burst_ns * 1.1)
                ins = Insight(f"{name}.burst", title, lines, "info", _action(trig, tb, zoom), c.confidence, name)
            elif k == "repeating_pattern":
                pt = info.pattern
                title = f"{tag}: repeating block every {_t(pt.period_ns)}"
                tb = suggest_timebase({"packet_ns": pt.period_ns}, cur)
                trig = _trigger(info, "rise" if info.prep.edges.rising[0] else "fall", name, level=lv.mid)
                ins = Insight(f"{name}.pattern", title, list(c.reasons), "info", _action(trig, tb), c.confidence, name)
            elif k == "pulse_coded":
                f = c.params["freq_hz"]
                tb = suggest_timebase({"bit_ns": 1e9 / f}, cur)
                ins = Insight(f"{name}.pulse_coded", f"{tag}: pulse-width-coded data at {_f(f)}", list(c.reasons), "info",
                              _action(_trigger(info, "rise", name), tb), c.confidence, name)
            elif k == "noise":
                ins = Insight(f"{name}.noise", f"{tag}: noise-like signal", list(c.reasons), "info", None, c.confidence, name)
            elif k == "glitches":
                g = info.glitches
                runts = [x for x in g if x.pulse]
                title = f"{tag}: {len(runts)} runt pulse(s)" if runts else f"{tag}: {len(g)} single-sample outlier(s)"
                lines = list(c.reasons)
                lines.append("short pulses are real glitches (set a pulse-width trigger)" if runts else
                             "single samples far from both neighbours: on a flat line capture spikes; on a signal with edges they are mostly real points of an edge or of ringing (see the signal integrity values)")
                trig = None
                if runts:
                    trig = {"source": name.upper(), "mode": "pulse", "polarity": "positive", "max_width_ns": 3 * p, "auto": False}
                ins = Insight(f"{name}.glitches", title, lines, "warn" if runts else "info", _action(trig), c.confidence, name)
            elif k == "digital_data" and top_bus < 0.5:
                bn = c.params.get("bit_ns")
                tb = suggest_timebase({"bit_ns": bn}, cur) if bn else None
                ins = Insight(f"{name}.digital", f"{tag}: digital data, shortest pulse {_t(bn) if bn else '?'}", list(c.reasons),
                              "info", _action(_trigger(info, "fall", name), tb), c.confidence, name)
            elif k == "step":
                ins = Insight(f"{name}.step", f"{tag}: single transition", list(c.reasons), "info",
                              _action(_trigger(info, "rise" if info.prep.edges.rising[0] else "fall", name)), c.confidence, name)
            if ins is not None:
                ins.rank = c.confidence * (0.3 if k == "dc" else 1.0) - (0.5 if name in explained else 0.0) \
                    + (0.3 if k == "ringing" and c.confidence >= 0.7 else 0.0)
                if k == "glitches" and runts and name not in decoded:
                    ins.rank = max(ins.rank, 0.96 + 0.01 * min(len(runts), 4))        # narrow pulses on a digital signal     # a diagnosis outranks "stable frequency"
                ins.data = {"kind": k, "bimodal": bool(lv.bimodal),
                            "params": {a: b for a, b in c.params.items() if isinstance(b, (int, float, str, bool, type(None)))}}
                out.append(ins)
    out.sort(key=lambda i: -(i.rank if i.rank is not None else i.confidence))
    return out
