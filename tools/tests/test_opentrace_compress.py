"""Compression round trips and rates."""
import numpy as np
import pytest

from opentrace import Scope, compress as cz


def record(source, tb=13, level=0, slope=0, **kw):
    sc = Scope.sim(source, **kw)
    sc.configure(timebase=tb, trigger={"level": level, "slope": "fall" if slope else "rise", "mode": "auto"})
    return sc.grab(raw=True)


@pytest.mark.parametrize("x", [
    np.zeros(0, np.int8), np.array([5], np.int8), np.full(100, -128, np.int8), np.arange(-128, 128, dtype=np.int8),
    np.array([127, -128] * 50, np.int8), np.random.default_rng(1).integers(-128, 128, 4064).astype(np.int8)])
def test_lossless_round_trip_edge_cases(x):
    assert (cz.decompress_lossless(cz.compress_lossless(x)) == x).all()


def test_lossless_random_walks():
    rng = np.random.default_rng(2)
    for _ in range(20):
        x = np.clip(np.cumsum(rng.integers(-4, 5, 4064)), -128, 127).astype(np.int8)
        assert (cz.decompress(cz.compress(x)) == x).all()


def test_lossless_ratio_noisy_sine():
    r = record("sine", freq=5e3)
    z = cz.compress_lossless(r.ch1)
    assert (cz.decompress_lossless(z) == r.ch1).all()
    assert cz.ratio(r.ch1, z) >= 1.5            # +-2 counts of noise cost about 4 bits per sample


def test_lossless_ratio_clean_signal():
    sc = Scope.sim("square", freq=5e3, noise=0.0, spike_rate=0)
    sc.configure(timebase=13)
    x = sc.grab(raw=True).ch1
    z = cz.compress_lossless(x)
    assert (cz.decompress_lossless(z) == x).all()
    assert cz.ratio(x, z) >= 50                 # runs of zero deltas collapse


def test_minmax_ratio_and_extremes_kept():
    r = record("sine", freq=5e3)
    x = r.ch1
    for k, minratio in ((8, 5.0), (16, 8.0), (64, 25.0)):
        z = cz.compress_minmax(x, k)
        assert cz.ratio(x, z) >= minratio
        y = cz.decompress_minmax(z)
        assert len(y) == len(x)
        mn, mx = cz.decimate_minmax(x, k)
        ymn, ymx = cz.decimate_minmax(y, k)
        assert np.abs(ymn.astype(int) - mn).max() <= 1 and np.abs(ymx.astype(int) - mx).max() <= 1
    assert cz.decompress(cz.compress(x, "minmax", k=16)).shape == x.shape


def test_edge_list_ratio_and_positions():
    sc = Scope.sim("pwm", freq=20e3, duty=0.3, noise=0.8)
    sc.configure(timebase=13, trigger={"level": 30})
    r = sc.grab(raw=True)
    z = cz.compress_edges(r.ch1)
    assert cz.ratio(r.ch1, z) >= 40
    e = cz.edge_list(r.ch1)["edges"]
    rise = [p for p, d in e if d > 0]
    assert len(rise) >= 3
    period = np.diff(rise).mean() * r.period_ns
    assert abs(period - 50e3) / 50e3 < 0.01
    y = cz.decompress(z)
    assert len(y) == len(r.ch1)
    assert np.abs(y.astype(int)[50:-50] - r.ch1[50:-50]).mean() < 6


def test_edges_of_flat_signal():
    r = record("dc")
    assert cz.edge_list(r.ch1)["edges"] == []
    assert cz.decompress(cz.compress_edges(r.ch1)).shape == r.ch1.shape


def test_compression_report_and_scope_api():
    sc = Scope.sim("uart")
    sc.configure(timebase=14, trigger={"slope": "fall", "level": 30})
    rec = sc.grab()
    rows = {r["mode"]: r for r in sc.compression_report(rec)}
    assert rows["lossless"]["lossless"] and rows["lossless"]["ratio"] > 1.4
    assert rows["minmax:16"]["ratio"] > 10 and rows["edges"]["ratio"] > 20
    assert (sc.decompress(sc.compress(rec, "lossless")) == rec.ch1).all()


def test_unknown_stream_and_mode():
    with pytest.raises(ValueError):
        cz.decompress(bytes([9, 0, 0]))
    with pytest.raises(ValueError):
        cz.compress(np.zeros(4, np.int8), "zip")
