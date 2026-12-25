"""Signal classification with confidence (DC, sine, square/PWM, triangle/saw, noise, burst, ringing,
glitches, repeating blocks).

``analyze(x, period_ns)`` returns a :class:`SignalInfo`; ``info.candidates`` is sorted by confidence.
Confidence is a ranking score in 0..1, not a probability (>= 0.8 sure, >= 0.4 plausible).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import signal as sg


@dataclass
class Candidate:
    kind: str
    confidence: float
    reasons: list = field(default_factory=list)
    params: dict = field(default_factory=dict)

    def __repr__(self):
        return f"Candidate({self.kind!r}, {self.confidence:.2f}, {self.reasons}, {self.params})"


@dataclass
class RingInfo:
    freq_hz: float
    tau_ns: float               # envelope decay time constant
    zeta: float                 # damping ratio
    overshoot_pct: float        # first peak beyond the plateau, % of the swing
    undershoot_pct: float       # first trough below the plateau, % of the swing (0 if none)
    n_edges: int                # edges that showed ringing
    n_edges_total: int
    cycles: float               # visible cycles of the ringing
    samples_per_cycle: float
    peak_index: float           # sample index of the first peak after the typical edge
    edge_index: float
    edge_rising: bool
    settle_samples: float       # time from the first peak until the envelope is below 2 % of the swing
    spread: float               # relative spread of the frequency over edges


@dataclass
class BurstInfo:
    segments: list              # [(start, end)] in samples
    n_bursts: int
    burst_ns: float
    idle_fraction: float
    repeat_ns: float | None     # distance between burst starts (if regular)
    cut_start: bool             # record starts inside a burst
    cut_end: bool
    idle_level: float | None = None


@dataclass
class PatternInfo:
    period_samples: float
    period_ns: float
    repeats: float
    edges_per_period: int
    match_fraction: float
    ac_peak: float


@dataclass
class SignalInfo:
    prep: sg.Prepared
    meas: sg.Measurements
    candidates: list
    glitches: list
    ring: RingInfo | None = None
    burst: BurstInfo | None = None
    pattern: PatternInfo | None = None
    f0_hz: float | None = None
    bit_grid: sg.BitGrid | None = None
    notes: list = field(default_factory=list)

    @property
    def best(self):
        return self.candidates[0] if self.candidates else None

    @property
    def kind(self):
        return self.best.kind if self.best else "unknown"

    def get(self, kind):
        for c in self.candidates:
            if c.kind == kind:
                return c
        return None

    # hints for the timebase chooser (all in ns, None if unknown)
    @property
    def period_ns(self):
        """Period of a periodic signal."""
        c = self.get("sine") or self.get("square") or self.get("pwm") or self.get("triangle") or self.get("sawtooth")
        if c is not None and c.params.get("freq_hz"):
            return 1e9 / c.params["freq_hz"]
        return None

    @property
    def packet_ns(self):
        if self.burst is not None:
            return self.burst.burst_ns
        if self.pattern is not None:
            return self.pattern.period_ns
        return None

    @property
    def bit_ns(self):
        if self.bit_grid is not None and self.period_ns is None:
            return self.bit_grid.T * self.prep.period_ns
        return None

    @property
    def feature_ns(self):
        return 1e9 / self.ring.freq_hz if self.ring is not None else None

    @property
    def window_ns(self):
        if self.ring is not None:
            return (self.ring.settle_samples + 2) * self.prep.period_ns
        return None

    def summary(self):
        return {"kind": self.kind,
                "candidates": [(c.kind, round(c.confidence, 2)) for c in self.candidates],
                "freq_hz": self.f0_hz, "period_ns": self.period_ns, "packet_ns": self.packet_ns,
                "bit_ns": self.bit_ns}


# template fits (sine / triangle / sawtooth)
def _trim_rms(res, keep=0.97):
    """rms of the smallest ``keep`` fraction of |res| (ignores a few samples at discontinuities / spikes)."""
    a = np.sort(np.abs(res))
    k = max(1, int(len(a) * keep))
    return float(np.sqrt(np.mean(a[:k] ** 2)))


def _sine_fit(y, f0, nper):
    n = len(y)
    t = np.arange(n)
    yc = y - y.mean()

    def solve(f):
        w = 2 * np.pi * f
        A = np.column_stack([np.cos(w * t), np.sin(w * t), np.ones(n)])
        sol, *_ = np.linalg.lstsq(A, y, rcond=None)
        r = y - A @ sol
        return float(r @ r), sol

    span = 0.35 / max(nper, 1.0)
    best = min(((solve(f)[0], f) for f in f0 * (1 + np.linspace(-span, span, 41))))
    step = 2 * span / 40 * f0
    best = min(((solve(f)[0], f) for f in best[1] + np.linspace(-step, step, 21)))
    ss, sol = solve(best[1])
    w = 2 * np.pi * best[1]
    res = y - (sol[0] * np.cos(w * t) + sol[1] * np.sin(w * t) + sol[2])
    return best[1], _trim_rms(res) / (yc.std() + 1e-9), float(np.hypot(sol[0], sol[1]))


def _tri(ph):
    return 4 * np.abs(ph - 0.5) - 1


def _saw(ph):
    return 2 * ph - 1


def _template_fit(y, f, shape):
    """Best LS match of shape(f*t + phase); returns (relative residual, sign of the amplitude)."""
    n = len(y)
    t = np.arange(n)
    yc = y - y.mean()

    def scan(phases):
        ph = (t[None, :] * f + phases[:, None]) % 1.0
        s = shape(ph)
        s = s - s.mean(axis=1, keepdims=True)
        num = s @ yc
        expl = num ** 2 / (np.sum(s * s, axis=1) + 1e-12)
        return expl, num

    ph0 = np.arange(64) / 64.0
    expl, num = scan(ph0)
    i = int(np.argmax(expl))
    ph1 = ph0[i] + np.linspace(-1 / 64, 1 / 64, 41)
    expl, num = scan(ph1)
    i = int(np.argmax(expl))
    s = shape((t * f + ph1[i]) % 1.0)
    s = s - s.mean()
    a = float(s @ yc) / (float(s @ s) + 1e-12)
    return _trim_rms(yc - a * s) / (yc.std() + 1e-9), (1 if num[i] > 0 else -1)


# ringing
def _zigzag(y, h):
    """Alternating extrema with at least ``h`` between neighbours: [(index, value, is_max)]."""
    ext = []
    n = len(y)
    hi = lo = y[0]
    ihi = ilo = 0
    state = 0
    for i in range(1, n):
        v = y[i]
        if state == 0:
            if v > hi:
                hi, ihi = v, i
            if v < lo:
                lo, ilo = v, i
            if v - lo >= h and ilo < i:
                state, hi, ihi = 1, v, i
            elif hi - v >= h and ihi < i:
                state, lo, ilo = -1, v, i
        elif state == 1:
            if v > hi:
                hi, ihi = v, i
            elif hi - v >= h:
                ext.append((ihi, hi, True))
                state, lo, ilo = -1, v, i
        else:
            if v < lo:
                lo, ilo = v, i
            elif v - lo >= h:
                ext.append((ilo, lo, False))
                state, hi, ihi = 1, v, i
    return ext


def _damped_fit(dev, w0, a0):
    """Fit c + exp(-a t)(p cos wt + q sin wt) to dev (t = 0..len-1); returns (w, a, p, q, c, rms)."""
    n = len(dev)
    t = np.arange(n, dtype=float)

    def solve(w, a):
        e = np.exp(-a * t)
        A = np.column_stack([e * np.cos(w * t), e * np.sin(w * t), np.ones(n)])
        sol, *_ = np.linalg.lstsq(A, dev, rcond=None)
        r = dev - A @ sol
        return float(r @ r), sol

    best = None
    for w in w0 * np.linspace(0.8, 1.25, 28):
        for a in a0 * 2.0 ** np.linspace(-2, 2, 17):
            ss, sol = solve(w, a)
            if best is None or ss < best[0]:
                best = (ss, w, a, sol)
    _, wb, ab, _ = best
    for w in wb * np.linspace(0.93, 1.07, 15):
        for a in ab * np.linspace(0.6, 1.6, 15):
            ss, sol = solve(w, a)
            if ss < best[0]:
                best = (ss, w, a, sol)
    ss, w, a, sol = best
    return w, a, sol[0], sol[1], sol[2], float(np.sqrt(ss / n))


def _ring_plausible(r: RingInfo):
    """A damped oscillation after an edge: several visible cycles, under-damped, a clear overshoot, repeating on
    more than one edge, and sampled with at least 4 points per cycle.  Single-edge overshoot spikes, noise fits and
    the few-sample ringing of a staircase DAC are not ringing."""
    if r.samples_per_cycle < 4.0 or r.zeta > 0.5 or r.overshoot_pct < 12.0 or r.overshoot_pct > 150.0:
        return False
    if r.cycles < (1.2 if r.overshoot_pct >= 25.0 else 2.5):
        return False
    if r.n_edges < 2 and not (r.cycles >= 4 and r.n_edges_total <= 3):
        return False
    return True


def _median5(x):
    w = np.lib.stride_tricks.sliding_window_view(np.pad(x, 2, mode="edge"), 5)
    return np.median(w, axis=1)


def analyze_ringing(prep: sg.Prepared, max_edges=6):
    """Damped oscillation after edges; the raw record is tried first, then a 5-point median (noise bursts of a
    long record would otherwise break the extremum chain)."""
    best = None
    for sm in (False, True):
        r = _analyze_ringing(prep, max_edges, _median5(prep.x) if sm else prep.x)
        if r is not None and _ring_plausible(r):
            return r
        best = best or r
    return best


def _analyze_ringing(prep: sg.Prepared, max_edges, x):
    lv = prep.levels
    if not (lv.bimodal and lv.usable) or prep.n < 64:
        return None
    sw = lv.swing
    dig = sg.digitize(x, lv.low, lv.high, hyst=0.5)
    ed = sg.find_edges(x, dig, lv.mid)
    if len(ed) == 0:
        return None
    h = max(3.0 * lv.noise, 0.03 * sw, 2.5)
    results = []
    for k in range(len(ed)):
        te = float(ed.t[k])
        rising = bool(ed.rising[k])
        i0 = int(np.ceil(te))
        i1 = int(ed.t[k + 1]) if k + 1 < len(ed) else prep.n
        i1 = min(i1, i0 + 400)
        if i1 - i0 < 14:
            continue
        s = 1.0 if rising else -1.0
        plateau = lv.high if rising else lv.low
        dev = s * (x[i0:i1] - plateau)
        ext = _zigzag(dev, h)
        while ext and not ext[0][2] and ext[0][0] < 6:        # a dip just after the threshold crossing (slow DAC step)
            ext = ext[1:]
        if not ext or not ext[0][2]:
            continue
        pk0 = ext[0]
        if pk0[1] < max(0.05 * sw, 2.5 * lv.noise):
            continue
        if len(ext) < 2 or (len(ext) < 3 and pk0[1] < 0.12 * sw):
            continue
        idx = np.array([e[0] for e in ext], dtype=float)
        spacing = np.diff(idx)
        if len(spacing) == 0 or np.min(spacing) < 1.5:
            continue
        w0 = np.pi / float(np.median(spacing))
        r = abs(ext[1][1]) / max(pk0[1], 1e-6)
        a0 = -np.log(min(max(r, 0.05), 0.95)) / float(spacing[0]) if r < 0.95 else 0.02
        ip = int(ext[0][0])
        seg = dev[ip:]
        if len(seg) < 8:
            continue
        w, a, p, q, c, rms = _damped_fit(seg, w0, a0)
        amp = float(np.hypot(p, q))
        if rms > 0.35 * amp + 2 * lv.noise or w <= 0 or amp < 2 * lv.noise:
            continue
        tt = np.linspace(-2, 3, 201)
        model = c + np.exp(-a * tt) * (p * np.cos(w * tt) + q * np.sin(w * tt))
        over = max(float(model.max()), 0.0) / sw * 100
        under = max(0.0, -ext[1][1] / sw * 100) if len(ext) > 1 else 0.0
        settle = np.log(max(amp / (0.02 * sw), 1.0)) / a if a > 0 else len(seg)
        results.append(dict(freq=w / (2 * np.pi), tau=1.0 / a if a > 0 else np.inf, zeta=a / np.hypot(a, w),
                            over=over, under=under, cycles=min(settle, len(seg)) * w / (2 * np.pi),
                            settle=min(settle, len(seg)), peak=i0 + ip, edge=te, rising=rising))
        if len(results) >= max_edges:
            break
    if not results:
        return None
    f = np.array([r_["freq"] for r_ in results])
    fm = float(np.median(f))
    good = [r_ for r_ in results if abs(r_["freq"] - fm) / fm < 0.15]
    if not good:
        return None
    ref = good[0]
    pns = prep.period_ns
    return RingInfo(freq_hz=fm / (pns * 1e-9), tau_ns=float(np.median([r_["tau"] for r_ in good])) * pns,
                    zeta=float(np.median([r_["zeta"] for r_ in good])),
                    overshoot_pct=float(np.median([r_["over"] for r_ in good])),
                    undershoot_pct=float(np.median([r_["under"] for r_ in good])),
                    n_edges=len(good), n_edges_total=len(ed),
                    cycles=float(np.median([r_["cycles"] for r_ in good])), samples_per_cycle=1.0 / fm,
                    peak_index=float(ref["peak"]), edge_index=float(ref["edge"]), edge_rising=bool(ref["rising"]),
                    settle_samples=float(np.median([r_["settle"] for r_ in good])),
                    spread=float(np.median(np.abs(f - fm)) / fm))


# bursts and repeating blocks
def analyze_burst(prep: sg.Prepared, f0_cyc=None):
    n, lv = prep.n, prep.levels
    if not lv.usable:
        return None
    segs = []
    idle_level = None
    if lv.bimodal and len(prep.edges) >= 4:
        t = prep.edges.t
        d = np.diff(t)
        G = max(8.0 * np.median(d), 0.03 * n, 10.0)
        cuts = np.nonzero(d > G)[0]
        starts = [0] + list(cuts + 1)
        ends = list(cuts) + [len(t) - 1]
        pulses = []
        for s, e in zip(starts, ends):
            if e - s + 1 >= 6 and t[e] - t[s] >= 8:
                segs.append((float(t[s]), float(t[e])))
            elif e - s + 1 == 2:
                pulses.append((float(t[s]), float(t[e])))
        if not segs and len(pulses) >= 2:
            # a train of single pulses (e.g. the envelope of a burst): only if they are equally wide
            w_ = np.array([b - a for a, b in pulses])
            if np.all(np.abs(w_ - np.median(w_)) < 0.25 * np.median(w_)):
                segs = pulses
        lead, trail = t[0], n - t[-1]
        if not segs:
            return None
        if not cuts.size and lead <= G and trail <= G:
            return None
        idle = (lead if lead > G else 0) + (trail if trail > G else 0) + sum(d[c] for c in cuts)
        idle_frac = idle / n
        runs = [r for r in prep.wave.runs() if r[1] - r[0] > G]
        if runs:
            lng = max(runs, key=lambda r: r[1] - r[0])
            idle_level = lv.high if lng[2] else lv.low
    else:
        W = 16 if not f0_cyc else int(np.clip(1.5 / f0_cyc, 16, 400))
        x = prep.x
        if n < 4 * W:
            return None
        sw = np.lib.stride_tricks.sliding_window_view(x, W)
        ptp = sw.max(axis=1) - sw.min(axis=1)
        thr = max(10.0, 6 * lv.noise, 0.3 * np.percentile(ptp, 95))
        act = np.zeros(n, dtype=bool)
        act[W // 2:W // 2 + len(ptp)] = ptp > thr
        edges = np.diff(np.concatenate(([0], act.astype(np.int8), [0])))
        st, en = np.nonzero(edges == 1)[0], np.nonzero(edges == -1)[0]
        merged = []
        for s, e in zip(st, en):
            if merged and s - merged[-1][1] < 2 * W:
                merged[-1][1] = e
            else:
                merged.append([s, e])
        merged = [m for m in merged if m[1] - m[0] >= 2 * W]
        if not merged:
            return None
        covered = sum(m[1] - m[0] for m in merged)
        idle_frac = 1 - covered / n
        if idle_frac < 0.15:
            return None
        idle_mask = np.ones(n, dtype=bool)
        for m in merged:
            idle_mask[m[0]:m[1]] = False
        idle_level = float(np.median(x[idle_mask]))
        thr2 = max(6.0, 5 * lv.noise)
        for s, e in merged:
            a = max(0, s - W)
            seg = np.abs(x[a:s + W] - idle_level) > thr2
            s2 = a + int(np.argmax(seg)) if seg.any() else s
            a2 = max(0, e - W)
            seg = np.abs(x[a2:min(n, e + W)] - idle_level) > thr2
            e2 = a2 + (len(seg) - 1 - int(np.argmax(seg[::-1]))) if seg.any() else e
            segs.append((float(s2), float(e2)))
    lens = [e - s for s, e in segs]
    starts = [s for s, _ in segs]
    rep = None
    if len(starts) >= 3:
        dd = np.diff(starts)
        if np.std(dd) < 0.1 * np.mean(dd):
            rep = float(np.mean(dd)) * prep.period_ns
    return BurstInfo(segments=segs, n_bursts=len(segs), burst_ns=float(np.median(lens)) * prep.period_ns,
                     idle_fraction=float(idle_frac), repeat_ns=rep, cut_start=segs[0][0] < 2,
                     cut_end=segs[-1][1] > n - 3, idle_level=idle_level)


def analyze_pattern(prep: sg.Prepared, min_edges_per_period=4):
    """Repeating block (packet) period from the autocorrelation of the digitised waveform, refined on edges."""
    lv = prep.levels
    t = prep.edges.t
    n = prep.n
    if not (lv.bimodal and lv.usable) or len(t) < 2 * min_edges_per_period:
        return None
    s = np.where(prep.digital, 1.0, -1.0)
    ac = sg.autocorrelation(s)
    kmin = 8
    kmax = n // 2
    if kmax <= kmin + 2:
        return None
    peak = float(ac[kmin:kmax].max())
    if peak < 0.75:
        return None
    cands = [k for k in range(kmin + 1, kmax - 1) if ac[k] >= ac[k - 1] and ac[k] > ac[k + 1] and ac[k] >= 0.92 * peak]
    if not cands:
        return None
    P = float(cands[0])
    for _ in range(2):                           # refine on edge times
        m = int(np.sum((t >= t[0]) & (t < t[0] + P)))
        if m < min_edges_per_period or m >= len(t):
            return None
        P = float(np.median(t[m:] - t[:-m]))
        if P < kmin:
            return None
    m = int(np.sum((t >= t[0]) & (t < t[0] + P)))
    if m < min_edges_per_period:
        return None
    tol = max(1.5, 0.003 * P)
    shifted = t + P
    idx = np.searchsorted(t, shifted)
    ok = tot = 0
    for v, i in zip(shifted, idx):
        if v > t[-1] + tol:
            continue
        tot += 1
        near = min(abs(t[min(i, len(t) - 1)] - v), abs(t[max(i - 1, 0)] - v))
        ok += near <= tol
    if tot < min_edges_per_period or ok / tot < 0.85:
        return None
    return PatternInfo(P, P * prep.period_ns, n / P, m, ok / tot, peak)


# main entry
def _rate(f):
    return f"{f / 1e6:.3f} MHz" if f >= 1e6 else (f"{f / 1e3:.3f} kHz" if f >= 1e3 else f"{f:.2f} Hz")


def analyze(x, period_ns, prep=None):
    """Analyse one channel record.  Returns :class:`SignalInfo`."""
    raw = np.asarray(x)
    prep = prep or sg.prepare(raw, period_ns)
    lv = prep.levels
    xd = prep.x
    meas = sg.measure(prep)
    glitches = sg.find_glitches(raw, lv, prep)
    info = SignalInfo(prep, meas, [], glitches)
    cands = []
    p995 = float(np.percentile(xd, 99.5) - np.percentile(xd, 0.5))
    n = prep.n
    f0_cyc = None

    if p995 < 12.0 and not lv.bimodal:
        level = float(np.median(xd))
        conf = 0.97 if p995 < 10 else 0.8
        cands.append(Candidate("dc", conf, [f"level {level:+.1f} counts, p-p {p995:.0f} counts (noise {lv.noise:.2f} rms)"],
                               {"level": level, "noise_rms": lv.noise, "pp": p995}))
    else:
        f_hz, a1, prom = sg.dominant_frequency(xd, period_ns)
        f0_cyc = f_hz * period_ns * 1e-9 if f_hz else None
        nper = f0_cyc * n if f0_cyc else 0
        info.f0_hz = f_hz
        slow_edges = False
        if lv.bimodal and meas.rise_ns and meas.fall_ns and meas.period_ns:
            # a sine/triangle is "bimodal" too (its peaks); its 10-90 % time is ~60 % of a half period
            slow_edges = 0.5 * (meas.rise_ns + meas.fall_ns) > 0.4 * 0.5 * meas.period_ns and meas.n_periods >= 1.2
        if lv.bimodal and lv.usable and not slow_edges:
            n_r, n_f = len(prep.edges.times(True)), len(prep.edges.times(False))
            if meas.periodic and meas.freq_hz and max(n_r, n_f) >= 4 and (meas.duty_spread or 0) > 0.15 \
                    and not meas.duty_clustered and meas.highs and len(meas.highs) >= 6:
                hs = np.asarray(meas.highs)
                P = meas.period_ns / prep.period_ns
                steps = np.abs(np.diff(hs))
                rng_ = max(hs.max() - hs.min(), 1e-9)
                # smooth drift (up and/or down): consecutive high times differ little; coded data jumps between clusters
                if np.mean(steps < 0.12 * rng_ + 0.7) >= 0.85 and rng_ >= 0.1 * P:
                    d0, d1 = hs.min() / P, hs.max() / P
                    cands.append(Candidate("pwm", 0.85, [f"{_rate(meas.freq_hz)}, duty varies smoothly from {d0 * 100:.0f} % to {d1 * 100:.0f} % (ramp)",
                                                         f"{max(n_r, n_f)} same-direction edges, jitter {meas.jitter_ns:.1f} ns rms"],
                                           {"freq_hz": meas.freq_hz, "duty": float(np.median(hs) / P), "low": lv.low, "high": lv.high,
                                            "rise_ns": meas.rise_ns, "fall_ns": meas.fall_ns, "duty_ramp": True}))
                    info.f0_hz = meas.freq_hz
                else:
                    cands.append(Candidate("pulse_coded", 0.75,
                                           [f"constant pulse rate {_rate(meas.freq_hz)} but the high time varies "
                                            f"({meas.duty_spread * 100:.0f} % spread): pulse-width-coded data (e.g. WS2812, IR)"],
                                           {"freq_hz": meas.freq_hz, "bit_ns": 1e9 / meas.freq_hz}))
                    info.f0_hz = meas.freq_hz
            elif meas.periodic and meas.freq_hz and max(n_r, n_f) >= 2 and (meas.duty_spread or 0) > 0.15:
                cands.append(Candidate("pulse_coded", 0.75,
                                       [f"constant pulse rate {_rate(meas.freq_hz)} but the high time varies "
                                        f"({meas.duty_spread * 100:.0f} % spread): pulse-width-coded data (e.g. WS2812, IR)"],
                                       {"freq_hz": meas.freq_hz, "bit_ns": 1e9 / meas.freq_hz}))
                info.f0_hz = meas.freq_hz
            elif meas.periodic and meas.freq_hz and max(n_r, n_f) >= 2:
                duty = meas.duty if meas.duty is not None else 0.5
                same = max(n_r, n_f)
                conf = {2: 0.7, 3: 0.85}.get(same, 0.95)
                kind = "square" if abs(duty - 0.5) <= 0.04 else "pwm"
                rs = [f"{_rate(meas.freq_hz)}, duty {duty * 100:.1f} %",
                      f"{same} same-direction edges, jitter {meas.jitter_ns:.1f} ns rms"]
                cands.append(Candidate(kind, conf, rs, {"freq_hz": meas.freq_hz, "duty": duty, "low": lv.low,
                                                        "high": lv.high, "rise_ns": meas.rise_ns,
                                                        "fall_ns": meas.fall_ns}))
                info.f0_hz = meas.freq_hz
                if kind == "pwm":
                    cands[-1].reasons.append("duty differs from 50 %")
                if meas.edge_time_limited:
                    cands[0].reasons.append("edges faster than ~2 samples: rise time resolution-limited")
            elif len(prep.edges) >= 3:
                w = np.diff(prep.edges.t)
                grid = sg.estimate_bit_time(w)
                info.bit_grid = grid
                rs = [f"{len(prep.edges)} edges, not periodic"]
                if grid:
                    rs.append(f"shortest pulse {grid.T * period_ns:.0f} ns (grid residual {grid.residual * 100:.0f} %)")
                cands.append(Candidate("digital_data", 0.5, rs, {"bit_ns": grid.T * period_ns if grid else None,
                                                                  "low": lv.low, "high": lv.high}))
            elif len(prep.edges) >= 1:
                cands.append(Candidate("step", 0.5, [f"{len(prep.edges)} edge(s) in the record"],
                                       {"edge_t": prep.edges.t.tolist()}))
        elif f0_cyc and prom >= 12 and nper >= 1.2 or slow_edges:
            f_cyc, r_sine, amp = _sine_fit(xd, f0_cyc, nper)
            r_tri, _ = _template_fit(xd, f_cyc, _tri)
            r_saw, sgn = _template_fit(xd, f_cyc, _saw)
            floor = lv.noise / (xd.std() + 1e-9)
            freq = f_cyc / (period_ns * 1e-9)
            info.f0_hz = freq
            few = 0.6 + 0.4 * min(1.0, nper / 2.0)

            def conf_of(r):
                exc = np.sqrt(max(r * r - floor * floor, 0))
                return float(np.clip(1 - exc / 0.09, 0, 1))

            thdv = sg.thd(xd, period_ns, freq)
            base = {"freq_hz": freq, "amp": amp, "offset": float(xd.mean()), "n_periods": nper}
            cs, ct, cw = conf_of(r_sine) * few * 0.97, conf_of(r_tri) * few * 0.97, conf_of(r_saw) * few * 0.97
            if cs > 0.1:
                cands.append(Candidate("sine", cs, [f"{_rate(freq)}, amplitude {amp:.1f} counts",
                                                    f"sine fit residual {r_sine * 100:.1f} % (noise floor {floor * 100:.1f} %)",
                                                    f"THD ~ {thdv['thd'] * 100:.1f} %" if thdv else "THD n/a"],
                                       dict(base, thd=thdv["thd"] if thdv else None)))
            if ct > 0.1:
                cands.append(Candidate("triangle", ct, [f"{_rate(freq)}, triangle fit residual {r_tri * 100:.1f} %"], dict(base)))
            if cw > 0.1:
                cands.append(Candidate("sawtooth", cw, [f"{_rate(freq)}, {'rising' if sgn > 0 else 'falling'} ramp, "
                                                        f"residual {r_saw * 100:.1f} %"], dict(base, rising=sgn > 0)))
            if not cands:
                cands.append(Candidate("periodic", 0.4, [f"periodic at {_rate(freq)}, shape unknown"], dict(base)))
        if not cands:
            if prom < 12 and p995 >= 12.0:
                cands.append(Candidate("noise", 0.75, [f"no spectral line (peak/median {prom:.1f}), "
                                                       f"{lv.noise:.1f} counts rms noise floor, p-p {p995:.0f}"],
                                       {"rms": float(xd.std()), "pp": p995}))
            else:
                cands.append(Candidate("unknown", 0.2, ["no recognised shape"], {}))
        ring = analyze_ringing(prep)
        if ring is not None and not _ring_plausible(ring):
            ring = None
        if ring is not None:
            info.ring = ring
            conf = 0.5 + (0.2 if ring.cycles >= 1.2 else 0.0) + (0.1 if ring.n_edges >= 2 and ring.spread < 0.08 else 0.0) \
                + (0.1 if ring.overshoot_pct >= 10 else 0.0)
            rs = [f"ringing {_rate(ring.freq_hz)}, overshoot {ring.overshoot_pct:.0f} %, "
                  f"decay tau {ring.tau_ns:.0f} ns (zeta {ring.zeta:.2f})",
                  f"{ring.n_edges}/{ring.n_edges_total} edges ring, {ring.cycles:.1f} cycles visible"]
            if ring.samples_per_cycle < 5:
                conf *= 0.6
                rs.append(f"only {ring.samples_per_cycle:.1f} samples per cycle: under-sampled")
            cands.append(Candidate("ringing", min(conf, 0.94), rs,
                                   {"freq_hz": ring.freq_hz, "overshoot_pct": ring.overshoot_pct,
                                    "undershoot_pct": ring.undershoot_pct, "tau_ns": ring.tau_ns, "zeta": ring.zeta}))
        top = cands[0] if cands else None
        if top is not None and top.kind in ("square", "pwm") and len(prep.edges) >= 2:
            cover = (prep.edges.t[-1] - prep.edges.t[0]) / n
            if cover < 0.45:                     # oscillation only during part of the record: a burst
                for c in cands:
                    if c.kind in ("square", "pwm"):
                        c.confidence *= 0.7
                        c.reasons.append(f"edges cover only {cover * 100:.0f} % of the record")
                top = None
        simple_periodic = top is not None and top.kind in ("square", "pwm", "sine", "triangle", "sawtooth") \
            and top.confidence > 0.6
        if not simple_periodic:
            burst = analyze_burst(prep, f0_cyc if not lv.bimodal else None)
            if burst is not None:
                info.burst = burst
                rs = [f"{burst.n_bursts} burst(s) of {burst.burst_ns / 1e3:.2f} us, idle {burst.idle_fraction * 100:.0f} % of the record"]
                if burst.repeat_ns:
                    rs.append(f"repeat every {burst.repeat_ns / 1e3:.2f} us")
                conf = 0.85 if burst.n_bursts >= 2 or not (burst.cut_start or burst.cut_end) else 0.65
                cands.append(Candidate("burst", conf, rs, {"n_bursts": burst.n_bursts, "burst_ns": burst.burst_ns,
                                                           "repeat_ns": burst.repeat_ns,
                                                           "partial": burst.cut_start or burst.cut_end}))
            pat = analyze_pattern(prep)
            if pat is not None and info.burst is not None and pat.period_ns < 0.5 * info.burst.burst_ns:
                pat = None                       # the carrier inside a burst repeats, that is not a packet period
            if pat is not None:
                info.pattern = pat
                cands.append(Candidate("repeating_pattern", min(0.95, 0.5 + 0.45 * pat.match_fraction),
                                       [f"block of {pat.edges_per_period} edges repeats every {pat.period_ns / 1e3:.2f} us "
                                        f"({pat.repeats:.1f}x, {pat.match_fraction * 100:.0f} % of edges match)"],
                                       {"period_ns": pat.period_ns, "repeats": pat.repeats,
                                        "edges_per_period": pat.edges_per_period}))
    Pn = None
    if glitches:
        rt0 = prep.cleaned(4.0).edges.times(True)
        if len(rt0) >= 6:
            d0 = np.diff(rt0)
            mode0 = float(np.median(d0[d0 <= 1.5 * np.percentile(d0, 30)]))
            q0 = d0 / mode0 if mode0 > 0 else d0
            if mode0 > 0 and np.mean(np.abs(d0 - mode0) < 0.03 * mode0 + 1.1) >= 0.6 and \
                    np.mean(np.abs(q0 - np.rint(np.maximum(q0, 1))) < 0.05 + 1.1 / mode0) >= 0.8:
                Pn = mode0
    if glitches and Pn:
        # narrow pulses sitting on the period grid belong to the periodic signal (PWM at its duty extremes)
        rt = prep.cleaned(4.0).edges.times(True)          # grid of the regular edges, without the narrow pulses themselves
        tol = max(3.0, 0.05 * Pn)

        def on_grid(g):
            # narrow pulses of a PWM at its duty extremes sit on the period grid of the rising edges
            if not g.pulse or len(rt) < 3:
                return False
            k = int(np.searchsorted(rt, g.index))
            near = min(rt[max(0, min(len(rt) - 1, j))] for j in (k - 1, k))
            cand = [rt[max(0, min(len(rt) - 1, j))] for j in (k - 1, k)]
            near = min(cand, key=lambda e: abs(e - g.index))
            ph = ((g.index - near) / Pn + 0.5) % 1.0 - 0.5
            return abs(ph * Pn) <= tol
        glitches = [g for g in glitches if not on_grid(g)]
        info.glitches = glitches
    if glitches and sum(1 for g in glitches if g.pulse) > max(3, 0.06 * len(prep.edges)):
        glitches = [g for g in glitches if not g.pulse]       # so many narrow pulses: they are the signal (aliasing)
        info.glitches = glitches
    if glitches:
        spikes = [g for g in glitches if not g.pulse]
        runts = [g for g in glitches if g.pulse]
        rs = []
        if spikes:
            rs.append(f"{len(spikes)} single-sample outlier(s), up to {max(abs(g.amplitude) for g in spikes):.0f} counts")
        if runts:
            rs.append(f"{len(runts)} runt pulse(s) shorter than 3 samples")
        conf = min(0.9, 0.35 + 0.1 * len(glitches)) if runts else min(0.5, 0.25 + 0.05 * len(glitches))
        cands.append(Candidate("glitches", conf, rs, {"n": len(glitches), "indices": [g.index for g in glitches]}))
    cands.sort(key=lambda c: -c.confidence)
    info.candidates = cands
    if info.bit_grid is None and lv.bimodal and len(prep.edges) >= 3:
        info.bit_grid = sg.estimate_bit_time(np.diff(prep.edges.t))
    return info
