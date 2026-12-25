"""Test signals with a known value of every integrity quantity (records of 4064 raw int8 samples, the trigger edge at index 2022).

Every generator returns (record, truth): the record as numpy int8, the truth as a dict of the exact values the analysis has to find. Counts: uvc = 40 mV per
count (1 V/div), 3.3 V logic = 82.5 counts. Time unit: samples (the period of one sample is the parameter ts_ns of the caller)."""
import numpy as np

CENTER = 2022
N = 4064
SW = 82.5                      # counts of a 3.3 V swing at 40 mV per count


def _q(y, rng=None, noise=0.0):
    if noise:
        y = y + (rng or np.random.default_rng(1)).normal(0, noise, len(y))
    return np.clip(np.round(y), -127, 127).astype(np.int8)


def _t(phase):
    return np.arange(N) - CENTER - phase          # time in samples, 0 = the trigger edge's 50 % point (phase in samples, -0.5 .. 0.5)


def ramp_edge(t, tr):
    """0 -> 1 with a linear ramp whose 10-90 % time is tr (samples)"""
    w = max(tr / 0.8, 1e-9)
    return np.clip(t / w + 0.5, 0, 1)


def rc_edge(t, tr):
    tau = tr / 2.1972
    return np.where(t < 0, 0.0, 1 - np.exp(-np.maximum(t, 0) / tau))


def square(period, tr=0.0, duty=0.5, lo=0.0, hi=SW, phase=0.0, shape="ramp", noise=0.0, seed=1, jitter=0.0, droop=0.0, ring=None, glitch=None):
    """a square wave, rising edge at t = 0.
    tr: 10-90 % time (samples); shape 'ramp' or 'rc'; ring = (zeta, f_ring in cycles per sample) second-order response instead; jitter: rms of the edge times (samples);
    droop: fraction of the swing lost over the high time (linear); glitch: list of (centre_t, width, height_fraction)"""
    rng = np.random.default_rng(seed)
    t = _t(phase)
    y = np.full(N, lo, float)
    k0 = int(np.floor(t[0] / period)) - 1
    k1 = int(np.ceil(t[-1] / period)) + 1
    for k in range(k0, k1 + 1):
        j = rng.normal(0, jitter) if jitter else 0.0
        tr_ = t - (k * period + j)
        tf_ = t - (k * period + duty * period + j)
        if ring is not None:
            z, f = ring
            wn = 2 * np.pi * f / np.sqrt(1 - z * z)
            def step(x):
                xs = np.maximum(x, 0)
                return np.where(x < 0, 0.0, 1 - np.exp(-z * wn * xs) * (np.cos(wn * np.sqrt(1 - z * z) * xs) + z / np.sqrt(1 - z * z) * np.sin(wn * np.sqrt(1 - z * z) * xs)))
            # the 50 % crossing of the step response is at ~ 1.0 / wn; shift so that the crossing is at t = 0
            sh = _cross50(z, wn)
            up, dn = step(tr_ + sh), step(tf_ + sh)
        elif shape == "rc":
            up, dn = rc_edge(tr_, tr), rc_edge(tf_, tr)
        else:
            up, dn = ramp_edge(tr_, tr), ramp_edge(tf_, tr)
        y += (hi - lo) * (up - dn)
        if droop:
            mask = (tr_ >= 0) & (tf_ < 0)
            y[mask] -= (hi - lo) * droop * (tr_[mask] / (duty * period))
    if glitch:
        for c, w, h in glitch:
            m = (t >= c - w / 2) & (t < c + w / 2)
            y[m] = np.maximum(y[m], lo + (hi - lo) * h) if h > 0 else y[m]
    return _q(y, rng, noise)


def _cross50(z, wn):
    xs = np.linspace(0, 20 / wn, 20001)
    s = 1 - np.exp(-z * wn * xs) * (np.cos(wn * np.sqrt(1 - z * z) * xs) + z / np.sqrt(1 - z * z) * np.sin(wn * np.sqrt(1 - z * z) * xs))
    return -xs[np.argmax(s >= 0.5)]


def sine(period, amp=SW / 2, off=SW / 2, phase=0.0, noise=0.0, seed=1):
    t = _t(phase)
    return _q(off + amp * np.sin(2 * np.pi * t / period), np.random.default_rng(seed), noise)


def dc(level=20.0, noise=0.0, hum_amp=0.0, hum_hz=50.0, ts_ns=100000, seed=1):
    t = np.arange(N) * ts_ns * 1e-9
    y = level + hum_amp * np.sin(2 * np.pi * hum_hz * t + 0.7)
    return _q(y, np.random.default_rng(seed), noise)


def overshoot_truth(z):
    return float(np.exp(-np.pi * z / np.sqrt(1 - z * z)))
