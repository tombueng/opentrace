"""Scope API on the simulator."""
import sys

import numpy as np
import pytest

from opentrace import AcquisitionTimeout, AnalysisMissing, Scope, _tb, scope as scope_mod

try:
    import analysis  # noqa: F401
    HAVE_ANALYSIS = True
except Exception:
    HAVE_ANALYSIS = False
needs_analysis = pytest.mark.skipif(not HAVE_ANALYSIS, reason="tools/analysis not available")


def make(source, tb, level=0, slope="rise", **kw):
    sc = Scope.sim(source, **kw)
    sc.configure(timebase=tb, trigger={"level": level, "slope": slope, "mode": "auto"})
    return sc


def test_configure_validation():
    sc = Scope.sim("sine")
    with pytest.raises(ValueError):
        sc.configure(timebase=3)
    with pytest.raises(ValueError):
        sc.configure(trigger={"slope": "sideways"})
    with pytest.raises(ValueError):
        sc.configure(trigger={"source": "ch2"})
    with pytest.raises(ValueError):
        sc.configure(trigger={"bogus": 1})
    c = sc.configure(timebase=13, trigger={"slope": "fall", "mode": "normal", "level_v": 1.0})
    assert c["sample_period_ns"] == _tb.sample_period_ns(13) and c["slope"] == "fall" and c["level"] == 25.0
    assert sc.transport.slope == 1 and not sc.transport.auto


def test_capture_n_and_raw_vs_despiked():
    sc = make("dc", 12, spike_rate=0.003, level=100)
    recs = sc.capture(5, raw=False)
    assert len(recs) == 5 and [r.index for r in recs] == [0, 1, 2, 3, 4]
    assert all(r.n == 4064 and r.timebase == 12 for r in recs)
    assert max(int(np.abs(r.ch1.astype(int) - 30).max()) for r in recs) <= 8          # spikes removed
    assert max(int(np.abs(r.raw1.astype(int) - 30).max()) for r in recs) > 12          # but kept in raw1
    raw = sc.capture(3, raw=True)
    assert raw[0].ch1 is raw[0].raw1
    assert all(not r.triggered for r in recs)                                             # forced by auto


def test_capture_timeout():
    sc = make("sine", 13, level=100)
    sc.configure(trigger={"mode": "normal"})
    with pytest.raises(AcquisitionTimeout):
        sc.grab(timeout_ms=100)
    assert sc.capture(2, skip_timeouts=True, timeout_ms=50) == []


def test_unconfigured_scope_uses_default_timebase():
    sc = Scope.sim("sine")
    r = sc.grab()
    assert r.timebase == Scope.DEFAULT_TIMEBASE


@pytest.mark.parametrize("source,kw,tb,expect", [
    ("sine", {"freq": 2e3}, 14, 2e3), ("sine", {"freq": 25e3}, 12, 25e3), ("square", {"freq": 10e3}, 13, 10e3),
    ("pwm", {"freq": 5e3, "duty": 0.25}, 13, 5e3), ("ringing", {"freq": 20e3}, 12, 20e3)])
def test_measure_frequency(source, kw, tb, expect):
    sc = make(source, tb, level=15 if source != "sine" else 0, **kw)
    m = sc.measure(sc.grab())
    assert m["freq_hz"] == pytest.approx(expect, rel=0.01)


def test_measure_amplitudes_duty_edges():
    sc = make("pwm", 12, level=30, freq=5e3, duty=0.25, rise_ns=400)
    m = sc.measure(sc.grab())
    assert m["duty"] == pytest.approx(0.25, abs=0.02)
    assert m["vpp"] == pytest.approx(66, abs=4) and m["vpp_v"] == pytest.approx(66 / 25, abs=0.2)
    assert m["rise_ns"] == pytest.approx(400 * 0.8, rel=0.25) and m["kind_hint"] == "logic"
    sc = make("sine", 14, freq=2e3, amp=50)
    m = sc.measure(sc.grab())
    assert m["vpp"] == pytest.approx(100, abs=4) and m["vrms"] == pytest.approx(50 / 2 ** 0.5, rel=0.1)
    assert abs(m["vmean"]) < 3


def test_measure_flat_and_both_channels():
    sc = make("dc", 12, level=100)
    m = sc.measure(sc.grab())
    assert m["kind_hint"] == "flat" and m["freq_hz"] is None
    sc = make("sine", 13, freq=4e3, ch2="inverse")
    both = sc.measure(channel="both")
    assert set(both) == {"ch1", "ch2"} and both["ch2"]["freq_hz"] == pytest.approx(4e3, rel=0.01)


def test_fft_peak_and_thd():
    sc = make("sine", 13, freq=6e3, amp=80)
    f = sc.fft(sc.grab())
    assert f["peaks"][0]["freq_hz"] == pytest.approx(6e3, rel=0.01)
    assert f["peaks"][0]["amp_counts"] == pytest.approx(80, rel=0.1)
    assert f["thd_pct"] < 3
    sq = make("square", 13, freq=5e3)
    t = sq.fft(sq.grab())["thd_pct"]
    assert t > 20                                      # a square wave is full of harmonics
    full = sc.fft(sc.last, full=True)
    assert len(full["freq_hz"]) == len(full["db"]) > 100


def test_histogram_bimodal_square():
    sc = make("square", 13, freq=5e3)
    h = sc.histogram(sc.grab())
    assert h["bimodal"] and len(h["modes"]) >= 2 and h["low_level"] < -40 and h["high_level"] > 40
    sc = make("sine", 13, freq=5e3)
    assert not sc.histogram(sc.grab())["bimodal"]


def test_sweep_frequency_table():
    sc = make("sine", 14)
    res = sc.sweep("sim.freq", [1e3, 2e3, 4e3], metrics=("freq_hz", "vpp"))
    assert [r["freq_hz"] for r in res.rows] == pytest.approx([1e3, 2e3, 4e3], rel=0.02)
    t = res.table()
    assert "sim.freq" in t.splitlines()[0] and len(t.splitlines()) == 4
    assert res.to_dict()["param"] == "sim.freq"


def test_sweep_timebase_and_custom_setter():
    sc = make("sine", 14, freq=20e3)
    res = sc.sweep("timebase", [11, 12, 13], metrics=("freq_hz",))
    assert [r["sample_period_ns"] for r in res.rows] == [40.0, 100.0, 200.0]
    assert res.rows[1]["freq_hz"] == pytest.approx(20e3, rel=0.02)
    seen = []
    res = sc.sweep("thing", [1, 2], metrics=("vpp",), setter=seen.append)
    assert seen == [1, 2] and len(res.rows) == 2
    with pytest.raises(ValueError):
        sc.sweep("nonsense", [1])


def test_sweep_level_normal_mode_shows_timeouts():
    sc = make("sine", 13, freq=5e3, amp=60)
    sc.configure(trigger={"mode": "normal"})
    res = sc.sweep("level", [0, 40, 90], metrics=("freq_hz",))
    assert res.rows[0]["freq_hz"] is not None and res.rows[2].get("note") == "timeout"


def test_search_glitch_and_runt_and_conditions():
    sc = make("pwm", 12, level=30, freq=5e3, glitch_every_ns=3e6, glitch_phase_ns=1.07e6, glitch_width_ns=500, glitch_amp=-40)
    res = sc.search("glitch", max_records=60)
    assert res.hits and res.hits[0]["reason"]["glitches"]
    assert res.to_dict()["hits"][0]["record"]["n"] == 4064
    clean = make("sine", 13, freq=5e3)
    assert clean.search("glitch", max_records=15).hits == []
    f = make("sine", 14, freq=1e3).search("freq>500", max_records=3)
    assert f.hits and f.hits[0]["reason"]["freq_hz"] == pytest.approx(1e3, rel=0.02)
    assert make("dc", 12, level=100).search("forced", max_records=2).hits
    assert make("sine", 13, freq=5e3).search(lambda r: r.index == 2, max_records=10).hits[0]["record_index"] == 2
    with pytest.raises(ValueError):
        clean.search("what is this")


def test_find_runts():
    x = np.zeros(400)
    x[100:120] = 60
    x[200:210] = 30
    x[300:320] = 60
    r = scope_mod.find_runts(x)
    assert len(r) == 1 and r[0]["index"] == 200


def test_find_glitches_ignores_single_sample_spikes():
    x = np.zeros(300)
    x[50] = 60                       # front-end spike
    x[150:153] = 50                  # real narrow pulse
    g = scope_mod.find_glitches(x)
    assert [q["index"] for q in g] == [150]
    assert len(scope_mod.find_glitches(x, include_single=True)) == 2


def test_find_pattern_template_and_bits():
    sc = make("uart", 14, level=30, slope="fall")
    rec = sc.grab()
    tmpl = rec.ch1[2000:2200].astype(float)
    hits = sc.find_pattern(tmpl, rec, threshold=0.95)
    assert any(abs(h["index"] - 2000) <= 1 and h["score"] > 0.95 for h in hits)
    # start bit + 'H' (0x48 = 01001000, LSB first 0,0,0,1,0,0,1,0) as a bit string: 0 + 00010010 + 1
    hits = sc.find_pattern("0000100101", rec, bit_ns=1e9 / 115200, threshold=0.85)
    assert hits and abs(hits[0]["time_ns"]) < 3e4
    with pytest.raises(ValueError):
        sc.find_pattern("0101", rec)


def test_watch_reports_frequency_change_and_recovery():
    sc = make("sine", 14, freq=2e3)
    t = sc.transport
    orig = t.acquire
    state = {"n": 0}

    def acquire(*a, **k):
        state["n"] += 1
        if state["n"] == 12:
            t.set_source(freq=3e3)
        if state["n"] == 20:
            t.set_source(freq=2e3)
        return orig(*a, **k)
    t.acquire = acquire
    seen = []
    res = sc.watch(records=28, metrics=("freq_hz",), on_event=seen.append)
    kinds = [(e["type"], e.get("metric")) for e in res["events"]]
    assert ("change", "freq_hz") in kinds and ("recovered", "freq_hz") in kinds
    assert res["baseline"]["freq_hz"] == pytest.approx(2e3, rel=0.02) and seen == res["events"]
    ch = next(e for e in res["events"] if e["type"] == "change")
    assert ch["value"] == pytest.approx(3e3, rel=0.02) and ch["record"] == 11


def test_watch_timeouts_forced_and_glitch():
    sc = make("sine", 13, freq=5e3, level=100)
    res = sc.watch(records=8, baseline=2)
    assert sum(e["type"] == "forced" for e in res["events"]) == 8
    sc = make("sine", 13, freq=5e3, level=100)
    sc.configure(trigger={"mode": "normal"})
    res = sc.watch(records=4, timeout_ms=50)
    assert [e["type"] for e in res["events"]] == ["timeout"] * 4
    sc = make("pwm", 12, level=30, glitch_every_ns=1.5e6, glitch_phase_ns=1.07e6, glitch_width_ns=500, glitch_amp=-40)
    assert any(e["type"] == "glitch" for e in sc.watch(records=40, baseline=3)["events"])


def test_watch_duration_uses_scope_time():
    sc = make("sine", 14)
    res = sc.watch(duration_s=0.2)
    assert 0.2 <= res["elapsed_s"] < 0.25 and res["records"] >= 10


def test_auto_timebase_periodic():
    for f in (300.0, 5e3, 80e3):
        sc = Scope.sim("sine", freq=f)
        c = sc.configure(timebase="auto", trigger={"level": "auto"})
        periods = c["record_ns"] * f * 1e-9
        assert 2 <= periods <= 10, (f, c)
        r = sc.grab()
        assert sc.measure(r)["freq_hz"] == pytest.approx(f, rel=0.03)
    assert Scope.sim("dc").configure(timebase="auto")["timebase"] == Scope.DEFAULT_TIMEBASE


def test_record_files_round_trip(tmp_path):
    sc = make("sine", 13, freq=5e3)
    for name in ("a.npz", "a.jsonl"):
        out = sc.record(tmp_path / name, 4)
        assert out["records"] == 4
        recs, meta = Scope.load(tmp_path / name)
        assert len(recs) == 4 and recs[0].n == 4064 and meta["timebase"] == 13
        assert recs[2].timebase == 13 and recs[2].index >= 0
    recs, _ = Scope.load(tmp_path / "a.npz")
    assert recs[0].ch2 is not None
    sc.record(tmp_path / "b.jsonl", 2, samples="edges")
    with pytest.raises(ValueError):
        Scope.load(tmp_path / "b.jsonl")
    with pytest.raises(ValueError):
        sc.record(tmp_path / "c.txt", 1)


def test_record_to_dict_modes():
    sc = make("square", 13, freq=5e3)
    r = sc.grab()
    assert len(r.to_dict("full")["ch1"]) == 4064
    assert "ch1" not in r.to_dict("none") and "ch1_edges" in r.to_dict("edges")
    d = r.to_dict("minmax:32")
    assert len(d["ch1_min"]) == 127 and "ch1_b64" in r.to_dict("lossless")
    assert r.time_ns()[2022] == 0 and r.volts(1).shape == (4064,)
    with pytest.raises(ValueError):
        r.to_dict("nope")


@needs_analysis
def test_decode_uart_and_can_and_spi():
    sc = make("uart", 15, level=30, slope="fall")
    res = sc.decode(rec=sc.grab(raw=True))
    assert res[0]["protocol"] == "UART" and "Hello OpenTrace" in res[0]["text"]
    res = sc.decode("uart", baud=115200)
    assert res and "Hello" in res[0]["text"]
    sc = make("can", 12, level=30, slope="fall")
    assert "0x123" in sc.decode(rec=sc.grab(raw=True))[0]["text"]
    sc = make("spi", 11, level=30)
    assert sc.decode("spi")[0]["protocol"] == "SPI"
    sc = make("i2c", 14, level=30, slope="fall")
    assert sc.decode("i2c")[0]["protocol"] == "I2C"
    with pytest.raises(ValueError):
        sc.decode("morse")


@needs_analysis
def test_insights_and_search_bytes():
    sc = make("sine", 14, freq=1e3)
    cards = sc.insights(sc.grab(raw=True))
    assert cards and {"id", "title", "lines", "severity"} <= set(cards[0])
    u = make("uart", 15, level=30, slope="fall")
    hit = u.search("bytes=OpenTrace", max_records=5)
    assert hit.hits


def test_analysis_missing_message(monkeypatch):
    monkeypatch.setitem(sys.modules, "analysis", None)
    sc = make("sine", 14)
    with pytest.raises(AnalysisMissing, match="tools/analysis"):
        sc.insights()
    with pytest.raises(AnalysisMissing):
        sc.decode()
    assert sc.info()["analysis"] is False
    assert sc.measure()["freq_hz"]


def test_info():
    sc = make("sine", 13)
    i = sc.info()
    assert i["samples"] == 4064 and i["trigger"]["trigger_index"] == 2022 and i["sample_period_ns"] == 200.0
    assert i["transport"]["transport"] == "sim"
