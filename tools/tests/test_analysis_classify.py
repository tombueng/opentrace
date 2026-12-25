"""Signal classification: DC, sine, square/PWM, triangle/saw, noise, burst, ringing, glitches, blocks."""
import numpy as np
import pytest

import analysis_synth as S
from analysis import classify as cl


def toggles_square(freq, period_ns, duty=0.5, lead=1234.0, n=S.N):
    P = 1e9 / freq
    tg, k = [], 0
    while lead + k * P < n * period_ns:
        tg += [lead + k * P, lead + k * P + duty * P]
        k += 1
    return tg


def top(info, kind=None):
    c = info.best
    assert c is not None
    if kind:
        assert c.kind == kind, info.candidates
    return c


def kinds(info):
    return [c.kind for c in info.candidates]


def test_dc():
    x = S.to_adc(np.full(S.N, 30.0), S.rng(1))
    info = cl.analyze(x, 1000.0)
    c = top(info, "dc")
    assert c.confidence > 0.9
    assert abs(c.params["level"] - 30) < 1


@pytest.mark.parametrize("seed,freq,period", [(1, 10e3, 1000.0), (2, 1e6, 10.0), (3, 123e3, 200.0), (4, 100.0, 200000.0)])
def test_sine(seed, freq, period):
    x = S.to_adc(S.sine(freq, 55, period, offset=5), S.rng(seed))
    info = cl.analyze(x, period)
    c = top(info, "sine")
    assert c.confidence > 0.8
    assert abs(c.params["freq_hz"] - freq) / freq < 5e-3
    assert c.params["thd"] < 0.03
    assert "triangle" not in kinds(info) or info.get("triangle").confidence < 0.4


def test_triangle_and_sawtooth():
    r = S.rng(2)
    info = cl.analyze(S.to_adc(S.triangle(10e3, 55, 1000.0), r), 1000.0)
    c = top(info, "triangle")
    assert c.confidence > 0.8 and abs(c.params["freq_hz"] - 10e3) < 50
    assert info.get("sine") is None or info.get("sine").confidence < 0.4
    info = cl.analyze(S.to_adc(S.sawtooth(10e3, 55, 1000.0), r), 1000.0)
    c = top(info, "sawtooth")
    assert c.confidence > 0.8 and c.params["rising"]


def test_square_and_pwm():
    r = S.rng(3)
    x = S.to_adc(S.toggles_render(False, toggles_square(50e3, 100.0), -40, 40, 100.0), r)
    info = cl.analyze(x, 100.0)
    c = top(info, "square")
    assert abs(c.params["freq_hz"] - 50e3) < 100
    assert c.confidence > 0.9
    x = S.to_adc(S.toggles_render(False, toggles_square(50e3, 100.0, duty=0.2), -40, 40, 100.0), r)
    info = cl.analyze(x, 100.0)
    c = top(info, "pwm")
    assert abs(c.params["duty"] - 0.2) < 0.02


def test_two_periods_only():
    x = S.to_adc(S.toggles_render(False, toggles_square(10e3, 100.0 * 10, lead=20000.0, n=S.N), -40, 40, 1000.0), S.rng(4))
    info = cl.analyze(x, 1000.0)
    assert info.best.kind in ("square", "pwm")


def test_noise():
    x = S.to_adc(S.rng(5).normal(0, 15, S.N), S.rng(5))
    info = cl.analyze(x, 100.0)
    top(info, "noise")


def test_sine_in_noise_still_sine():
    x = S.to_adc(S.sine(20e3, 40, 500.0), S.rng(6), noise=4.0)
    info = cl.analyze(x, 500.0)
    assert info.best.kind == "sine"
    assert abs(info.best.params["freq_hz"] - 20e3) < 100


def test_ringing_params():
    period = 10.0
    tg = toggles_square(250e3, period, lead=1000.0)
    v = S.add_ringing(S.toggles_render(False, tg, -50, 50, period), tg, False, 100, period, 0.0, 8.2e6, 0.38)
    info = cl.analyze(S.to_adc(v, S.rng(7)), period)
    ring = info.ring
    assert ring is not None
    assert info.get("ringing").confidence >= 0.7
    assert abs(ring.freq_hz - 8.2e6) / 8.2e6 < 0.04
    assert 33 <= ring.overshoot_pct <= 43
    # exp(-pi*a/w) = 0.38 -> a = 0.308 w -> tau = 1/a
    tau_true = 1 / (0.308 * 2 * np.pi * 8.2e6) * 1e9
    assert abs(ring.tau_ns - tau_true) / tau_true < 0.25
    assert 0.2 < ring.zeta < 0.4
    # square wave is still recognised
    assert info.get("square") is not None


def test_no_ringing_on_clean_square():
    x = S.to_adc(S.toggles_render(False, toggles_square(250e3, 10.0), -50, 50, 10.0), S.rng(8))
    assert cl.analyze(x, 10.0).ring is None


def test_ring_is_not_reported_for_noise_or_sine():
    for v in (S.sine(1e6, 50, 10.0), np.zeros(S.N)):
        assert cl.analyze(S.to_adc(v, S.rng(9)), 10.0).ring is None


def test_glitches():
    x = S.to_adc(np.full(S.N, 10.0), S.rng(1), spike_rate=0)
    x[500] = 70
    x[1500] = -50
    info = cl.analyze(x, 100.0)
    g = info.get("glitches")
    assert g is not None and g.params["n"] == 2
    # runt pulse in a clock
    period = 10.0
    tg = toggles_square(500e3, period, lead=500.0)           # 2 us period
    tg2 = sorted(tg + [20000.0, 20025.0])
    tg2 = [t for t in tg2 if not (19000 < t < 21000) or t in (20000.0, 20025.0)]
    v = S.toggles_render(False, tg2, -40, 40, period, rise_ns=8.0)
    info = cl.analyze(S.to_adc(v, S.rng(2), spike_rate=0), period)
    assert info.get("glitches") is not None


def test_sine_burst():
    period = 100.0
    v = S.sine_burst(1e6, 50, period, start_ns=100e3, length_ns=60e3)
    info = cl.analyze(S.to_adc(v, S.rng(3)), period)
    b = info.get("burst")
    assert b is not None and info.burst.n_bursts == 1
    assert abs(info.burst.burst_ns - 60e3) < 4e3
    assert abs(info.burst.segments[0][0] * period - 100e3) < 2.5e3
    # repeating bursts
    v = S.sine_burst(1e6, 50, period, start_ns=20e3, length_ns=30e3, repeat_ns=100e3)
    info = cl.analyze(S.to_adc(v, S.rng(3)), period)
    assert info.burst.n_bursts >= 4
    assert abs(info.burst.repeat_ns - 100e3) < 3e3


def test_digital_burst():
    period = 100.0
    bits = [1, 0, 1, 1, 0, 0, 1, 0, 1, 0, 0, 1, 1, 1, 0, 1]
    tg, _ = S.nrz_toggles([0] + bits + [0], 2000.0, 80e3, 0)
    x = S.to_adc(S.toggles_render(False, tg, -40, 40, period), S.rng(4))
    info = cl.analyze(x, period)
    assert info.burst is not None
    assert abs(info.burst.burst_ns - 32e3) < 8e3


def test_repeating_block_period():
    r = S.rng(11)
    bits = list(r.integers(0, 2, 40))
    period = 100.0
    x = S.packet_record(bits, 1000.0, 130e3, period, lead_ns=9000.0, r=S.rng(12))
    info = cl.analyze(x, period)
    p = info.pattern
    assert p is not None, info.candidates
    assert abs(p.period_ns - 130e3) < 600
    assert p.repeats > 2.5
    assert p.edges_per_period >= 8
    assert info.get("repeating_pattern").confidence > 0.8


def test_square_wave_is_not_a_repeating_block():
    x = S.to_adc(S.toggles_render(False, toggles_square(250e3, 10.0), -50, 50, 10.0), S.rng(8))
    assert cl.analyze(x, 10.0).pattern is None


def test_summary_hints():
    x = S.to_adc(S.sine(10e3, 50, 1000.0), S.rng(1))
    info = cl.analyze(x, 1000.0)
    assert abs(info.period_ns - 1e5) < 500
    assert info.summary()["kind"] == "sine"
