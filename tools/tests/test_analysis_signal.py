"""Signal primitives on synthetic 8-bit records (noise +-2 counts, single-sample spikes)."""
import numpy as np
import pytest

import analysis_synth as S
from analysis import signal as sg


def square(freq, period_ns, seed=1, lo=-40, hi=40, duty=0.5, rise_ns=None, n=S.N, t0_ns=0.0):
    r = S.rng(seed)
    P = 1e9 / freq
    tg = []
    k = 0
    while k * P < n * period_ns + P:
        tg += [k * P + 0.3 * P + t0_ns, k * P + (0.3 + duty) * P + t0_ns]
        k += 1
    return S.to_adc(S.toggles_render(False, tg, lo, hi, period_ns, 0.0, rise_ns=rise_ns), r)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_levels_square_with_spikes(seed):
    x = square(100e3, 100.0, seed)
    lv = sg.find_levels(x)
    assert lv.bimodal
    assert abs(lv.low + 40) <= 1.5 and abs(lv.high - 40) <= 1.5
    assert 0.5 < lv.noise < 1.6
    assert lv.usable


def test_levels_dc_and_sine_are_not_bimodal():
    r = S.rng()
    dc = S.to_adc(np.full(S.N, 17.0), r)
    lv = sg.find_levels(dc)
    assert not lv.bimodal and not lv.usable
    sine = S.to_adc(S.sine(10e3, 50, 1000.0), r)
    assert not sg.find_levels(sine).bimodal


def test_noise_estimate_ignores_spikes_and_edges():
    r = S.rng(5)
    x = S.to_adc(np.zeros(S.N), r, noise=1.0, spike_rate=1 / 300.0)
    assert 0.8 < sg.noise_rms(x) < 1.3


def test_histogram_and_despike():
    x = np.zeros(100)
    x[50] = 100
    assert sg.despike(x)[50] == 0
    h = sg.histogram(np.array([0, 0, 5], dtype=np.int8))
    assert h[128] == 2 and h[133] == 1


def test_digitize_hysteresis_no_chatter():
    # slow noisy ramp through the threshold: a plain comparator would chatter, the Schmitt trigger switches once
    r = S.rng(2)
    x = np.concatenate([np.full(200, -40.0), np.linspace(-40, 40, 400), np.full(200, 40.0)]) + r.normal(0, 2.5, 800)
    d = sg.digitize(x, -40, 40, hyst=0.3)
    assert np.sum(d[1:] != d[:-1]) == 1


def test_edge_interpolation_subsample():
    period = 100.0
    # edges at known non-sample-aligned times
    tg = [10234.0, 20517.0, 30003.0, 41111.0]
    x = S.to_adc(S.toggles_render(False, tg, -40, 40, period, rise_ns=250.0), S.rng(3), noise=0.4, spike_rate=0)
    p = sg.prepare(x, period)
    assert len(p.edges) == 4
    err = np.abs(p.edges.t * period - np.array(tg))
    assert err.max() < 0.15 * period, err
    assert list(p.edges.rising) == [True, False, True, False]


@pytest.mark.parametrize("period", [10.0, 100.0, 1000.0])
def test_frequency_duty_measure(period):
    f = 0.02e9 / period            # 20 samples per period
    x = square(f, period, duty=0.3)
    m = sg.measure(sg.prepare(x, period))
    assert m.periodic
    assert abs(m.freq_hz - f) / f < 2e-3
    assert abs(m.duty - 0.3) < 0.03
    assert m.jitter_ns is not None and m.jitter_ns < 0.3 * period


def test_rise_time_and_overshoot_measure():
    period = 10.0
    x = square(1e6, period, rise_ns=60.0)       # 60 ns linear edge: 10-90 % = 48 ns
    m = sg.measure(sg.prepare(x, period))
    assert 38 < m.rise_ns < 58 and 38 < m.fall_ns < 58
    assert not m.edge_time_limited
    assert m.overshoot_pct == 0
    # with overshoot
    r = S.rng(4)
    tg = [i * 500.0 for i in range(1, 40)]
    v = S.add_ringing(S.toggles_render(False, tg, -50, 50, period), tg, False, 100, period, 0.0, 8e6, 0.2)
    m2 = sg.measure(sg.prepare(S.to_adc(v, r), period))
    assert 12 < m2.overshoot_pct < 30


def test_jitter_measure():
    r = S.rng(6)
    period = 10.0
    P = 2000.0
    tg = []
    for k in range(1, 20):
        j = r.normal(0, 8.0)
        tg += [k * P + 300 + j, k * P + 300 + P / 2 + j]
    x = S.to_adc(S.toggles_render(False, tg, -40, 40, period), r)
    m = sg.measure(sg.prepare(x, period))
    assert 3 < m.jitter_ns < 16


def test_spectrum_peak_and_thd():
    r = S.rng()
    x = S.to_adc(S.sine(12345.0, 60, 1000.0), r)
    f, a, prom = sg.dominant_frequency(x, 1000.0)
    assert abs(f - 12345.0) < 20
    assert abs(a - 60) < 3
    assert prom > 50
    t = sg.thd(x, 1000.0)
    assert t["thd"] < 0.03
    tri = S.to_adc(S.triangle(10e3, 60, 1000.0), r)
    t2 = sg.thd(tri, 1000.0)
    assert 0.08 < t2["thd"] < 0.18             # theory 12.1 %
    sq = sg.thd(square(10e3, 1000.0, duty=0.5), 1000.0)
    assert sq["thd"] > 0.3


def test_bit_time_estimate():
    r = S.rng(7)
    bits = r.integers(0, 2, 400)
    widths = []
    run = 1
    for a, b in zip(bits[:-1], bits[1:]):
        if a == b:
            run += 1
        else:
            widths.append(run)
            run = 1
    w = np.array(widths) * 86.8 + r.normal(0, 0.8, len(widths))
    g = sg.estimate_bit_time(w)
    assert abs(g.T - 86.8) < 0.5
    assert g.residual < 0.05
    assert sg.snap_rate(115384, [9600, 115200, 230400]) == 115200
    assert sg.snap_rate(100000, [9600, 115200, 230400]) is None


def test_glitch_detection():
    x = square(100e3, 100.0)
    xs = x.copy()
    xs[1000] = 120
    xs[2500] = -120
    lv = sg.find_levels(xs)
    gl = [g for g in sg.find_glitches(xs, lv) if g.kind == "spike" and abs(g.amplitude) > 60]
    assert {g.index for g in gl} == {1000, 2500}
