"""Annotations for calm, stable traces: dimension arrows, level lines, edge times, burst markers, decoder bubbles.

``build_annotations`` turns one pair of records into a list of :class:`layout.Ann` (what to show, with a
priority and text variants from long to short); ``layout.place_annotations`` finds the places.  The analysis
itself uses the existing library (``classify.analyze``, ``buses.detect_buses``); only the last step (sample
index -> pixel, counts -> pixel) is integer.  Texts are stabilised: a number changes on the screen only when it
moved by more than its display tolerance (no flickering digits).

Pixel convention: x = (sample - view_start) * 640 / view_len, y = 200 - 2 * counts (grid coordinates).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import classify
from . import signal as sg
from .buses import detect_buses, flat
from .layout import (Ann, Canvas, GRID_H, GRID_W, PX_PER_COUNT, PlaceState, VDIV_MV, Y_ZERO, place_annotations,
                     trace_spans)

# priorities
P_BUS = 96
P_FREQ = 100
P_LEVEL = 90
P_BLOCK = 85
P_GAP = 82
P_MARK = 80
P_PULSE = 80
P_PAUSE = 78
P_BYTES = 75
P_VPP = 70
P_COUNT = 60
P_EDGE = 55
P_OS = 50
P_RMS = 40


@dataclass
class ChannelCtx:
    ch: int = 1
    range_idx: int = 5          # index into VDIV_MV
    position: int = 0           # counts
    probe: int = 1

    @property
    def mv_per_count(self):
        return VDIV_MV[self.range_idx] * self.probe / 25.0

    def volts(self, counts):
        return (counts - self.position) * self.mv_per_count / 1000.0


# formatting
def _sig3(v):
    a = abs(v)
    if a >= 100:
        return f"{v:.0f}"
    if a >= 10:
        return f"{v:.1f}"
    return f"{v:.2f}"


def fmt_time(ns):
    a = abs(ns)
    if a >= 1e9:
        return _sig3(ns / 1e9) + " s"
    if a >= 1e6:
        return _sig3(ns / 1e6) + " ms"
    if a >= 1e3:
        return _sig3(ns / 1e3) + " us"
    return _sig3(ns) + " ns"


def fmt_freq(hz):
    if hz >= 1e6:
        return _sig3(hz / 1e6) + " MHz"
    if hz >= 1e3:
        return _sig3(hz / 1e3) + " kHz"
    return _sig3(hz) + " Hz"


def fmt_volt(v):
    a = abs(v)
    if a >= 1.0:
        return _sig3(v) + " V"
    if a >= 5e-4:
        return f"{v * 1000:.0f} mV" if a >= 0.1 else _sig3(v * 1000) + " mV"
    return "0 V"


class Stabilizer:
    """Keeps the shown value until the measured one moved by more than a tolerance."""

    def __init__(self, rel=0.02):
        self.rel = rel
        self.val = {}

    def num(self, key, v, rel=None, absol=0.0):
        rel = self.rel if rel is None else rel
        old = self.val.get(key)
        if old is None or abs(v - old) > rel * abs(old) + absol:
            self.val[key] = v
        return self.val[key]

    def px(self, key, v, tol=2):
        old = self.val.get(key)
        if old is None or abs(v - old) > tol:
            self.val[key] = v
        return int(self.val[key])


@dataclass
class AutoState:
    """Everything that must survive from frame to frame."""
    place: PlaceState = field(default_factory=PlaceState)
    stab: Stabilizer = field(default_factory=Stabilizer)


@dataclass
class AnnotationSet:
    anns: list
    kinds: dict                  # channel -> signal class or 'bus:<protocol>'
    notes: list = field(default_factory=list)
    infos: dict = field(default_factory=dict)
    buses: list = field(default_factory=list)


# helpers
class View:
    def __init__(self, start=432, length=3200):
        self.start, self.length = start, length

    def x(self, t_samples):
        """Pixel column of a (fractional) sample position, integer arithmetic on 1/16 samples."""
        tq = int(round(t_samples * 16))
        return (tq - self.start * 16) * GRID_W // (self.length * 16)

    def inside(self, px, margin=0):
        return margin <= px < GRID_W - margin


def y_of(counts):
    return int(max(0, min(GRID_H - 1, Y_ZERO - PX_PER_COUNT * int(round(counts)))))


def has_burst(info):
    c = info.get("burst")
    return info.burst is not None and c is not None and c.confidence >= 0.6


def _freq(info):
    m = info.meas
    if m.freq_hz and m.periodic:
        return m.freq_hz
    c = info.best
    if c is not None and c.params.get("freq_hz"):
        return c.params["freq_hz"]
    return info.f0_hz


def is_stable(info):
    """Calm enough for dimension arrows: periodic with little jitter, regular burst, DC."""
    m = info.meas
    if info.kind == "dc":
        return True
    if has_burst(info):
        return True
    if info.kind in ("sine", "triangle", "sawtooth") and info.best.confidence >= 0.6 and _freq(info):
        return True
    if m.periodic and m.freq_hz and (m.jitter_ns is None or m.jitter_ns < 0.03 * m.period_ns):
        return info.kind in ("sine", "square", "pwm", "triangle", "sawtooth", "periodic", "repeating_pattern", "pulse_coded", "ringing")
    return False


def _pick(times, view, margin=12, target=0.3):
    """Index of the first of two consecutive edges whose span lies inside the view, nearest to ``target`` of the
    width (trigger aligned records give the same index every time)."""
    best = None
    for k in range(len(times) - 1):
        a, b = view.x(times[k]), view.x(times[k + 1])
        if a < margin or b > GRID_W - margin or b - a < 6:
            continue
        key = abs(a - int(target * GRID_W))
        if best is None or key < best[0]:
            best = (key, k)
    return None if best is None else best[1]


# per channel
def _levels_anns(out, ch, ctx, lv, digital, stab):
    hi, lo = int(round(lv.high)), int(round(lv.low))
    yh, yl = y_of(hi), y_of(lo)
    th = "H" if digital else "max"
    tl = "L" if digital else "min"
    vh = stab.num(f"{ch}:vh", ctx.volts(hi), 0.015, 0.005)
    vl = stab.num(f"{ch}:vl", ctx.volts(lo), 0.015, 0.005)
    out.append(Ann(f"{ch}:hline_hi", "hline", P_LEVEL, [], y0=yh, ch=ch))
    out.append(Ann(f"{ch}:hline_lo", "hline", P_LEVEL, [], y0=yl, ch=ch))
    out.append(Ann(f"{ch}:hi", "label", P_LEVEL, [f"{th} {fmt_volt(vh)}", fmt_volt(vh)], ax=GRID_W - 2, ay=yh,
                   ch=ch, align="NW"))
    out.append(Ann(f"{ch}:lo", "label", P_LEVEL - 1, [f"{tl} {fmt_volt(vl)}", fmt_volt(vl)], ax=GRID_W - 2, ay=yl,
                   ch=ch, align="SW"))
    return yh, yl


def _channel(ch, x, ctx, info, view, stab, out, notes):
    lv, m, prep = info.prep.levels, info.meas, info.prep
    kind = info.kind
    mvpc = ctx.mv_per_count
    if kind == "dc":
        lvl = int(round(float(np.median(prep.x))))
        v = stab.num(f"{ch}:dc", ctx.volts(lvl), 0.01, 0.003)
        out.append(Ann(f"{ch}:hline_hi", "hline", P_LEVEL, [], y0=y_of(lvl), ch=ch))
        out.append(Ann(f"{ch}:hi", "label", P_LEVEL, [f"DC {fmt_volt(v)}", fmt_volt(v)], ax=GRID_W - 2, ay=y_of(lvl),
                       ch=ch, align="NW"))
        return
    if not lv.usable:
        return
    digital = bool(lv.bimodal)
    yh, yl = _levels_anns(out, ch, ctx, lv, digital, stab)
    hi, lo = int(round(lv.high)), int(round(lv.low))
    stable = is_stable(info)
    # peak to peak (vertical dimension) for everything with a signal
    vpp = stab.num(f"{ch}:vpp", (hi - lo) * mvpc / 1000.0, 0.015, 0.005)
    out.append(Ann(f"{ch}:vpp", "vdim", P_VPP, [f"Vpp {fmt_volt(vpp)}", fmt_volt(vpp)], y0=yh, y1=yl, ch=ch,
                   ax=24, pref_col=24))
    if has_burst(info):
        return
    if not stable:
        notes.append(f"CH{ch}: not stable enough for time dimensions ({kind})")
        return
    ed = prep.edges
    rt, ft = ed.times(True), ed.times(False)
    # period / frequency
    f0 = _freq(info)
    if f0 and len(rt) >= 2:
        k = _pick(rt, view)
        if k is not None:
            x0, x1 = view.x(rt[k]), view.x(rt[k + 1])
            f = stab.num(f"{ch}:f", f0, 0.004)
            T = 1e9 / f
            out.append(Ann(f"{ch}:freq", "dim", P_FREQ, [f"{fmt_freq(f)}  T {fmt_time(T)}", fmt_freq(f), fmt_time(T)],
                           ax=x0, ay=yh, x0=stab.px(f"{ch}:fx0", x0), x1=stab.px(f"{ch}:fx1", x1), ch=ch, side="above"))
    if digital and len(rt) and len(ft):
        # pulse width and pause inside one period (nearer to the middle of the view than the period arrow)
        pairs = [(r, min((f_ for f_ in ft if f_ > r), default=None)) for r in rt]
        pairs = [(r, f_) for r, f_ in pairs if f_ is not None]
        best = None
        for r, f_ in pairs:
            a, b = view.x(r), view.x(f_)
            if a < 12 or b > GRID_W - 12 or b - a < 6:
                continue
            key = abs(a - int(0.5 * GRID_W))
            if best is None or key < best[0]:
                best = (key, r, f_)
        if best is not None:
            _, r, f_ = best
            tH = (f_ - r) * prep.period_ns
            x0, x1 = view.x(r), view.x(f_)
            th = stab.num(f"{ch}:tH", tH, 0.02)
            duty = None
            if m.duty is not None:
                duty = stab.num(f"{ch}:duty", m.duty * 100, 0.02, 0.6)
            txt = [f"tH {fmt_time(th)}  {duty:.0f} %" if duty is not None else f"tH {fmt_time(th)}",
                   f"tH {fmt_time(th)}", fmt_time(th)]
            out.append(Ann(f"{ch}:tH", "dim", P_PULSE, txt, ax=x0, ay=yh, x0=stab.px(f"{ch}:hx0", x0),
                           x1=stab.px(f"{ch}:hx1", x1), ch=ch, side="below"))
            nxt = min((r2 for r2 in rt if r2 > f_), default=None)
            if nxt is not None and view.x(nxt) < GRID_W - 12:
                tL = (nxt - f_) * prep.period_ns
                tl_ = stab.num(f"{ch}:tL", tL, 0.02)
                out.append(Ann(f"{ch}:tL", "dim", P_PAUSE, [f"tL {fmt_time(tl_)}", fmt_time(tl_)], ax=view.x(f_), ay=yl,
                               x0=stab.px(f"{ch}:lx0", view.x(f_)), x1=stab.px(f"{ch}:lx1", view.x(nxt)), ch=ch,
                               side="above"))
    # rise / fall time at the 50 % point of one edge, overshoot at the peak behind a rising edge
    mid_y = y_of((hi + lo) // 2)
    for rising, tns, key in ((True, m.rise_ns, "tr"), (False, m.fall_ns, "tf")):
        if tns is None or not digital:
            continue
        ts = rt if rising else ft
        cand = [t for t in ts if 40 < view.x(t) < GRID_W - 60]
        if not cand:
            continue
        t = min(cand, key=lambda q: abs(view.x(q) - (0.65 if rising else 0.8) * GRID_W))
        v = stab.num(f"{ch}:{key}", 2 * prep.period_ns if m.edge_time_limited else tns, 0.05)
        pre = "<" if m.edge_time_limited else ""
        out.append(Ann(f"{ch}:{key}", "label", P_EDGE, [f"{key} {pre}{fmt_time(v)}"],
                       ax=view.x(t), ay=mid_y, ch=ch, align="SE" if rising else "SW"))
    if digital and m.overshoot_pct and m.overshoot_pct >= 3 and len(rt):
        cand = [t for t in rt if 40 < view.x(t) < GRID_W - 60]
        if cand:
            t = cand[len(cand) // 2]
            i0 = int(t)
            seg = prep.x[i0:i0 + 60]
            ip = int(np.argmax(seg))
            v = stab.num(f"{ch}:os", m.overshoot_pct, 0.1, 1.0)
            out.append(Ann(f"{ch}:os", "label", P_OS, [f"OS {v:.0f} %", f"{v:.0f} %"],
                           ax=view.x(i0 + ip), ay=y_of(float(seg[ip])), ch=ch, align="N"))
    if not digital and m.vrms and kind in ("sine", "triangle", "sawtooth"):
        pass


def _burst(ch, info, view, stab, out, yh, yl, ctx):
    b = info.burst
    if b is None:
        return
    prep = info.prep
    per = prep.period_ns
    segs = [(s, e) for s, e in b.segments]
    vis = [(i, s, e) for i, (s, e) in enumerate(segs) if view.x(e) > 4 and view.x(s) < GRID_W - 4]
    if not vis:
        return
    i, s, e = vis[0]
    x0, x1 = max(2, view.x(s)), min(GRID_W - 3, view.x(e))
    dur = stab.num(f"{ch}:blk", (e - s) * per, 0.03)
    idle = b.idle_level
    yi = y_of(idle) if idle is not None else yh
    ytop = min(yh, yl)
    out.append(Ann(f"{ch}:block", "dim", P_BLOCK, [f"Block {fmt_time(dur)}", fmt_time(dur)], ax=x0, ay=ytop,
                   x0=stab.px(f"{ch}:bx0", x0), x1=stab.px(f"{ch}:bx1", x1), ch=ch, side="above"))
    if not (s < 2):
        out.append(Ann(f"{ch}:bstart", "vline", P_MARK, [], x0=stab.px(f"{ch}:bsx", x0), ch=ch))
        out.append(Ann(f"{ch}:bstart_f", "label", P_MARK, ["Start", "S"], ax=x0, ay=ytop, ch=ch, align="NW"))
    if not (e > prep.n - 3):
        out.append(Ann(f"{ch}:bend", "vline", P_MARK, [], x0=stab.px(f"{ch}:bex", x1), ch=ch))
        out.append(Ann(f"{ch}:bend_f", "label", P_MARK, ["End", "E"], ax=x1, ay=ytop, ch=ch, align="NE"))
    n_edges = int(((prep.edges.t >= s) & (prep.edges.t <= e)).sum())
    out.append(Ann(f"{ch}:nedge", "label", P_COUNT, [f"{n_edges} edges", f"{n_edges}"], ax=(x0 + x1) // 2, ay=ytop,
                   ch=ch, align="N"))
    if len(vis) >= 2:
        i2, s2, e2 = vis[1]
        gap = stab.num(f"{ch}:gap", (s2 - e) * per, 0.03)
        a, c = view.x(e), view.x(s2)
        out.append(Ann(f"{ch}:gap", "dim", P_GAP, [f"Pause {fmt_time(gap)}", fmt_time(gap)], ax=a, ay=yi,
                       x0=stab.px(f"{ch}:gx0", a), x1=stab.px(f"{ch}:gx1", c), ch=ch, side="above"))
    if b.repeat_ns:
        r = stab.num(f"{ch}:rep", b.repeat_ns, 0.03)
        out.append(Ann(f"{ch}:repeat", "label", P_COUNT - 5, [f"every {fmt_time(r)}", fmt_time(r)], ax=GRID_W // 2,
                       ay=yh, ch=ch, align="N"))


# bus bubbles
def _printable(b):
    return chr(b) if 32 <= b < 127 else None


def _bubbles(res, view, period_ns, out, key_prefix):
    """Bubbles (x0, x1, texts) from a decode result; spans are exact for UART and approximate (+- half a bit)
    for the others."""
    spans = []
    p = res.protocol
    bit = res.params.get("bit_ns")
    if not bit:
        return spans
    T = bit / period_ns                                           # samples per bit
    if p == "UART":
        nb = 8 + (1 if "E" in res.variant or "O" in res.variant else 0) + (2 if "N2" in res.variant else 1)
        for f in res.frames:
            a, b = f.t, f.t + (1 + nb) * T
            c = _printable(f.byte)
            tx = ([f"0x{f.byte:02X} '{c}'"] if c else []) + [f"0x{f.byte:02X}", f"{f.byte:02X}"] + ([c] if c else [])
            if not f.ok:
                tx = ["ERR"] + tx[-1:]
            spans.append((a, b, tx))
    elif p == "I2C":
        P = T
        for t in res.frames:
            if t.addr is None:
                continue
            a = t.t + 0.5 * P
            lab = f"{'R' if t.rw else 'W'} 0x{t.addr:02X}" + ("" if t.addr_ack else "!")
            spans.append((a, a + 9 * P, [lab, f"0x{t.addr:02X}", f"{t.addr:02X}"]))
            for k, (d, ack) in enumerate(t.data):
                a2 = a + 9 * P * (k + 1)
                spans.append((a2, a2 + 9 * P, [f"0x{d:02X}" + ("" if ack else "!"), f"{d:02X}"]))
    elif p == "SPI":
        for bu in res.frames:
            first = bu.t if hasattr(bu, "t") else bu.first if hasattr(bu, "first") else None
            if first is None:
                continue
            for k, byte in enumerate(bu.data):
                a = first + (8 * k - 0.5) * T
                spans.append((a, a + 8 * T, [f"0x{byte:02X}", f"{byte:02X}"]))
    elif p == "CAN":
        for fr in res.frames:
            if fr.ident is None:
                continue
            stuff = sorted(fr.stuff_positions)

            def bt(k):
                t = fr.t + k * T
                s = 0
                for sp in stuff:
                    if sp <= t + s * T - 0.25 * T and sp >= fr.t:
                        s += 1
                return fr.t + (k + s) * T
            idbits = 32 if fr.extended else 11
            spans.append((bt(1) - 0.2 * T, bt(1 + idbits), [f"ID 0x{fr.ident:X}", f"0x{fr.ident:X}"]))
            d0 = 39 if fr.extended else 19
            for k, byte in enumerate(fr.data):
                spans.append((bt(d0 + 8 * k) - 0.2 * T, bt(d0 + 8 * k + 8), [f"0x{byte:02X}", f"{byte:02X}"]))
    elif p == "WS2812":
        for fr in res.frames:
            for k, px in enumerate(fr.pixels):
                a = fr.t + 24 * T * k
                spans.append((a, a + 24 * T, ["#%02X%02X%02X" % tuple(px), "LED %d" % k]))
    out_spans = []
    for a, b, tx in spans:
        x0, x1 = view.x(a), view.x(b)
        if x1 < 2 or x0 > GRID_W - 2:
            continue
        out_spans.append((max(0, x0), min(GRID_W - 1, x1), tx, x0 < 0 or x1 > GRID_W - 1))
    return out_spans


def _bus(res, view, period_ns, out, traces_top, stab, bus_idx):
    key = f"bus{bus_idx}"
    sp = _bubbles(res, view, period_ns, out, key)
    rate = res.params.get("bit_ns")
    if res.protocol in ("UART",):
        title = f"UART {1e9 / rate:.0f} Bd {res.variant}"
    elif res.protocol == "I2C" and res.params.get("scl_hz"):
        title = f"I2C {res.params['scl_hz'] / 1e3:.0f} kHz"
    elif res.protocol == "SPI":
        title = f"SPI {res.variant}"
    elif res.protocol == "CAN":
        title = f"CAN {1e9 / rate / 1e3:.0f} kbit/s"
    else:
        title = res.label()
    out.append(Ann(f"{key}:title", "label", P_BUS, [title, res.protocol], ax=4, ay=8, ch=1, align="SE", leader=False))
    n = 0
    for a, b, tx, cut in sp:
        if cut and b - a < 8:
            continue
        a, b = stab.px(f"{key}:b{n}:x0", a, 3), stab.px(f"{key}:b{n}:x1", b, 3)
        out.append(Ann(f"{key}:b{n}", "bubble", P_BYTES, tx, x0=a, x1=b, group=key))
        n += 1
    return n


# entry points
def build_annotations(ch1, ch2, period_ns, ctx1=None, ctx2=None, view=None, state=None, enable=(True, True),
                      bus_min_conf=0.6):
    """List of annotations for the two records (``ch2`` may be None)."""
    view = view or View()
    ctx = (ctx1 or ChannelCtx(1), ctx2 or ChannelCtx(2))
    st = state or AutoState()
    recs = (ch1, ch2)
    out, notes, kinds, infos = [], [], {}, {}
    buses = []
    explained = set()
    if ch1 is not None and ch2 is not None and enable[0] and enable[1]:
        det = detect_buses(np.asarray(ch1), np.asarray(ch2), period_ns)
    elif ch1 is not None and enable[0]:
        det = detect_buses(np.asarray(ch1), np.asarray(ch1) * 0, period_ns)
    elif ch2 is not None and enable[1]:
        det = detect_buses(np.asarray(ch2), np.asarray(ch2) * 0, period_ns)
    else:
        det = {}
    cand = [r for r in flat(det) if r.confidence >= bus_min_conf and r.protocol != "error"] if det else []
    cand = [r for r in cand if r.frames and not r.partial or r.confidence >= 0.85]
    cand.sort(key=lambda r: -r.confidence)
    if cand:
        r = cand[0]
        srcs = ("ch1", "ch2") if r.source == "pair" else (r.source,)
        nb = _bus(r, view, period_ns, out, None, st.stab, 0)
        if nb:
            buses.append(r)
            explained.update(srcs)
            for s in srcs:
                kinds[int(s[-1])] = "bus:" + r.protocol
    for k in (0, 1):
        x = recs[k]
        c = ctx[k]
        if x is None or not enable[k] or f"ch{k + 1}" in explained:
            continue
        info = classify.analyze(np.asarray(x), period_ns)
        infos[k + 1] = info
        kinds[k + 1] = info.kind
        n0 = len(out)
        _channel(k + 1, x, c, info, view, st.stab, out, notes)
        if has_burst(info) and info.prep.levels.usable:
            lv = info.prep.levels
            _burst(k + 1, info, view, st.stab, out, y_of(lv.high), y_of(lv.low), c)
    return AnnotationSet(out, kinds, notes, infos, buses)


def channel_spans(ch1, ch2, view=None, enable=(True, True)):
    """Pixel spans of the traces; single-sample spikes are removed first (they are display artefacts and would
    make the free areas flicker)."""
    view = view or View()
    out = []
    for x, en in zip((ch1, ch2), enable):
        if x is not None and en:
            out.append(trace_spans(np.rint(sg.despike(np.asarray(x))).astype(np.int16), view.start, view.length))
    return out


def annotate_frame(ch1, ch2, period_ns, ctx1=None, ctx2=None, view=None, canvas=None, state=None, measure=None,
                   text_h=10, reserved=(), enable=(True, True)):
    """One call for the whole chain: analyse, rasterise, place.  Returns (AnnotationSet, PlaceResult, spans)."""
    view = view or View()
    st = state or AutoState()
    aset = build_annotations(ch1, ch2, period_ns, ctx1, ctx2, view, st, enable)
    spans = channel_spans(ch1, ch2, view, enable)
    res = place_annotations(spans, aset.anns, canvas or Canvas(), st.place, measure, text_h, reserved)
    return aset, res, spans
