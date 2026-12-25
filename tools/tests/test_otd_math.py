"""otd math channel M and digital filters (target/otd/proc.c, ui.c, menu.c; host simulation, the same C code as on the device): the operations with known
sources (sine + sine, differential offset, integral of a square wave, derivative of a sine), the magenta trace and the M cards, the menu page and the keys,
the recognition on M, the filters (spikes of the source 'spiky', low-pass against noise, high-pass against an offset, median), the raw data that stay raw
(history, reference), the persisted settings and the robustness against bad parameters. The time-dependent waits are generous: under load a test may need
a second try."""
import math
import struct

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from opentrace import Scope
from opentrace.transport import SimTransport, TransportError
from test_otd_host import ASSETS, Client, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_measure import SocketTransport, spawn  # noqa: F401  (fixtures)
from test_otd_ui import count, save_png, wait_for

MAGENTA = (0xF4 >> 3) << 11 | (0x72 >> 2) << 5 | (0xB6 >> 3)            # COL_MATH
GX, GY = 14, 36
AVG8 = {"settings.cfg": "avg=8\n"}                                     # a window of 8 values: the stable values after about a second


def start(spawn, tmp_path, src1, src2=None, tb=17, files=AVG8, env=None, tag="a"):
    d = tmp_path / f"mt_{tag}"
    d.mkdir(exist_ok=True)
    for n, t in (files or {}).items():
        (d / n).write_text(t)
    args = ["-t", str(tb), "-1", src1] + (["-2", src2] if src2 else [])
    c, d, sc = spawn(tuple(args), env=env, d=d)
    sc.transport.history_request = lambda pl: c.request(0x43, 0x75, bytes(pl))
    return c, d, sc


def mtable(sc, n=8, timeout=30, pred=None):
    """the table of M once its window is full (and pred(table) holds: the statistics restart after a change of the setting, the old values may still be there)"""
    last = []

    def ok():
        t = sc.math_measurements()
        last[:] = [t]
        return t if t["math_on"] and t["pkpk"]["n"] >= n and t["mean"]["n"] >= n and (pred is None or pred(t)) else None
    t = wait_for(ok, timeout=timeout)
    assert t, ("M has no stable values", last)
    return t


def ctable(sc, ch="ch1", n=8, timeout=30):
    def ok():
        t = sc.measurements()
        return t if t[ch]["pkpk"]["n"] >= n and t[ch]["mean"]["n"] >= n else None
    t = wait_for(ok, timeout=timeout)
    assert t, "no stable values"
    return t


# the operations

def test_math_status_defaults_and_python_api(spawn, tmp_path):
    c, d, sc = start(spawn, tmp_path, "sine:10000:40:0", "sine:10000:30:0")
    st = c.request(0x43, 0x71)
    assert len(st) == 318
    assert st[231:237] == bytes([0, 0, 0, 0, 0, 0])                    # M off, SUB, auto, shift 0, cards CH2, recognition CH1/CH2
    assert st[237:243] == bytes([0, 8, 0, 0, 8, 0])                    # filters off, n = 8
    assert st[243:247] == bytes([1, 0, 0, 0])                          # Hann, source CH1, no peak table, no trend popup
    mi = sc.math_info()
    assert mi["on"] is False and mi["op"] == "sub" and mi["scale"] == "auto" and mi["gain"] == 1.0
    mi = sc.math_set("sub")
    assert mi["on"] is True and mi["op_text"] == "CH1 - CH2"
    assert sc.math_off()["on"] is False
    with pytest.raises(ValueError):
        sc.math_set("nope")
    with pytest.raises(ValueError):
        sc.math_set("sub", scale=9)
    with pytest.raises(ValueError):
        sc.filter_set(1, "lowpass", n=1)
    with pytest.raises(ValueError):
        sc.filter_set(3, "lowpass")


def test_math_sub_and_add_of_two_sines(spawn, tmp_path):
    """CH1 = 40 counts, CH2 = 30 counts, same frequency and phase: CH1 - CH2 has 10 counts of amplitude, CH1 + CH2 70."""
    c, d, sc = start(spawn, tmp_path, "sine:10000:40:0", "sine:10000:30:0")
    sc.math_set("sub")
    t = mtable(sc)
    assert t["shift"] == 0
    assert t["pkpk"]["value"] == pytest.approx(20 * 0.04, rel=0.15)                # 20 counts peak to peak = 0.8 V
    assert abs(t["mean"]["value"]) < 0.05
    assert t["rms"]["value"] == pytest.approx(10 / math.sqrt(2) * 0.04, rel=0.2)
    assert t["freq"]["ok"] and t["freq"]["value"] == pytest.approx(10000, rel=0.02)    # M has a frequency, too
    sc.math_set("add")
    t = mtable(sc, pred=lambda t: t["pkpk"]["value"] > 2)
    assert t["pkpk"]["value"] == pytest.approx(140 * 0.04, rel=0.1)                # 5.6 V
    assert t["max"]["value"] == pytest.approx(70 * 0.04, rel=0.1)
    # the channels themselves are not touched by M
    ch = ctable(sc)
    assert ch["ch1"]["pkpk"]["value"] == pytest.approx(80 * 0.04, rel=0.1)


def test_math_differential_offset(spawn, tmp_path):
    """Two DC levels: M = CH1 - CH2 = 20 counts = 0.8 V (differential measurement), x = 30 x 10 / 128, / = 30 x 32 / 10."""
    c, d, sc = start(spawn, tmp_path, "dc:30", "dc:10")
    sc.math_set("sub")
    t = mtable(sc)
    assert t["mean"]["value"] == pytest.approx(0.8, abs=0.02) and t["mean"]["ok"]
    assert t["min"]["value"] == pytest.approx(0.8, abs=0.05) and t["max"]["value"] == pytest.approx(0.8, abs=0.05)
    sc.math_set("mul")
    t = mtable(sc, pred=lambda t: t["mean"]["value"] < 0.5)
    assert t["mean"]["value"] == pytest.approx(2 * 0.04, abs=0.02)              # (300 + 64) >> 7 = 2 counts
    sc.math_set("div")
    t = mtable(sc, pred=lambda t: t["mean"]["value"] > 2)
    assert t["mean"]["value"] == pytest.approx(96 * 0.04, abs=0.05)             # 30 x 32 / 10 = 96 counts
    sc.math_set("add", scale=-2)                                               # 40 counts / 4 = 10 counts
    t = mtable(sc, pred=lambda t: t["shift"] == -2 and t["mean"]["value"] < 1)
    assert t["mean"]["value"] == pytest.approx(10 * 0.04, abs=0.03) and t["shift"] == -2
    # the cards of the right column: the second column shows M; the label says M
    sc.math_set("sub", cards=True)
    c.ui_key(K["FN-MZERO"])
    import time
    time.sleep(1.2)
    assert sc.math_info()["cards_on_m"] is True
    fb = c.screenshot()
    assert count(fb, MAGENTA, slice(34 + 3 * 74, 34 + 6 * 74), (668, 800)) > 20, "no magenta card text in the second column"


def test_math_integral_of_a_square_wave(spawn, tmp_path):
    """2 kHz square wave +-60 at 4 us per sample: half period 62.5 samples, the integral (sum / 16) is a triangle of 60 x 62.5 / 16 = 234 counts peak to peak
    (the scale is chosen automatically and told: gain)."""
    c, d, sc = start(spawn, tmp_path, "square:2000:60", "dc:0")
    sc.math_set("int1")
    t = mtable(sc, pred=lambda t: t["pkpk"]["value"] > 1)
    gain = t["shift"] and 2.0 ** t["shift"] or 1.0
    assert t["pkpk"]["value"] / 0.04 / gain == pytest.approx(234, rel=0.15), (t["pkpk"], t["shift"])
    assert abs(t["mean"]["value"] / 0.04 / gain) < 40                          # centred (the mean of a triangle is its centre)
    assert t["freq"]["ok"] and t["freq"]["value"] == pytest.approx(2000, rel=0.03)
    mi = sc.math_info()
    assert mi["op"] == "int1" and mi["gain"] == gain
    sc.math_set("int2")                                                         # CH2 is flat: nothing to integrate, M is flat
    t = wait_for(lambda: (lambda x: x if x["pkpk"]["value"] < 0.2 else None)(mtable(sc)), timeout=20)
    assert t


def test_math_derivative_of_a_sine(spawn, tmp_path):
    """d/dt of 75 counts at 10 kHz and 4 us per sample: slope amplitude 18.85 counts per sample, M = 4 x slope = 75 counts amplitude."""
    c, d, sc = start(spawn, tmp_path, "sine:10000:75:0", "dc:0")
    sc.math_set("diff1")
    t = mtable(sc, pred=lambda t: t["pkpk"]["value"] > 1)
    gain = 2.0 ** t["shift"]
    assert t["pkpk"]["value"] / 0.04 / gain == pytest.approx(2 * 4 * 18.85, rel=0.1), (t["pkpk"], t["shift"])
    assert t["freq"]["value"] == pytest.approx(10000, rel=0.02)
    # manual scale: x2 saturates at +-127 (8 bits): the result is limited, not wrapped
    sc.math_set("diff1", scale=2)
    t = mtable(sc, pred=lambda t: t["shift"] == 2 and t["max"]["value"] > 3)
    assert t["max"]["value"] <= 127 * 0.04 + 0.01 and t["min"]["value"] >= -128 * 0.04 - 0.01
    assert t["max"]["value"] > 100 * 0.04 and t["shift"] == 2


def test_math_trace_and_no_flicker(spawn, tmp_path):
    """The magenta trace is drawn with M on and gone with M off; a stopped acquisition gives the same picture again and again."""
    c, d, sc = start(spawn, tmp_path, "sine:10000:60:0", "square:10000:40:0", tb=17)
    time_ok = wait_for(lambda: c.status()["frames"] > 3, timeout=20)
    assert time_ok
    fb = c.screenshot()
    grid = (slice(GY, GY + 400), (GX, GX + 640))
    assert count(fb, MAGENTA, *grid) < 30
    sc.math_set("add")
    assert wait_for(lambda: count(c.screenshot(), MAGENTA, *grid) > 400, timeout=15), "no magenta trace"
    fb_on = c.screenshot()
    save_png(fb_on, "math")
    # bottom strip: the M card is lit (magenta badge)
    assert count(fb_on, MAGENTA, slice(441, 478), (314, 350)) > 100
    assert count(fb, MAGENTA, slice(441, 478), (314, 350)) < 20
    # stop: the same picture twice (the sweep writes every pixel once, nothing flickers)
    assert c.config(mode=1) == 0
    import time
    time.sleep(0.8)
    a, b = c.screenshot(), c.screenshot()
    assert (a == b).all()
    sc.math_off()
    assert wait_for(lambda: count(c.screenshot(), MAGENTA, *grid) < 30, timeout=10), "the magenta trace stays after M off"


# the menu page and the keys

def test_math_menu_pages_and_keys(spawn, tmp_path):
    c, d, sc = start(spawn, tmp_path, "sine:10000:40:0", "sine:10000:30:0")
    pages = []
    for _ in range(5):
        assert c.ui_key(K["VT-MATH-MENU"]) == 0
        pages.append(c.status()["menu_page"])
    assert pages == [14, 15, 16, 17, -1]                               # Math, Filter, Spectrum, Trend, closed
    assert c.ui_key(K["VT-MATH-MENU"]) == 0 and c.status()["menu_page"] == 14
    assert sc.math_info()["on"] is False
    assert c.ui_key(K["FN-0"]) == 0 and sc.math_info()["on"] is True      # slot 1: MATH On
    for want in ("add", "mul", "div", "diff1", "diff2", "int1", "int2", "sub"):
        assert c.ui_key(K["FN-1"]) == 0
        assert sc.math_info()["op"] == want
    assert c.ui_key(K["FN-2"]) == 0 and sc.math_info()["scale"] == -4        # auto -> -4
    for _ in range(9):
        c.ui_key(K["FN-2"])
    assert sc.math_info()["scale"] == "auto"
    assert c.ui_key(K["FN-3"]) == 0 and sc.math_info()["cards_on_m"] is True
    c.ui_key(K["FN-4"])                                                  # M CARD 1: next measurement
    assert c.request(0x43, 0x71)[202:208] == bytes([0, 1, 2, 0, 1, 2])   # CH1 / CH2 cards untouched
    c.request(0x43, 0x77, bytes([3, 2, 1, 4]))                           # M card 2 = DUTY
    c.ui_key(K["FN-MZERO"])
    assert c.status()["menu_page"] == -1
    # the labels of the page are in the frame buffer: screenshot of the Math page
    c.ui_key(K["VT-MATH-MENU"])
    import time
    time.sleep(0.5)
    save_png(c.screenshot(), "math_menu")


def test_filter_menu_and_settings_persist(spawn, tmp_path):
    c, d, sc = start(spawn, tmp_path, "sine:10000:40:0", "sine:10000:30:0", env={"OTD_SETTINGS_MS": "50"})
    c.ui_key(K["VT-MATH-MENU"]); c.ui_key(K["VT-MATH-MENU"])
    assert c.status()["menu_page"] == 15
    c.ui_key(K["FN-0"])                                                  # CH1 FILTER: low-pass
    c.ui_key(K["FN-1"])                                                  # CH1 CUTOFF: 12
    c.ui_key(K["FN-2"]); c.ui_key(K["FN-2"])                             # CH2 FILTER: low-pass, high-pass
    fi = sc.filter_info()
    assert fi["ch1"]["type"] == "lowpass" and fi["ch1"]["n"] == 12
    assert fi["ch2"]["type"] == "highpass" and fi["ch2"]["n"] == 8
    assert fi["ch1"]["cutoff_hz"] == pytest.approx(1e9 / (2 * math.pi * 12 * 4000), rel=1e-3)
    c.ui_key(K["FN-4"])                                                  # DETECT ON M
    assert sc.math_info()["detect_on_m"] is True
    sc.math_set("int2", scale=3)
    import time
    time.sleep(0.6)
    txt = (d / "settings.cfg").read_text()
    for kv in ("pf1t=1", "pf1n=12", "pf2t=2", "pf2n=8", "pmop=7", "pmsc=8", "pmdt=1"):
        assert kv in txt.split(), (kv, txt)
    c.request(0x43, 0x7e)
    # restart: everything comes back
    c2, d2, sc2 = spawn(("-t", "17", "-1", "sine:10000:40:0", "-2", "sine:10000:30:0"), env={"OTD_SETTINGS_MS": "50"}, d=d)
    fi = sc2.filter_info()
    assert fi["ch1"]["type"] == "lowpass" and fi["ch1"]["n"] == 12 and fi["ch2"]["type"] == "highpass"
    mi = sc2.math_info()
    assert mi["op"] == "int2" and mi["scale"] == 3 and mi["detect_on_m"] is True


# recognition on M

def test_detect_on_m(spawn, tmp_path):
    """CH1 and CH2 carry the same sine: CH1 - CH2 is flat. DETECT on CH1 / CH2 finds the sine, DETECT on M finds nothing; with CH1 + CH2 it finds the sine again."""
    c, d, sc = start(spawn, tmp_path, "sine:5000:50:0", "sine:5000:50:0", tb=15)

    def run():
        assert c.detect(0)["result"] == 0
        r = wait_for(lambda: (lambda x: x if x["state"] in (2, 3, 4) else None)(c.detect(1)), timeout=90, step=0.5)
        assert r, "DETECT did not finish"
        return r
    r = run()
    assert r["state"] == 2 and "ine" in r["title"], r                         # the normal recognition: a sine
    sc.math_set("sub", detect=True)
    r = run()
    assert r["state"] == 3, r                                                  # nothing: M is flat
    sc.math_set("add", detect=True)
    r = run()
    assert r["state"] == 2 and "ine" in r["title"], r


# filters

def test_filter_median_removes_spikes(spawn, tmp_path):
    """The source 'spiky' has single-sample spikes of +40 counts: the maximum of the raw record reaches far above the 60 counts of the sine,
    the median of three removes them (the sine itself passes almost unchanged)."""
    c, d, sc = start(spawn, tmp_path, "spiky:10000:60:0", "dc:0")
    raw = ctable(sc)["ch1"]
    assert raw["max"]["value"] > 68 * 0.04, raw["max"]                         # the spikes show in the maximum
    sc.filter_set(1, "median")
    t = wait_for(lambda: (lambda x: x if x["ch1"]["max"]["n"] >= 8 and x["ch1"]["max"]["value"] < 63 * 0.04 else None)(sc.measurements()), timeout=30)
    assert t, "the median does not remove the spikes"
    f = t["ch1"]
    assert f["max"]["value"] > 56 * 0.04
    assert f["freq"]["value"] == pytest.approx(10000, rel=0.02)
    assert sc.filter_info()["ch1"]["type"] == "median"
    sc.filter_off(1)
    t = wait_for(lambda: (lambda x: x if x["ch1"]["max"]["n"] >= 8 and x["ch1"]["max"]["value"] > 68 * 0.04 else None)(sc.measurements()), timeout=30)
    assert t, "the spikes do not come back with the filter off"


def test_filter_lowpass_and_highpass(spawn, tmp_path):
    # low-pass on noise: the RMS falls (n = 16: the noise power falls by about 1/(2 n))
    c, d, sc = start(spawn, tmp_path, "noise:20:0", "sine:10000:50:30", tag="lp")
    raw = ctable(sc)["ch1"]["rms"]["value"]
    sc.filter_set(1, "lowpass", 16)
    f = wait_for(lambda: (lambda x: x if x["ch1"]["rms"]["n"] >= 8 and x["ch1"]["rms"]["value"] < raw * 0.6 else None)(sc.measurements()), timeout=30)
    assert f, ("the low-pass does not reduce the noise", raw)
    # high-pass on CH2 (sine with an offset of 30 counts): the offset is gone, the 10 kHz stay (cut-off about 1 / (2 pi 64 x 4 us) = 620 Hz)
    assert ctable(sc, "ch2")["ch2"]["mean"]["value"] == pytest.approx(30 * 0.04, rel=0.1)
    sc.filter_set(2, "highpass", 64)
    t = wait_for(lambda: (lambda x: x if x["ch2"]["mean"]["n"] >= 8 and abs(x["ch2"]["mean"]["value"]) < 0.12 else None)(sc.measurements()), timeout=30)
    assert t, "the high-pass keeps the offset"
    assert t["ch2"]["pkpk"]["value"] == pytest.approx(100 * 0.04, rel=0.12)
    assert t["ch2"]["freq"]["value"] == pytest.approx(10000, rel=0.02)
    # a low-pass with a cut-off far below the signal: the amplitude falls (n = 128: 1 / (2 pi 128 x 4 us) = 310 Hz against 10 kHz -> about 1/32)
    sc.filter_set(2, "lowpass", 128)
    t = wait_for(lambda: (lambda x: x if x["ch2"]["pkpk"]["n"] >= 8 and x["ch2"]["pkpk"]["value"] < 100 * 0.04 * 0.2 else None)(sc.measurements()), timeout=30)
    assert t


def test_filters_leave_the_raw_data_alone(spawn, tmp_path):
    """The record of ACQUIRE (0x62), the history and the references hold the raw samples whatever the filters do; the display / measurement use the filtered view."""
    c, d, sc = start(spawn, tmp_path, "spiky:10000:60:0", "sine:10000:30:0")
    sc.filter_set("both", "lowpass", 64)
    sc.math_set("sub")
    info, c1, c2 = c.acquire()
    assert info["ok"]
    assert int(c1.max()) - int(c1.min()) > 100                              # raw: the sine of 120 counts peak to peak (a 64-sample low-pass would leave a few counts)
    assert int(c2.max()) - int(c2.min()) > 55
    # history: store a record, change the filters, the stored record comes back unchanged
    assert wait_for(lambda: sc.history_info()["count"] >= 2, timeout=20), "the run mode stores no records"
    first = sc.history_get(1)
    sc.filter_off("both")
    again = sc.history_get(1)
    assert np.array_equal(first.ch1, again.ch1) and np.array_equal(first.ch2, again.ch2)
    assert int(first.ch1.max()) - int(first.ch1.min()) > 100


def test_filter_and_math_robustness(spawn, tmp_path):
    c, d, sc = start(spawn, tmp_path, "sine:10000:40:0", "sine:10000:30:0")
    base = c.request(0x43, 0x71)
    keep19 = struct.pack("<BBhHBBIBBBI", 0xFF, 0xFF, 0x7FFF, 0xFFFF, 0xFF, 0xFF, 0xFFFFFFFF, 0xFF, 0xFF, 0xFF, 0xFFFFFFFF)
    names = ("on", "op", "scale", "cards", "detect", "t1", "n1", "t2", "n2", "window", "source", "peaks", "tpop", "tchan", "tmeas", "pop")

    def tail(**kw):
        d = {k: 0xFF for k in names}
        d["n1"] = d["n2"] = 0xFFFF
        d.update(kw)
        return struct.pack("<BBBBBBHBHBBBBBBB", *(d[k] for k in names))
    for bad in (dict(on=2), dict(op=8), dict(scale=10), dict(cards=2), dict(detect=2), dict(t1=4), dict(n1=1), dict(n1=257), dict(t2=4), dict(n2=1), dict(n2=300),
                dict(window=2), dict(source=3), dict(peaks=2), dict(tpop=2), dict(tchan=3), dict(tmeas=14), dict(pop=2), dict(on=1, op=9)):
        assert c.request(0x43, 0x70, keep19 + tail(**bad)) == b"\x01", bad
    assert c.request(0x43, 0x71)[231:] == base[231:]                           # nothing changed by the refused ones
    # a short tail and a tail of all "keep" values are fine
    assert c.request(0x43, 0x70, keep19 + b"\xff" * 18) == b"\x00"
    assert c.request(0x43, 0x70, keep19 + b"\x01") == b"\x00" and sc.math_info()["on"]
    # M without the second channel: a flat line, no crash
    for op in Scope.MATH_OPS:
        for sc_ in ("auto", -4, 0, 4):
            sc.math_set(op, scale=sc_)
    # math table of the link: bad payloads
    assert c.request(0x43, 0x77, bytes([4]))[0] == 0
    assert c.request(0x43, 0x77, bytes([9]))[0] == 3
    assert c.request(0x43, 0x77, bytes([3, 3, 0, 0]))[0] == 1                  # channel 3 does not exist
    info, _, _ = c.acquire()
    assert info["ok"]


def test_scope_python_api_on_the_simulator_says_not_supported():
    sc = Scope(SimTransport("sine"))
    for fn in (sc.math_info, sc.filter_info, sc.math_measurements, sc.spectrum_peaks, sc.trend_info, sc.trend_read):
        with pytest.raises(TransportError):
            fn()
    with pytest.raises(TransportError):
        sc.math_set("sub")
    with pytest.raises(TransportError):
        sc.filter_set(1, "median")
