"""WS2812 / SK6812 / WS2811 single-wire LED protocol (800 kHz or 400 kHz, 24 bit, default order GRB)."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import signal as sg
from .base import DecodeResult

RESET_US = 50.0


@dataclass
class LedFrame:
    t: float                        # first rising edge, samples
    bits: int
    pixels: list = field(default_factory=list)     # [(r, g, b)]
    aligned: bool = True            # preceded by a reset gap inside the record (pixel boundaries known)
    complete: bool = True           # followed by a reset gap inside the record
    leftover_bits: int = 0


def decode_ws2812(x, period_ns, prep=None, order="GRB", source="ch1"):
    prep = prep or sg.prepare(x, period_ns)
    lv = prep.levels
    if not (lv.usable and lv.bimodal and len(prep.edges) >= 6):
        return None
    w = prep.wave
    lng = max(w.runs(), key=lambda r: r[1] - r[0])
    if lng[2]:
        w = w.inverted()                            # idle high: inverted level shifter
    rt, ft = w.rising_times(), w.falling_times()
    if len(rt) < 4:
        return None
    n = prep.n
    pns = period_ns
    # pair every rising edge with the next falling edge
    bits_t, highs, periods = [], [], []
    for i, r in enumerate(rt):
        f = ft[ft > r]
        if len(f) == 0:
            break
        nxt = rt[i + 1] if i + 1 < len(rt) else None
        if nxt is not None and nxt < f[0]:
            continue
        bits_t.append(r)
        highs.append((f[0] - r) * pns)
        periods.append(((nxt - r) * pns) if nxt is not None else None)
    highs = np.array(highs)
    if len(highs) < 4:
        return None
    per = np.array([p for p in periods if p is not None])
    inb = per[per < 4000]
    if len(inb) < 3:
        return None
    P = float(np.median(inb))
    in_range = abs(P - 1250) / 1250 < 0.2
    in_range4 = abs(P - 2500) / 2500 < 0.2
    thr = 0.48 * P
    isone = highs > thr
    h0, h1 = highs[~isone], highs[isone]
    sc = 0.0
    reasons = []
    if in_range or in_range4:
        sc += 0.35
        reasons.append(f"bit period {P:.0f} ns ({'800' if in_range else '400'} kHz)")
    frac_ok = np.mean(((highs > 0.2 * P) & (highs < 0.8 * P)))
    if frac_ok > 0.9:
        sc += 0.2
    fine0 = len(h0) == 0 or abs(np.median(h0) - 0.32 * P) < 0.09 * P
    fine1 = len(h1) == 0 or abs(np.median(h1) - 0.64 * P) < 0.09 * P
    if fine0 and fine1:
        sc += 0.2
        reasons.append("high times " + ", ".join(f"{np.median(v):.0f} ns" for v in (h0, h1) if len(v)))
    if len(h0) and len(h1):
        ratio = np.median(h1) / np.median(h0)
        if 1.6 <= ratio <= 2.6:
            sc += 0.1
            reasons.append(f"two high-time clusters, ratio {ratio:.1f}")
    # frames separated by reset gaps
    gaps = []
    for i in range(len(bits_t) - 1):
        f_prev = ft[ft > bits_t[i]][0]
        gaps.append((bits_t[i + 1] - f_prev) * pns / 1e3)
    cut = [i for i, g in enumerate(gaps) if g >= RESET_US]
    if cut:
        sc += 0.1
        reasons.append(f"reset gap >= {RESET_US:.0f} us seen")
    if sc < 0.4:
        return None
    # split into frames
    starts = [0] + [c + 1 for c in cut]
    ends = [c + 1 for c in cut] + [len(bits_t)]
    first_gap = bits_t[0] * pns / 1e3
    last_f = ft[ft > bits_t[-1]]
    last_gap = ((n - last_f[0]) if len(last_f) else 0) * pns / 1e3
    frames = []
    comp = {c: i for i, c in enumerate(order)}
    for si, (s, e) in enumerate(zip(starts, ends)):
        bs = [int(v) for v in isone[s:e]]
        aligned = (si > 0) or first_gap >= RESET_US
        complete = (si < len(starts) - 1) or last_gap >= RESET_US
        px = []
        nb = len(bs) // 24 * 24
        for j in range(0, nb, 24):
            vals = [int("".join(map(str, bs[j + 8 * k:j + 8 * k + 8])), 2) for k in range(3)]
            px.append((vals[comp["R"]], vals[comp["G"]], vals[comp["B"]]))
        lf = LedFrame(float(bits_t[s]), len(bs), px, aligned, complete, len(bs) - nb)
        lf.bits_raw = bs                            # not a dataclass field (not serialised): lets stitch.py re-group from the end
        frames.append(lf)
    npix = sum(len(f.pixels) for f in frames)
    partial = any(not (f.aligned and f.complete) or f.leftover_bits for f in frames)
    notes = []
    if partial:
        notes.append("record does not cover a whole frame: pixel list is a window "
                     + ("(start unknown, colour channels may be shifted)" if any(not f.aligned for f in frames) else ""))
    proto = "WS2812" if in_range else ("WS2811 400k" if in_range4 else "WS2812-like")
    text = f"{npix} LED(s): " + " ".join("#%02X%02X%02X" % p for f in frames for p in f.pixels[:16])
    return DecodeResult("WS2812", float(min(sc, 0.98)), reasons,
                        {"bit_ns": P, "bit_period_ns": P, "n_pixels": npix, "order": order, "t0h_ns": float(np.median(h0)) if len(h0) else None,
                         "t1h_ns": float(np.median(h1)) if len(h1) else None,
                         "pixels": [p for f in frames for p in f.pixels]},
                        frames, text, partial, notes, source, proto)
