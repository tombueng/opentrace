"""Signal analysis primitives for 8-bit scope records (hardware independent).

Conventions
-----------
* A record is a 1-D array of int8 counts (25 counts per division, 4064 samples, trigger point near
  index 2022).  Times are expressed in *samples* (float, sub-sample interpolated) unless a name ends
  in ``_ns`` / ``_hz``.
* ``period_ns`` is the sample period of the record.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

COUNTS_PER_DIV = 25
RECORD_LEN = 4064
TRIGGER_INDEX = 2022
MIN_SWING = 20          # counts (0.8 div): below this a record has no usable edges


# conditioning
def despike(x):
    """Remove single-sample outliers: a sample outside both neighbours whose neighbours agree with each other
    (a plateau with one wrong sample).  Extrema next to an edge (neighbours far apart, e.g. the last sample of a
    decaying low phase before a rising edge) are real and stay."""
    x = np.asarray(x, dtype=float)
    if len(x) < 3:
        return x.copy()
    a, b, c = x[:-2], x[1:-1], x[2:]
    lo, hi = np.minimum(a, c), np.maximum(a, c)
    dev = np.minimum(np.abs(b - a), np.abs(b - c))
    out = ((b > hi) | (b < lo)) & (np.abs(a - c) <= np.maximum(0.5 * dev, 3.0))
    y = x.copy()
    y[1:-1] = np.where(out, np.clip(b, lo, hi), b)
    return y


def noise_rms(x):
    """Robust white-noise estimate in counts (4th difference + MAD, ignores edges and spikes)."""
    x = np.asarray(x, dtype=float)
    if len(x) < 8:
        return 0.0
    d = x[:-4] - 4 * x[1:-3] + 6 * x[2:-2] - 4 * x[3:-1] + x[4:]
    mad = np.median(np.abs(d - np.median(d)))
    return float(1.4826 * mad / np.sqrt(70.0))


def histogram(x):
    """256-bin histogram of int8 counts (bin = count + 128)."""
    xi = np.clip(np.rint(np.asarray(x, dtype=float)).astype(int) + 128, 0, 255)
    return np.bincount(xi, minlength=256)


@dataclass
class Levels:
    low: float
    high: float
    noise: float
    bimodal: bool           # two plateaus (digital-like signal)
    frac_low: float = 0.0   # fraction of samples on the low plateau
    frac_high: float = 0.0
    hist: np.ndarray = field(default=None, repr=False)

    @property
    def mid(self):
        return (self.low + self.high) / 2

    @property
    def swing(self):
        return self.high - self.low

    @property
    def usable(self):
        return self.swing >= MIN_SWING


def find_levels(x, min_sep=20):
    """Robust low/high levels: two largest histogram peaks at least ``min_sep`` counts apart.

    Single outliers are removed first.  ``bimodal`` is True only if the two plateaus hold most of
    the samples (sine / triangle / noise are not bimodal; their low/high are 1 %/99 % percentiles).
    """
    xd = despike(x)
    n = len(xd)
    noise = noise_rms(x)
    hist = histogram(xd)
    sm = np.convolve(hist, np.ones(5), "same")
    p1 = int(np.argmax(sm))
    half = max(4, int(round(2.5 * noise)))
    far = np.abs(np.arange(256) - p1) >= max(min_sep, 2 * half + 1)
    sm2 = np.where(far, sm, 0)
    p2 = int(np.argmax(sm2))
    lo_p, hi_p = sorted((p1, p2))
    xi = np.clip(np.rint(xd).astype(int) + 128, 0, 255)

    def frac(p):
        return float(hist[max(0, p - half):p + half + 1].sum()) / n

    f_lo, f_hi = frac(lo_p), frac(hi_p)
    bimodal = bool(sm2[p2] > 0 and f_lo + f_hi >= 0.55 and min(f_lo, f_hi) >= 0.005)
    if bimodal:
        low = float(np.median(xd[np.abs(xi - lo_p) <= half + 2]))
        high = float(np.median(xd[np.abs(xi - hi_p) <= half + 2]))
    else:
        low, high = float(np.percentile(xd, 1)), float(np.percentile(xd, 99))
    return Levels(low, high, noise, bimodal, f_lo if bimodal else 0.0, f_hi if bimodal else 0.0, hist)


def digitize(x, low, high, hyst=0.16, min_half=0.0):
    """Schmitt trigger.  ``hyst`` is the total band width as fraction of the swing (band = mid +- hyst/2).

    Returns a bool array (True = high)."""
    x = np.asarray(x, dtype=float)
    mid = (low + high) / 2
    half = max(0.5 * hyst * (high - low), min_half)
    half = min(half, 0.45 * (high - low))
    ev = np.zeros(len(x), dtype=np.int8)
    ev[x > mid + half] = 1
    ev[x < mid - half] = -1
    idx = np.where(ev != 0, np.arange(len(x)), -1)
    idx = np.maximum.accumulate(idx)
    state = np.where(idx >= 0, ev[np.maximum(idx, 0)] > 0, x > mid)
    return state


@dataclass
class Edges:
    t: np.ndarray           # crossing time of the mid level, in samples (float)
    rising: np.ndarray      # bool

    def __len__(self):
        return len(self.t)

    def times(self, rising=None):
        if rising is None:
            return self.t
        return self.t[self.rising == rising]


def find_edges(x, digital, mid):
    """Sub-sample interpolated mid-level crossings for every switch of the digital signal."""
    x = np.asarray(x, dtype=float)
    sw = np.nonzero(digital[1:] != digital[:-1])[0] + 1
    ts, rs = [], []
    for i in sw:
        rising = bool(digital[i])
        j = i - 1
        steps = 0
        if rising:
            while j > 0 and x[j] >= mid and steps < 64:
                j -= 1
                steps += 1
            ok = x[j] < mid <= x[j + 1]
        else:
            while j > 0 and x[j] <= mid and steps < 64:
                j -= 1
                steps += 1
            ok = x[j] > mid >= x[j + 1]
        if ok and x[j + 1] != x[j]:
            t = j + (mid - x[j]) / (x[j + 1] - x[j])
        else:
            t = i - 0.5
        ts.append(t)
        rs.append(rising)
    t = np.array(ts, dtype=float)
    r = np.array(rs, dtype=bool)
    if len(t) > 1:
        order = np.argsort(t, kind="stable")
        t, r = t[order], r[order]
    return Edges(t, r)


class Wave:
    """Piecewise-constant logic waveform defined by edge times; query the level at any time."""

    def __init__(self, init, t, n):
        self.init = bool(init)
        self.t = np.asarray(t, dtype=float)
        self.n = n

    def level(self, t):
        k = int(np.searchsorted(self.t, t, side="right"))
        return self.init ^ bool(k & 1)

    def levels(self, ts):
        k = np.searchsorted(self.t, np.asarray(ts, dtype=float), side="right")
        return self.init ^ ((k & 1) == 1)

    def inverted(self):
        return Wave(not self.init, self.t, self.n)

    def edge_after(self, t, rising=None, inclusive=False):
        """Index of the first edge at or after t (optionally of the given polarity), else None."""
        k = int(np.searchsorted(self.t, t, side="left" if inclusive else "right"))
        while k < len(self.t):
            if rising is None or self.edge_rising(k) == rising:
                return k
            k += 1
        return None

    def edge_rising(self, k):
        # edge k switches from init^(k&1) to the opposite level
        return not (self.init ^ bool(k & 1))

    def rising_times(self):
        return np.array([self.t[k] for k in range(len(self.t)) if self.edge_rising(k)])

    def falling_times(self):
        return np.array([self.t[k] for k in range(len(self.t)) if not self.edge_rising(k)])

    def runs(self):
        """List of (start, end, level) for every constant run; first/last run are clipped to the record."""
        bounds = np.concatenate(([0.0], self.t, [float(self.n)]))
        out = []
        for k in range(len(bounds) - 1):
            out.append((bounds[k], bounds[k + 1], self.init ^ bool(k & 1)))
        return out

    def widths(self):
        """Durations between consecutive edges (complete pulses only)."""
        return np.diff(self.t)


@dataclass
class Prepared:
    raw: np.ndarray
    x: np.ndarray               # despiked, float
    period_ns: float
    levels: Levels
    digital: np.ndarray
    edges: Edges
    wave: Wave

    @property
    def n(self):
        return len(self.x)

    @property
    def has_edges(self):
        return self.levels.usable and len(self.edges) > 0

    def cleaned(self, min_width):
        """Copy without pulses narrower than ``min_width`` samples (front-end spikes / DAC glitches that cross the
        threshold); the two edges of such a pulse vanish and the neighbouring runs merge."""
        ed = remove_short_pulses(self.edges, min_width)
        if len(ed) == len(self.edges):
            return self
        init = self.wave.init
        wave = Wave(init, ed.t, self.n)
        return Prepared(self.raw, self.x, self.period_ns, self.levels, self.digital, ed, wave)

    def ns(self, samples):
        return samples * self.period_ns


def remove_short_pulses(edges: "Edges", min_width):
    """Drop every pulse (pair of consecutive edges) shorter than ``min_width`` samples, shortest first."""
    t = list(edges.t)
    r = list(edges.rising)
    while len(t) >= 2:
        d = np.diff(t)
        i = int(np.argmin(d))
        if d[i] >= min_width:
            break
        del t[i:i + 2]
        del r[i:i + 2]
    return Edges(np.array(t, dtype=float), np.array(r, dtype=bool))


def prepare(x, period_ns, hyst=0.16, levels=None, invert=False):
    """Despike, find levels, Schmitt-digitize and interpolate edges."""
    raw = np.asarray(x)
    xd = despike(raw)
    lv = levels or find_levels(raw)
    if lv.swing < 4:
        dig = np.zeros(len(xd), dtype=bool)
        ed = Edges(np.array([]), np.array([], dtype=bool))
    else:
        dig = digitize(xd, lv.low, lv.high, hyst, min_half=3.0 * lv.noise)
        ed = find_edges(xd, dig, lv.mid)
    if invert:
        dig = ~dig
        ed = Edges(ed.t, ~ed.rising)
    wave = Wave(dig[0] if len(dig) else False, ed.t, len(xd))
    return Prepared(raw, xd, float(period_ns), lv, dig, ed, wave)


def differential(a, b):
    """CH1 - CH2 as float array (int8 inputs are widened first)."""
    return np.asarray(a, dtype=float) - np.asarray(b, dtype=float)


# glitches
@dataclass
class Glitch:
    index: int
    amplitude: float        # counts, signed, relative to the surroundings
    width: int              # samples
    kind: str               # "spike" (1-sample outlier) or "runt" (very short digital pulse)
    crosses: bool = False   # a spike that crosses the switching threshold of a digital signal (one-sample pulse)

    @property
    def pulse(self):
        return self.kind == "runt" or self.crosses


def find_glitches(raw, levels=None, prep=None, min_amp=None):
    """Single-sample outliers and (for digital signals) pulses much shorter than all others."""
    raw = np.asarray(raw, dtype=float)
    lv = levels or find_levels(raw)
    if min_amp is None:
        min_amp = max(8.0, 6.0 * lv.noise, 0.2 * lv.swing if lv.bimodal else 0.0)
    out = []
    if len(raw) >= 3:
        a, b, c = raw[:-2], raw[1:-1], raw[2:]
        # an outlier is beyond *both* neighbours by min_amp (steps and ramps always match one neighbour)
        idx = np.nonzero(((b - a) * (b - c) > 0) & (np.minimum(np.abs(b - a), np.abs(b - c)) >= min_amp))[0] + 1
        mid = lv.mid if lv.bimodal else None
        for i in idx:
            amp = float(raw[i] - (raw[i - 1] + raw[i + 1]) / 2)
            # a one-sample excursion that crosses the switching threshold of a digital signal is a one-sample pulse
            cr = bool(mid is not None and (raw[i] - mid) * (raw[i - 1] - mid) < 0 and (raw[i] - mid) * (raw[i + 1] - mid) < 0
                      and abs(raw[i] - mid) >= 0.08 * lv.swing)
            out.append(Glitch(int(i), amp, 1, "spike", cr))
    if prep is not None and lv.bimodal and len(prep.edges) >= 6:
        w = np.diff(prep.edges.t)
        ok = w[w > 3]
        if len(ok) >= 4:
            typical = np.percentile(ok, 25)
            if typical >= 8:
                for k, wk in enumerate(w):
                    if wk <= 3 and not any(g.pulse and abs(g.index - prep.edges.t[k]) <= 3 for g in out):
                        out.append(Glitch(int(prep.edges.t[k]), float(lv.swing if prep.edges.rising[k] else -lv.swing),
                                          int(round(wk)), "runt"))
    return sorted(out, key=lambda g: g.index)


# bit grid
@dataclass
class BitGrid:
    T: float                # bit time in the unit of the input widths
    residual: float         # rms residual as fraction of T
    n: int                  # pulses used
    t0: float               # initial estimate (shortest cluster)


def estimate_bit_time(widths):
    """Least-squares NRZ bit time: widths are (near) integer multiples of T.

    Start from the median of the shortest 10 % of the pulses, scan +-30 % and refine."""
    w = np.asarray(widths, dtype=float)
    w = w[w > 0]
    if len(w) == 0:
        return None
    ws = np.sort(w)
    if len(ws) >= 4:
        # ignore glitches: the unit must be a width that at least two (10 %) of the pulses share
        need = max(2, int(np.ceil(0.1 * len(ws))))
        for v in ws:
            sup = ws[np.abs(ws - v) <= 0.2 * v]
            if len(sup) >= need:
                if v > 0:
                    keep = w[w >= 0.6 * float(np.median(sup))]
                    if len(keep) >= 3:
                        w, ws = keep, np.sort(keep)
                break
    k = max(1, len(ws) // 10)
    t0 = float(np.median(ws[:k]))
    best = None
    for T in t0 * np.linspace(0.75, 1.2, 181):
        n = np.maximum(1, np.rint(w / T))
        cost = float(np.mean(((w - n * T) / T) ** 2))
        if best is None or cost < best[0] - 1e-9:
            best = (cost, T)
    T = best[1]
    for _ in range(3):
        n = np.maximum(1, np.rint(w / T))
        T = float(np.sum(n * w) / np.sum(n * n))
    n = np.maximum(1, np.rint(w / T))
    res = float(np.sqrt(np.mean(((w - n * T) / T) ** 2)))
    return BitGrid(T, res, len(w), t0)


def snap_rate(rate, standard, tol=0.03):
    """Nearest standard rate within ``tol`` (relative), else None."""
    best = min(standard, key=lambda s: abs(s - rate) / s)
    return best if abs(best - rate) / best <= tol else None


# measurements
@dataclass
class Measurements:
    vpp: float
    vmean: float
    vrms: float
    n_edges: int
    periodic: bool = False
    freq_hz: float | None = None
    period_ns: float | None = None
    freq_source: str | None = None
    duty: float | None = None
    rise_ns: float | None = None
    fall_ns: float | None = None
    edge_time_limited: bool = False     # rise/fall time is below ~2 samples: resolution-limited
    overshoot_pct: float | None = None
    jitter_ns: float | None = None      # rms deviation of rising edges from a perfect period grid
    n_periods: float = 0.0              # periods in the record
    duty_spread: float | None = None    # std/mean of the high times (large: pulse-width-coded data, not a clean PWM)
    highs: list | None = None           # high times (samples) per period, in time order
    duty_clustered: bool = False        # the high times form separate clusters (pulse-width-coded data)


def _edge_times_fit(t):
    """Linear fit t_k = t0 + k*P; returns (P, rms residual, k) or None."""
    if len(t) < 3:
        return None
    pm = np.median(np.diff(t))
    if pm <= 0:
        return None
    k = np.rint((t - t[0]) / pm)
    A = np.vstack([np.ones_like(k), k]).T
    sol, *_ = np.linalg.lstsq(A, t, rcond=None)
    res = t - A @ sol
    return float(sol[1]), float(np.sqrt(np.mean(res ** 2))), k


def edge_times_10_90(prep, k):
    """Rise/fall time of edge k in samples between 10 % and 90 % of the swing, or None."""
    x, lv = prep.x, prep.levels
    te = prep.edges.t[k]
    rising = bool(prep.edges.rising[k])
    lo10, hi90 = lv.low + 0.1 * lv.swing, lv.low + 0.9 * lv.swing
    i = int(np.floor(te))
    prev_t = prep.edges.t[k - 1] if k > 0 else -1e9
    next_t = prep.edges.t[k + 1] if k + 1 < len(prep.edges) else 1e9
    a, b = (lo10, hi90) if rising else (hi90, lo10)
    # walk back to the sample on the start side of ``a``
    j = i
    lim = max(0, int(max(prev_t, i - 40)))
    while j > lim and ((x[j] > a) if rising else (x[j] < a)):
        j -= 1
    if (x[j] > a) if rising else (x[j] < a):
        return None
    # crossing of a
    j2 = j + 1
    while j2 < len(x) - 1 and ((x[j2] <= a) if rising else (x[j2] >= a)):
        j2 += 1
    ta = j2 - 1 + (a - x[j2 - 1]) / (x[j2] - x[j2 - 1]) if x[j2] != x[j2 - 1] else float(j2)
    m = j2
    hi_lim = min(len(x) - 1, int(min(next_t, i + 40)))
    while m < hi_lim and ((x[m] < b) if rising else (x[m] > b)):
        m += 1
    if (x[m] < b) if rising else (x[m] > b):
        return None
    tb = m - 1 + (b - x[m - 1]) / (x[m] - x[m - 1]) if x[m] != x[m - 1] else float(m)
    return max(tb - ta, 0.0)


def measure(prep: Prepared):
    """Frequency, period, duty, rise/fall time, overshoot, jitter from the edge list."""
    lv, x, ed = prep.levels, prep.x, prep.edges
    m = Measurements(vpp=float(np.percentile(x, 99.5) - np.percentile(x, 0.5)), vmean=float(x.mean()),
                     vrms=float(np.sqrt(np.mean((x - x.mean()) ** 2))), n_edges=len(ed))
    if not (lv.usable and lv.bimodal and len(ed) >= 2):
        return m
    pns = prep.period_ns
    rt, ft = ed.times(True), ed.times(False)
    use = rt if len(rt) >= len(ft) else ft
    fit = _edge_times_fit(use)
    if fit is not None:
        P, jit, k = fit
        m.freq_hz = 1e9 / (P * pns)
        m.period_ns = P * pns
        m.freq_source = "edges"
        m.jitter_ns = jit * pns
        m.periodic = bool(jit / P < 0.03 and np.all(np.diff(k) == 1))
        m.n_periods = prep.n / P
        if not m.periodic and len(use) >= 6:
            # a few foreign edges (spikes that crossed the threshold) break the global fit: use the inlier spacing
            d = np.diff(use)
            mode = float(np.median(d[d <= 1.5 * np.percentile(d, 30)]))
            q = d / mode if mode > 0 else d
            near1 = np.abs(d - mode) < 0.03 * mode + 1.1
            nearint = np.abs(q - np.rint(q)) < 0.03 + 0.2 / max(mode, 1e-9)
            gap_frac = float(d[q > 1.5].sum() / max(d.sum(), 1e-9))
            # foreign edges (spikes) add short intervals, vanishing narrow pulses add whole missing periods
            if mode > 0 and near1.mean() >= 0.65 and near1.sum() >= 5 and (nearint | near1).mean() >= 0.8 and gap_frac <= 0.35:
                inl = near1
                P2 = float(np.median(d[inl]))
                m.periodic = True
                m.freq_hz = 1e9 / (P2 * pns)
                m.period_ns = P2 * pns
                m.jitter_ns = float(np.std(d[inl])) * pns
                m.n_periods = prep.n / P2
                P = P2
        if len(rt) and len(ft):
            highs = []
            for r in rt:
                nxt = ft[ft > r]
                if len(nxt):
                    highs.append(nxt[0] - r)
            if highs:
                m.duty = float(np.clip(np.median(highs) / P, 0, 1))
                m.highs = [float(h_) for h_ in highs]
                if len(highs) >= 3:
                    m.duty_spread = float(np.std(highs) / (np.mean(highs) + 1e-9))
                    hs = np.sort(highs)
                    rng_ = hs[-1] - hs[0]
                    if rng_ > 0:
                        gaps = np.diff(hs)
                        gi = int(np.argmax(gaps))
                        lo_n, hi_n = gi + 1, len(hs) - gi - 1
                        m.duty_clustered = bool(gaps[gi] > 0.3 * rng_ and min(lo_n, hi_n) >= max(2, 0.1 * len(hs)))
    # rise / fall times
    rises, falls = [], []
    for k in range(len(ed)):
        v = edge_times_10_90(prep, k)
        if v is not None:
            (rises if ed.rising[k] else falls).append(v)
    if rises:
        m.rise_ns = float(np.median(rises)) * pns
    if falls:
        m.fall_ns = float(np.median(falls)) * pns
    vals = rises + falls
    m.edge_time_limited = bool(vals and np.median(vals) < 2.0)
    # overshoot: per edge, peak excursion beyond the plateau before the next edge
    over = []
    sw = lv.swing
    for k in range(len(ed)):
        i0 = int(np.ceil(ed.t[k]))
        i1 = int(ed.t[k + 1]) if k + 1 < len(ed) else min(prep.n, i0 + 200)
        i1 = min(i1, i0 + 200)
        if i1 - i0 < 4:
            continue
        seg = x[i0:i1]
        if ed.rising[k]:
            over.append(seg.max() - lv.high)
        else:
            over.append(lv.low - seg.min())
    if over:
        floor = 2.0 * lv.noise
        o = (float(np.median(over)) - floor) / sw * 100
        m.overshoot_pct = max(0.0, o) if o > 2 else 0.0
    return m


# spectrum
@dataclass
class Spectrum:
    freq: np.ndarray        # Hz
    amp: np.ndarray         # amplitude in counts of an equivalent sine (Hann window, coherent-gain corrected)
    df: float               # Hz between bins
    pad: int
    n: int

    def peaks(self, n=6, min_rel=0.02, min_bin=None):
        return spectrum_peaks(self, n, min_rel, min_bin)


def spectrum(x, period_ns, pad=8):
    """Hann-windowed amplitude spectrum, zero padded ``pad`` times."""
    s = np.asarray(x, dtype=float)
    s = s - s.mean()
    n = len(s)
    w = np.hanning(n)
    nfft = n * pad
    X = np.abs(np.fft.rfft(s * w, nfft))
    amp = 2 * X / w.sum()
    fs = 1e9 / period_ns
    freq = np.arange(len(amp)) * fs / nfft
    return Spectrum(freq, amp, fs / nfft, pad, n)


def spectrum_peaks(sp: Spectrum, n=6, min_rel=0.02, min_bin=None):
    """Local maxima, parabolic interpolation, strongest first: list of (freq_hz, amp)."""
    a = sp.amp
    min_bin = (2 * sp.pad if min_bin is None else min_bin)
    ismax = (a[1:-1] > a[:-2]) & (a[1:-1] >= a[2:])
    idx = np.nonzero(ismax)[0] + 1
    idx = idx[idx >= min_bin]
    if len(idx) == 0:
        return []
    amax = a[idx].max()
    out = []
    for i in idx[np.argsort(-a[idx])]:
        if a[i] < min_rel * amax:
            break
        # suppress sidelobes of a stronger peak (Hann main lobe is +-2 unpadded bins)
        if any(abs(i - j) < 3 * sp.pad for j, _ in out):
            continue
        la, lb, lc = np.log(a[i - 1] + 1e-9), np.log(a[i] + 1e-9), np.log(a[i + 1] + 1e-9)
        den = la - 2 * lb + lc
        d = 0.5 * (la - lc) / den if den != 0 else 0.0
        out.append((i, i + d))
        if len(out) >= n:
            break
    return [(float((p) * sp.df), float(a[i])) for i, p in out]


def dominant_frequency(x, period_ns, pad=8):
    """(freq_hz, amp, prominence) of the strongest spectral peak; prominence = peak / median amplitude."""
    sp = spectrum(x, period_ns, pad)
    pk = sp.peaks(1)
    if not pk:
        return None, 0.0, 0.0
    med = float(np.median(sp.amp[2 * pad:])) + 1e-9
    return pk[0][0], pk[0][1], pk[0][1] / med


def thd(x, period_ns, f0=None, max_harm=10):
    """Total harmonic distortion estimate: sqrt(sum A_h^2) / A_1 for harmonics below Nyquist.

    Returns dict(f0, a1, thd, harmonics=[A2, A3, ...]) or None.  An estimate only: leakage, noise
    inside the harmonic bins and 8-bit quantisation limit it to roughly 1-2 %."""
    sp = spectrum(x, period_ns)
    if f0 is None:
        pk = sp.peaks(1)
        if not pk:
            return None
        f0 = pk[0][0]
    nyq = 0.5e9 / period_ns
    half = int(1.5 * sp.pad)

    def amp_at(f):
        c = int(round(f / sp.df))
        lo, hi = max(0, c - half), min(len(sp.amp), c + half + 1)
        return float(sp.amp[lo:hi].max())

    a1 = amp_at(f0)
    if a1 <= 0:
        return None
    harms = []
    for h in range(2, max_harm + 1):
        if h * f0 >= 0.95 * nyq:
            break
        harms.append(amp_at(h * f0))
    t = float(np.sqrt(sum(a * a for a in harms)) / a1) if harms else 0.0
    return {"f0": f0, "a1": a1, "thd": t, "harmonics": harms}


def autocorrelation(s):
    """Unbiased, normalised autocorrelation (lag 0 = 1) via FFT."""
    s = np.asarray(s, dtype=float)
    s = s - s.mean()
    n = len(s)
    f = np.fft.rfft(s, 2 * n)
    ac = np.fft.irfft(np.abs(f) ** 2)[:n]
    ac = ac / (n - np.arange(n))
    return ac / ac[0] if ac[0] > 0 else ac
