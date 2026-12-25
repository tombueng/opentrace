"""otd peak table of the spectrum popup (0x7a SPEC), THD, windows, and the trend of a measurement (0x7b TREND, popup 300 x 100; target/otd/dsp.c, trend.c,
ui.c; host simulation, the same C code as on the device). Sources with known frequencies: a sine of 10 kHz (main peak, small THD), a square wave (odd
harmonics at -9.5 dB, -14 dB, ... and a THD of 38.9 % for the 2nd .. 5th), the raw bins, the link robustness, the trend ring (fills, min / max / mean,
selection restarts it) and the popups in the frame buffer. 4 us per sample (timebase 17): 250 kS/s, 488 Hz per bin."""
import math
import struct
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from opentrace import Scope
from opentrace.transport import SimTransport, TransportError
from test_otd_host import ASSETS, Client, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_measure import SocketTransport, spawn  # noqa: F401  (fixtures)
from test_otd_ui import count, save_png, wait_for

TB = 17
BIN_HZ = 250000 / 512
POP_Y = 36 + 8
POP_HX = 14 + 640 - 200 - 8
POP_SX = POP_HX - 208
POP_PX = 14 + 8
PK_Y = POP_Y + 120 + 8
TR_X, TR_Y, TR_W, TR_H = 14 + 640 - 300 - 8, POP_Y + 120 + 8, 300, 100


def start(spawn, tmp_path, src1, src2="dc:0", tb=TB, env=None, tag="a", files=None):
    d = tmp_path / f"ft_{tag}"
    d.mkdir(exist_ok=True)
    for n, t in (files or {"settings.cfg": "avg=8\n"}).items():
        (d / n).write_text(t)
    c, d, sc = spawn(("-t", str(tb), "-1", src1, "-2", src2), env=env, d=d)
    assert wait_for(lambda: c.status()["frames"] > 3, timeout=20)
    return c, d, sc


def peaks(sc, source="ch1", window="hann"):
    return sc.spectrum_peaks(source, window)


# peak table

@pytest.mark.parametrize("window", ["hann", "rect"])
def test_peaks_of_a_sine(spawn, tmp_path, window):
    c, d, sc = start(spawn, tmp_path, "sine:10000:75:0", tag=window)
    r = peaks(sc, "ch1", window)
    assert r["window"] == window and r["source"] == "ch1" and r["sample_period_ns"] == 4000
    assert r["bin_hz"] == pytest.approx(BIN_HZ)
    p = r["peaks"]
    assert 1 <= len(p) <= 5
    assert p[0]["freq_hz"] == pytest.approx(10000, rel=0.012), p[0]               # sub-bin interpolation: well below the bin width of 488 Hz
    assert p[0]["level_db"] == 0.0
    assert abs(p[0]["bin"] - 10000 / BIN_HZ) <= 1
    assert r["thd_percent"] is not None and r["thd_percent"] < (3.0 if window == "hann" else 6.0), r      # a clean sine (the rectangle leaks more)
    assert r["harmonics"] == 4
    for q in p[1:]:
        assert q["level_db"] < -25, q                                              # nothing but noise and leakage behind the main peak
    # CH2 (dc:0): no peak
    r2 = peaks(sc, "ch2", window)
    assert r2["peaks"] == [] and r2["thd_percent"] is None


def test_peak_frequency_follows_the_source(spawn, tmp_path):
    c, d, sc = start(spawn, tmp_path, "sine:10000:75:0", tag="f")
    for f in (4000, 7300, 12345, 31000):
        assert c.set_src(0, f"sine:{f}:75:0") == 0
        t0 = time.time()
        r = None
        while time.time() - t0 < 10:
            r = peaks(sc)
            if r["peaks"] and abs(r["peaks"][0]["freq_hz"] - f) < 0.02 * f:
                break
            time.sleep(0.1)
        assert r["peaks"] and r["peaks"][0]["freq_hz"] == pytest.approx(f, rel=0.02), (f, r["peaks"][:1])


def test_peaks_of_a_square_wave_odd_harmonics(spawn, tmp_path):
    """Square wave: harmonics at 3, 5, 7, 9 f with 1/3, 1/5, 1/7, 1/9 of the fundamental (-9.5, -14.0, -16.9, -19.1 dB), none at 2 f and 4 f; the THD of the
    2nd .. 5th harmonic is sqrt(1/9 + 1/25) = 38.9 %."""
    c, d, sc = start(spawn, tmp_path, "square:10000:60:0", tag="sq")
    r = peaks(sc, "ch1", "hann")
    p = r["peaks"]
    assert len(p) == 5, p
    freqs = sorted(round(q["freq_hz"] / 10000.0) for q in p)
    assert freqs == [1, 3, 5, 7, 9], [q["freq_hz"] for q in p]                   # odd harmonics only
    for q in p:
        h = round(q["freq_hz"] / 10000.0)
        assert q["freq_hz"] == pytest.approx(10000 * h, rel=0.02), q
        assert q["level_db"] == pytest.approx(-20 * math.log10(h), abs=2.0), (h, q)
    assert p[0]["freq_hz"] == pytest.approx(10000, rel=0.012)
    assert r["thd_percent"] == pytest.approx(38.9, abs=6.0), r["thd_percent"]
    rr = peaks(sc, "ch1", "rect")
    assert rr["thd_percent"] == pytest.approx(38.9, abs=8.0), rr["thd_percent"]    # the other window: leakage, but the same picture
    assert sorted(round(q["freq_hz"] / 10000.0) for q in rr["peaks"][:3]) == [1, 3, 5]


def test_peak_table_on_the_filtered_view_and_on_m(spawn, tmp_path):
    """The spectrum is computed from the view: a low-pass takes the harmonics of the square wave, M = CH1 + CH2 is the sum of two spectra."""
    c, d, sc = start(spawn, tmp_path, "square:10000:60:0", "sine:20000:40:0", tag="v")
    with pytest.raises(IOError):
        sc.spectrum_peaks("m")                                                      # M is off: result 2
    sc.math_set("add")
    r = wait_for(lambda: (lambda x: x if len(x["peaks"]) >= 3 else None)(sc.spectrum_peaks("m")), timeout=10)
    assert r and r["source"] == "m"
    fs = sorted(round(q["freq_hz"] / 1000) for q in r["peaks"])
    assert 10 in fs and 20 in fs and 30 in fs, fs                                  # 10 kHz and its odd harmonics + the 20 kHz sine
    sc.math_off()
    sc.filter_set(1, "lowpass", 8)                                                  # about 8 kHz cut-off at 4 us: the 3rd harmonic falls by ~9 dB more
    r1 = wait_for(lambda: (lambda x: x if x["peaks"] and x["peaks"][0]["freq_hz"] < 12000 and
                           (len(x["peaks"]) < 2 or x["peaks"][1]["level_db"] < -12) else None)(sc.spectrum_peaks("ch1", "hann")), timeout=10)
    assert r1, sc.spectrum_peaks("ch1")


def test_raw_bins(spawn, tmp_path):
    c, d, sc = start(spawn, tmp_path, "sine:10000:75:0", tag="bins")
    mag, bin_hz = sc.spectrum_bins("ch1", "hann")
    assert len(mag) == 256 and bin_hz == pytest.approx(BIN_HZ)
    k = int(np.argmax(mag[2:])) + 2
    assert abs(k * bin_hz - 10000) < 1.5 * bin_hz
    # a sine of 75 counts: bin value about 75 x 512 / 4 / 2 (Hann: coherent gain 1/2; the FFT scales by 1/512 per stage... see docs): the same for both windows
    mag_r, _ = sc.spectrum_bins("ch1", "rect")
    assert int(mag_r.max()) == pytest.approx(int(mag.max()), rel=0.45)
    part, _ = sc.spectrum_bins("ch1", "hann", first=10, count=20)
    assert len(part) == 20
    # the same numbers as the peak table
    pk = sc.spectrum_peaks("ch1", "hann")["peaks"][0]
    mag2, _ = sc.spectrum_bins("ch1", "hann")
    assert abs(pk["magnitude"] - int(mag2[pk["bin"]])) <= 0.1 * pk["magnitude"]
    assert int(mag[0]) < int(mag.max()) // 20                                      # DC is removed (the mean is subtracted)


def test_spec_link_robustness(spawn, tmp_path):
    c, d, sc = start(spawn, tmp_path, "sine:10000:75:0", tag="rob")
    rq = lambda pl: c.request(0x43, 0x7a, bytes(pl))
    assert rq([])[0] == 3 and rq([7, 0, 1])[0] == 3                                  # operation
    assert rq([0])[0] == 1 and rq([0, 0])[0] == 1                                    # short
    assert rq([0, 3, 1])[0] == 1 and rq([0, 0, 2])[0] == 1                           # source, window
    assert rq([0, 2, 1])[0] == 2                                                      # M is off
    assert rq([1, 0, 1, 0, 0, 0])[0] == 1                                            # short
    assert rq(struct.pack("<BBBHH", 1, 0, 1, 250, 10))[0] == 1                       # beyond bin 256
    assert rq(struct.pack("<BBBHH", 1, 0, 1, 0, 257))[0] == 1
    assert rq(struct.pack("<BBBHH", 1, 0, 1, 255, 1))[0] == 0
    assert len(rq(struct.pack("<BBBHH", 1, 0, 0xFF, 0, 256))) == 19 + 512
    r = rq([0, 0, 0xFF])
    assert r[0] == 0 and r[2] == 1                                                   # 0xFF = the setting of the menu (Hann)
    c.ui_key(K["VT-MATH-MENU"]); c.ui_key(K["VT-MATH-MENU"]); c.ui_key(K["VT-MATH-MENU"])
    assert c.status()["menu_page"] == 16
    c.ui_key(K["FN-2"])                                                                # WINDOW: Rect
    assert rq([0, 0, 0xFF])[2] == 0
    c.ui_key(K["FN-3"]); c.ui_key(K["FN-3"])                                           # SOURCE: CH2, M
    assert c.request(0x43, 0x71)[243:247] == bytes([0, 2, 0, 0])
    for _ in range(50):                                                               # a burst of requests keeps the device alive
        rq([0, 0, 1])
    assert c.echo(b"ok") == b"ok"


def test_status_spectrum_fields_and_popups(spawn, tmp_path):
    c, d, sc = start(spawn, tmp_path, "square:10000:60:0", tag="pop")
    assert c.status()["popups"] & 3 == 0
    c.ui_key(K["VT-MATH-MENU"]); c.ui_key(K["VT-MATH-MENU"]); c.ui_key(K["VT-MATH-MENU"])      # Spectrum page
    c.ui_key(K["FN-0"]); c.ui_key(K["FN-1"])                                                    # SPECTRUM and PEAK TABLE popups on
    assert wait_for(lambda: c.status()["popups"] & 2 and c.request(0x43, 0x71)[245] == 1, timeout=5)
    st = c.request(0x43, 0x71)
    assert st[245] == 1
    cost = wait_for(lambda: struct.unpack_from("<I", c.request(0x43, 0x71), 247)[0], timeout=5)
    assert 0 < cost < 200000                                                                    # measured on the PC (the ARM estimate is in docs/otd.md)
    time.sleep(0.8)
    fb = c.screenshot()
    for x0, y0 in ((POP_PX, PK_Y), (POP_SX, POP_Y)):                                              # both popups are drawn (not the plain background)
        reg = fb[y0:y0 + 120, x0:x0 + 200]
        assert (reg != reg[0, 0]).sum() > 1500, x0
    save_png(fb, "peaks")
    # the peak table shows 5 lines with the fundamental at 10 kHz: text pixels in the rows of the table
    reg = fb[PK_Y + 20:PK_Y + 100, POP_PX + 8:POP_PX + 192]
    assert (reg > 0x8000).sum() > 150
    st = sc.spectrum_config(window="rect")
    assert st["window"] == "rect" and st["peaks_popup"] is True
    sc.spectrum_config(peaks_popup=False, popup=False)
    time.sleep(0.6)
    st = c.request(0x43, 0x71)
    assert st[245] == 0 and not (st[82] & 2)


# trend

def test_trend_fills_and_reads(spawn, tmp_path):
    c, d, sc = start(spawn, tmp_path, "sine:10000:75:0", env={"OTD_TREND_MS": "100"}, tag="tr")
    info = sc.trend_info()
    assert info["channel"] == "ch1" and info["measurement"] == "freq" and info["capacity"] == 600 and info["interval_s"] == 0.1
    assert wait_for(lambda: sc.trend_info()["count"] >= 25, timeout=20), "the trend does not fill"
    sc.trend_select("ch1", "pkpk")
    assert sc.trend_info()["count"] <= 1 and sc.trend_info()["measurement"] == "pkpk"       # a new selection restarts the ring
    assert wait_for(lambda: sc.trend_info()["valid"] >= 30, timeout=20)
    t = sc.trend_info()
    assert t["min"] <= t["mean"] <= t["max"]
    assert t["mean"] == pytest.approx(150 * 0.04, rel=0.1)                                  # 6 V peak to peak
    assert t["age_s"] is not None and t["age_s"] < 2
    r = sc.trend_read()
    assert len(r["values"]) == t["count"] or abs(len(r["values"]) - t["count"]) <= 3
    ok = r["values"][~np.isnan(r["values"])]
    assert len(ok) >= 25 and ok.min() > 4 and ok.max() < 8
    # the points as the ring holds them: chunks
    raw = c.request(0x43, 0x7b, struct.pack("<BHH", 1, 0, 200))
    assert raw[0] == 0 and struct.unpack_from("<H", raw, 1)[0] == 0 and 25 <= struct.unpack_from("<H", raw, 3)[0] <= 200
    assert len(raw) == 5 + 9 * struct.unpack_from("<H", raw, 3)[0]
    assert c.request(0x43, 0x7b, struct.pack("<BHH", 1, 5000, 10))[1:5] == struct.pack("<HH", 5000, 0)    # beyond the end: no points
    # clear
    assert sc.trend_clear()["count"] == 0
    # M: a flat DC: the mean of M
    sc.math_set("sub")
    c.set_src(0, "dc:30"); c.set_src(1, "dc:10")
    assert wait_for(lambda: abs(sc.math_measurements()["mean"]["value"] - 0.8) < 0.02 and sc.math_measurements()["mean"]["n"] >= 8, timeout=20)
    sc.trend_select("m", "mean")
    got = wait_for(lambda: (lambda x: x if x["valid"] >= 25 and abs(x["mean"] - 0.8) < 0.03 else None)(sc.trend_info()), timeout=30)
    assert got, sc.trend_info()
    assert got["channel"] == "m" and got["max"] - got["min"] < 0.05


def test_trend_gaps_and_selection_values(spawn, tmp_path):
    c, d, sc = start(spawn, tmp_path, "dc:20", "dc:0", env={"OTD_TREND_MS": "100"}, tag="gap")
    sc.trend_select("ch1", "period")                                                          # a DC level has no period: only gaps
    time.sleep(1.5)
    info = sc.trend_info()
    assert info["count"] >= 5 and info["valid"] == 0
    r = sc.trend_read()
    assert len(r["values"]) >= 5 and np.isnan(r["values"]).all()
    # every selection is accepted, a bad one refused
    for ch in ("ch1", "ch2", "m"):
        for m in Scope.MEASUREMENTS:
            assert sc.trend_select(ch, m)["measurement"] == m
    with pytest.raises(ValueError):
        sc.trend_select("ch1", "nope")
    assert c.request(0x43, 0x7b, bytes([2, 3, 0]))[0] == 1 and c.request(0x43, 0x7b, bytes([2, 0, 14]))[0] == 1
    assert c.request(0x43, 0x7b, bytes([2]))[0] == 1 and c.request(0x43, 0x7b, bytes([9]))[0] == 3
    assert c.request(0x43, 0x7b, bytes([1, 0, 0, 201, 0]))[0] == 1 and c.request(0x43, 0x7b, bytes([1]))[0] == 1
    assert c.request(0x43, 0x7b, bytes([2, 0xFF, 0xFF]))[0] == 0                               # keep


def test_trend_popup_and_menu(spawn, tmp_path):
    c, d, sc = start(spawn, tmp_path, "sine:10000:75:0", env={"OTD_TREND_MS": "100"}, tag="tp")
    for _ in range(4):
        c.ui_key(K["VT-MATH-MENU"])
    assert c.status()["menu_page"] == 17                                                    # Trend page
    assert c.ui_key(K["FN-0"]) == 0 and c.request(0x43, 0x71)[246] == 1                    # TREND popup on
    assert c.ui_key(K["FN-1"]) == 0 and sc.trend_info()["channel"] == "ch2"                # CHANNEL
    assert c.ui_key(K["FN-1"]) == 0 and sc.trend_info()["channel"] == "m"
    assert c.ui_key(K["FN-1"]) == 0 and sc.trend_info()["channel"] == "ch1"
    assert c.ui_key(K["FN-2"]) == 0 and sc.trend_info()["measurement"] == "pkpk"           # MEASUREMENT
    assert wait_for(lambda: sc.trend_info()["valid"] >= 20, timeout=20)
    c.ui_key(K["FN-3"])                                                                    # RESTART
    assert sc.trend_info()["count"] <= 1
    assert wait_for(lambda: sc.trend_info()["valid"] >= 25, timeout=20)
    st = c.request(0x43, 0x71)
    assert st[251:253] == bytes([0, 1]) and struct.unpack_from("<HI", st, 253)[1] == 100
    time.sleep(0.5)
    fb = c.screenshot()
    reg = fb[TR_Y:TR_Y + TR_H, TR_X:TR_X + TR_W]
    assert (reg != reg[0, 0]).sum() > 3000                                                  # the popup is there
    # a plot line: the colour of CH1 (yellow) in the plot area
    YEL = (0xFF >> 3) << 11 | (0xD4 >> 2) << 5 | (0x3B >> 3)
    assert count(fb, YEL, slice(TR_Y + 20, TR_Y + 66), (TR_X, TR_X + TR_W)) > 15
    save_png(fb, "trend")
    c.ui_key(K["FN-MZERO"])                                                                # closes menus and popups
    assert c.request(0x43, 0x71)[246] == 0 and c.status()["menu_page"] == -1


def test_trend_default_interval_is_one_second(spawn, tmp_path):
    c, d, sc = start(spawn, tmp_path, "sine:10000:75:0", tag="t1")
    t0 = sc.trend_info()
    assert t0["interval_s"] == 1.0
    time.sleep(3.3)
    t1 = sc.trend_info()
    assert 2 <= t1["taken"] - t0["taken"] <= 5


def test_simulator_transport_says_not_supported():
    sc = Scope(SimTransport("sine"))
    for fn in (sc.trend_info, sc.trend_read, sc.trend_clear, lambda: sc.spectrum_bins("ch1")):
        with pytest.raises(TransportError):
            fn()
    with pytest.raises(TransportError):
        sc.trend_select("ch1", "freq")
    with pytest.raises(TransportError):
        sc.spectrum_config(window="hann")
