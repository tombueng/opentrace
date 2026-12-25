"""Plain numpy measurements on one 8-bit channel (no dependency on tools/analysis)."""
from __future__ import annotations

import numpy as np

from . import _tb
from .compress import median3 as despike


def schmitt_edges(x, mid=None, hyst_frac=0.1):
    """Mid-level crossings with hysteresis and linear interpolation.
    -> (rising, falling, mid) with positions in samples (float)."""
    x = despike(x)
    lo, hi = float(np.percentile(x, 0.5)), float(np.percentile(x, 99.5))
    if mid is None:
        mid = (lo + hi) / 2
    h = max(hyst_frac * (hi - lo), 1.0)
    n = len(x)
    s = np.full(n, -1, dtype=np.int8)
    s[x > mid + h] = 1
    s[x < mid - h] = 0
    idx = np.where(s >= 0, np.arange(n), 0)
    np.maximum.accumulate(idx, out=idx)
    st = s[idx]
    valid = np.nonzero(s >= 0)[0]
    if len(valid) == 0:
        return np.array([]), np.array([]), mid
    st[: valid[0]] = s[valid[0]]
    ch = np.nonzero(np.diff(st) != 0)[0] + 1
    rising, falling = [], []
    for i in ch:
        j = i
        if st[i] == 1:
            while j > 0 and x[j - 1] > mid:
                j -= 1
            pos = (j - 1 + (mid - x[j - 1]) / max(x[j] - x[j - 1], 1e-9)) if j > 0 else float(j)
            rising.append(pos)
        else:
            while j > 0 and x[j - 1] < mid:
                j -= 1
            pos = (j - 1 + (x[j - 1] - mid) / max(x[j - 1] - x[j], 1e-9)) if j > 0 else float(j)
            falling.append(pos)
    return np.array(rising), np.array(falling), mid


def _period_from_edges(e):
    """-> (period in samples or None, regular).  Regular = at least 60 % of the edge spacings agree within 5 %
    (a burst keeps its in-burst period)."""
    if len(e) < 2:
        return None, True
    d = np.diff(e)
    med = float(np.median(d))
    agree = np.abs(d - med) < 0.05 * med
    if len(d) == 1 or agree.mean() >= 0.6:
        return float(np.mean(d[agree])) if agree.any() else med, True
    return None, False


def spectrum(x, period_ns, window="hann", pad=8):
    """Amplitude spectrum.  -> dict(freq_hz, amp (counts, peak amplitude of a sine), db (re. strongest bin))"""
    x = np.asarray(x, dtype=float)
    x = x - x.mean()
    n = len(x)
    w = {"hann": np.hanning(n), "rect": np.ones(n), "hamming": np.hamming(n), "blackman": np.blackman(n)}[window]
    nfft = n * pad
    sp = np.abs(np.fft.rfft(x * w, nfft)) * 2 / w.sum()
    f = np.fft.rfftfreq(nfft, period_ns * 1e-9)
    db = 20 * np.log10(np.maximum(sp, 1e-9) / max(sp.max(), 1e-9))
    return {"freq_hz": f, "amp": sp, "db": db, "window": window, "bin_hz": 1e9 / (n * period_ns)}


def spectrum_peaks(sp, n=5, min_db=-40.0):
    """Strongest local maxima (parabolic interpolation on the dB curve), at least 3 FFT bins apart."""
    amp, db, f = sp["amp"], sp["db"], sp["freq_hz"]
    sep = max(3, int(sp["bin_hz"] / (f[1] - f[0]) * 1.5))
    cand = np.nonzero((amp[1:-1] > amp[:-2]) & (amp[1:-1] >= amp[2:]) & (db[1:-1] > min_db))[0] + 1
    cand = cand[np.argsort(-amp[cand])]
    out = []
    for k in cand:
        if k < 2 or any(abs(k - o[0]) < sep for o in out):
            continue
        a, b, c = np.log(amp[k - 1] + 1e-9), np.log(amp[k] + 1e-9), np.log(amp[k + 1] + 1e-9)
        d = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) != 0 else 0.0
        out.append((k, float((k + d) * (f[1] - f[0])), float(amp[k]), float(db[k])))
        if len(out) >= n:
            break
    return [{"freq_hz": o[1], "amp_counts": o[2], "db": o[3]} for o in out]


def thd(sp, f0, harmonics=8):
    """Total harmonic distortion in percent from the spectrum (sum of harmonics 2..N vs fundamental)."""
    f, a = sp["freq_hz"], sp["amp"]
    df = f[1] - f[0]

    def amp_at(fx):
        k = int(round(fx / df))
        lo, hi = max(k - 6, 0), min(k + 7, len(a))
        return float(a[lo:hi].max()) if lo < hi else 0.0
    a1 = amp_at(f0)
    if a1 <= 0:
        return None
    hs = [amp_at(h * f0) for h in range(2, harmonics + 1) if h * f0 < f[-1]]
    return float(100 * np.sqrt(sum(v * v for v in hs)) / a1) if hs else None


def histogram(x, bins=64, lo=-128, hi=128):
    """Sample value histogram plus the plateau levels it reveals."""
    x = np.asarray(x)
    cnt, edges = np.histogram(x, bins=bins, range=(lo, hi))
    centers = (edges[:-1] + edges[1:]) / 2
    xd = despike(x)
    mid = (np.percentile(xd, 0.5) + np.percentile(xd, 99.5)) / 2
    peaks = []
    if cnt.max() > 0:
        sm = np.convolve(cnt, np.ones(3) / 3, mode="same")
        for k in np.argsort(-sm):
            if sm[k] < 0.05 * sm.max():
                break
            if all(abs(k - q) > max(2, bins // 32) for q, _ in peaks):
                peaks.append((int(k), float(centers[k])))
            if len(peaks) >= 4:
                break
    modes = sorted(c for _, c in peaks)
    span = float(np.percentile(xd, 99.5) - np.percentile(xd, 0.5))
    a = xd[xd > mid]
    b = xd[xd <= mid]
    lo_l, hi_l = (float(np.median(b)), float(np.median(a))) if len(a) and len(b) else (float(np.median(xd)),) * 2
    plateau = float(np.mean((np.abs(xd - lo_l) < 0.12 * span) | (np.abs(xd - hi_l) < 0.12 * span))) if span > 0 else 1.0
    return {"counts": cnt.tolist(), "bin_centers": centers.tolist(), "modes": modes, "low_level": lo_l,
            "high_level": hi_l, "bimodal": bool(span >= 12 and plateau > 0.6 and len(modes) >= 2),
            "plateau_fraction": round(plateau, 3)}


def measure(x, period_ns, vdiv=1.0, counts_per_div=_tb.COUNTS_PER_DIV, zero=0.0):
    """Frequency, amplitude, duty, edge times.  All amplitudes in ADC counts with a *_v twin in volts.  zero: the count that is 0 V
    (the vertical position of the channel); the *_v values of levels are relative to it."""
    x = np.asarray(x)
    xd = despike(x)
    n = len(x)
    scale = vdiv / counts_per_div
    vmin, vmax = float(np.percentile(xd, 0.2)), float(np.percentile(xd, 99.8))
    vpp = vmax - vmin
    mean = float(xd.mean())
    m = {"n": n, "period_ns": period_ns, "vmin": vmin, "vmax": vmax, "vpp": vpp, "vmean": mean,
         "vrms": float(np.sqrt(np.mean(xd ** 2))), "vac_rms": float(xd.std()),
         "raw_min": int(x.min()), "raw_max": int(x.max()),
         "vpp_v": vpp * scale, "vmin_v": (vmin - zero) * scale, "vmax_v": (vmax - zero) * scale, "vmean_v": (mean - zero) * scale,
         "vrms_v": float(np.sqrt(np.mean((xd - zero) ** 2))) * scale,
         "vac_rms_v": float(xd.std()) * scale}
    m.update(freq_hz=None, period_s=None, freq_source=None, duty=None, rise_ns=None, fall_ns=None,
             overshoot_pct=None, edges=0, kind_hint="flat" if vpp < 8 else "signal")
    if vpp < 8:
        return m
    hist = histogram(xd)
    rise, fall, mid = schmitt_edges(x)
    m["edges"] = int(len(rise) + len(fall))
    m["kind_hint"] = "logic" if hist["bimodal"] else "analog"
    e = rise if len(rise) >= len(fall) else fall
    P, regular = _period_from_edges(e)
    irregular = not regular
    m["regular"] = regular
    if irregular and m["edges"] > 150:
        m["kind_hint"] = "noise"
    if P is not None and P > 3:
        m["freq_hz"] = 1e9 / (P * period_ns)
        m["period_s"] = P * period_ns * 1e-9
        m["freq_source"] = "edges"
        # duty from rising -> next falling edge pairs
        highs = []
        for r in rise:
            nf = fall[fall > r]
            if len(nf):
                highs.append((nf[0] - r) / P)
        if highs and (len(rise) >= 2 or len(fall) >= 1):
            m["duty"] = float(np.median(highs))
    elif vpp >= 12 and not irregular:
        sp = spectrum(xd, period_ns)
        pk = spectrum_peaks(sp, 1)
        if pk and pk[0]["freq_hz"] > 1.5 * sp["bin_hz"]:
            m["freq_hz"], m["period_s"], m["freq_source"] = pk[0]["freq_hz"], 1 / pk[0]["freq_hz"], "fft"
    # edge times 10..90 % of the plateau levels
    if hist["bimodal"] and m["kind_hint"] != "noise":
        lo_l, hi_l = hist["low_level"], hist["high_level"]
        span = hi_l - lo_l
        t10, t90 = lo_l + 0.1 * span, lo_l + 0.9 * span
        xs = xd.astype(float)

        def edge_time(pos, rising):
            i = int(np.floor(pos))
            a = i
            while a > 0 and ((xs[a] > t10) if rising else (xs[a] < t90)):
                a -= 1
            b = i
            while b < n - 1 and ((xs[b] < t90) if rising else (xs[b] > t10)):
                b += 1
            def cross(j0, j1, lvl):
                return j0 + (lvl - xs[j0]) / (xs[j1] - xs[j0]) if xs[j1] != xs[j0] else float(j0)
            if rising:
                return cross(a, a + 1, t10), cross(b - 1, b, t90)
            return cross(a, a + 1, t90), cross(b - 1, b, t10)
        for key, arr, rs in (("rise_ns", rise, True), ("fall_ns", fall, False)):
            vals = []
            for pos in arr[1:-1] if len(arr) > 2 else arr:
                try:
                    p1, p2 = edge_time(pos, rs)
                    if 0 < p2 - p1 < 400:
                        vals.append(p2 - p1)
                except IndexError:
                    pass
            if vals:
                m[key] = float(np.median(vals)) * period_ns
        m["edge_limited"] = bool((m["rise_ns"] or 1e9) < 2 * period_ns and (m["fall_ns"] or 1e9) < 2 * period_ns)
        m["overshoot_pct"] = float(100 * max(vmax - hi_l, lo_l - vmin, 0) / span) if span else None
        m["high_level"], m["low_level"] = hi_l, lo_l
    return m
