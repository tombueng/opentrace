"""otd cursors, more measurements, measurement log and the settings write limit (target/otd/measure.c, stat.c, menu.c; host simulation,
the same C code as on the device): the values of the cursors for the sources sine / square, the measurements (period, duty, pulse width, rise
time with its resolution limit, overshoot, mean, RMS, min, max) against the analytic signals, the log file (rows, flush interval, rotation,
read through 0x76, Scope.log_*), settings.cfg written at most every 5 s."""
import math
import struct
import subprocess
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from opentrace import Scope
from opentrace.transport import Transport, TransportError
from test_otd_host import ASSETS, Client, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_ui import AMBER, card_rows, count, save_png, wait_for

BLUE = (0x60 >> 3) << 11 | (0xA5 >> 2) << 5 | (0xFA >> 3)      # COL_INFO: the time cursors
GX, GY = 14, 36


class SocketTransport(Transport):
    name = "socket"

    def __init__(self, cli):
        self.cli = cli

    def write_regs(self, items):
        raise TransportError("not needed")

    def read_regs(self, first, count):
        raise TransportError("not needed")

    def acquire(self, delay_us=0, timeout_ms=3000):
        raise TransportError("not needed")

    def shell(self, command):
        raise TransportError("not needed")

    def device_request(self, cmd, payload):
        return self.cli.request(0x43, cmd, bytes(payload))


@pytest.fixture
def spawn(binary, tmp_path):
    """spawn(args, env) -> (Client, dir, Scope): a fresh otd_host in its own directory (the log and settings.cfg land there)"""
    procs = []

    def _spawn(args=("-t", "14"), env=None, d=None):
        d = d or tmp_path / f"m{len(procs)}"
        d.mkdir(exist_ok=True)
        e = {"PATH": "/usr/bin:/bin", "OTD_TMP": str(d), "OTD_AUTH_DISABLE": "1"}      # host hook: quit, shell and files without a pairing token
        e.update(env or {})
        p = subprocess.Popen([str(binary), "-a", str(ASSETS), "-l", "otd.sock", *args], cwd=d, env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        c = Client(d / "otd.sock")
        procs.append((p, c))
        return c, d, Scope(SocketTransport(c))

    yield _spawn
    for p, c in procs:
        try:
            c.request(0x43, 0x7e)
        except Exception:
            pass
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
        c.close()


def ext(c):
    """the appended STATUS fields (docs/otd.md): settings writes, cursors, card measurements, log"""
    p = c.request(0x43, 0x71)
    assert len(p) == 318
    d = {"writes": struct.unpack_from("<I", p, 188)[0]}
    d["cur_on"], d["cur_sel"] = p[192], p[193]
    d["t"] = struct.unpack_from("<hh", p, 194)
    d["v"] = struct.unpack_from("<hh", p, 198)
    d["sel"] = list(p[202:208])
    d["log_on"] = p[208]
    d["log_rows"], d["log_size"] = struct.unpack_from("<II", p, 209)
    return d


def table(sc, n=10, timeout=10):
    """measurements() once the window of every value holds n values"""
    def ok():
        t = sc.measurements()
        return t if t["ch1"]["period"]["n"] >= n and t["ch1"]["mean"]["n"] >= n else None
    return wait_for(ok, timeout=timeout)


# cursors

def test_cursor_values_sine(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "sine:10000:75"))                     # 400 ns per sample
    cur = sc.cursor_get()
    assert cur["on"] is False and cur["sample_period_ns"] == 400
    r = sc.cursor_set(on=True, t1=-125, t2=125, v1=25, v2=-50)               # exactly one period of 10 kHz = 250 samples
    assert r["on"] and r["dt_ns"] == 250 * 400
    assert r["freq_hz"] == pytest.approx(10_000.0, rel=1e-9)
    assert r["dv_v"] == pytest.approx(3.0) and r["v1_v"] == pytest.approx(1.0) and r["v2_v"] == pytest.approx(-2.0)
    assert (r["t1_ns"], r["t2_ns"]) == (-50_000, 50_000)
    e = ext(c)
    assert (e["cur_on"], e["t"], e["v"]) == (1, (-125, 125), (25, -50))
    # a measurement with the cursors: the peak-to-peak value of the signal (150 counts) between the cursors on the extremes
    sc.cursor_set(v1=75, v2=-75)
    assert sc.cursor_get()["dv_v"] == pytest.approx(6.0)
    # out of range: nothing changes
    for kw in ({"t1": -1601}, {"t2": 1600}, {"v1": 100}, {"v2": -100}, {"t1": 5, "v2": 500}):
        with pytest.raises(IOError):
            sc.cursor_set(**kw)
    assert sc.cursor_get()["t1"] == -125 and sc.cursor_get()["v2"] == -75
    # the time cursors on the zero crossings of the real record: the record the display shows is the same signal
    info, c1, _ = c.acquire()
    x = c1.astype(int)
    up = [i for i in range(1, len(x)) if x[i - 1] < 0 <= x[i]]
    i0 = next(i for i in up if i > 1000)
    i1 = next(i for i in up if i > i0 + 100)
    r = sc.cursor_set(t1=i0 - 2022, t2=i1 - 2022)
    assert r["freq_hz"] == pytest.approx(10_000, rel=0.01), r
    # the cursor pixels: dotted blue columns and amber rows in the grid
    sc.cursor_set(on=True, t1=-125, t2=125, v1=25, v2=-50)
    time.sleep(0.5)
    fb = c.screenshot()
    for t in (-125, 125):
        x0 = GX + (t + 1600) // 5
        assert count(fb, BLUE, slice(GY, GY + 400), (x0, x0 + 1)) > 60, t
    for v in (25, -50):
        y0 = GY + 200 - v * 2
        assert count(fb, AMBER, slice(y0, y0 + 1), (GX, GX + 640)) > 150, v
    save_png(fb, "cursor")


def test_cursor_values_square_and_keys(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "square:1000:60"))                      # 1 ms period = 2500 samples
    assert c.ui_key(K["MENU-CURSOR"]) == 0 and c.status()["menu_page"] == 9      # Cursor page
    assert ext(c)["cur_on"] == 0
    assert c.ui_key(K["FN-0"]) == 0 and ext(c)["cur_on"] == 1
    assert (ext(c)["t"], ext(c)["v"]) == ((-800, 800), (25, -25))                # defaults
    for _ in range(3):                                                           # T1 -> -800 + ... : SELECT T1 (already), MOVE - x3 = 5 samples each
        assert c.ui_key(K["FN-2"]) == 0
    assert ext(c)["t"] == (-815, 800)
    assert c.ui_key(K["FN-1"]) == 0 and ext(c)["cur_sel"] == 1                   # T2
    assert c.ui_key(K["FN-4"]) == 0                                              # coarse: 40 samples
    assert c.ui_key(K["FN-3"]) == 0 and ext(c)["t"] == (-815, 840)
    assert c.ui_key(K["HZ-PADD"]) == 0 and ext(c)["t"] == (-815, 880)            # the browse keys move the cursor on this page
    assert c.ui_key(K["FN-4"]) == 0                                              # coarse -> fine (1 sample)
    assert c.ui_key(K["HZ-PSUB"]) == 0 and ext(c)["t"] == (-815, 879)
    assert c.ui_key(K["FN-1"]) == 0 and c.ui_key(K["FN-1"]) == 0 and ext(c)["cur_sel"] == 3     # V2
    for _ in range(40):
        c.ui_key(K["FN-2"])                                                      # fine: 1 count each, stops at -99
    assert ext(c)["v"] == (25, -65)
    for _ in range(60):
        c.ui_key(K["FN-2"])
    assert ext(c)["v"] == (25, -99)
    # the square wave: levels +-60 counts: cursors on them
    r = sc.cursor_set(t1=-1250, t2=1250, v1=60, v2=-60)
    assert r["dt_ns"] == 2500 * 400 and r["freq_hz"] == pytest.approx(1000.0)
    assert r["dv_v"] == pytest.approx(4.8) and r["v1_v"] == pytest.approx(2.4)
    time.sleep(0.5)
    save_png(c.screenshot(), "cursor")
    assert c.ui_key(K["MENU-CURSOR"]) == 0 and c.status()["menu_page"] == 6     # next page of the cycle: History


def test_cursor_card_and_traces_do_not_flicker(spawn):
    """the sweep draws the cursors with the traces: the traces stay the same with and without cursors, outside the cursor lines"""
    c, d, sc = spawn(("-t", "14", "-1", "sine:10000:75"))
    c.config(mode=1)                                                             # stopped: a still picture
    time.sleep(0.5)
    sc.cursor_set(on=False)
    time.sleep(0.4)
    off = c.screenshot()
    sc.cursor_set(on=True, t1=-400, t2=400, v1=40, v2=-40)
    time.sleep(0.5)
    on = c.screenshot()
    diff = (off != on)
    assert diff[GY:GY + 400, GX:GX + 640].sum() > 0
    # only the cursor lines (and the value card) differ: columns / rows that are not a cursor line are the same
    cols = [GX + (t + 1600) // 5 for t in (-400, 400)]
    rows = [GY + 200 - v * 2 for v in (40, -40)]
    mask = np.ones((480, 800), bool)
    for x in cols:
        mask[:, x] = False
    for y in rows:
        mask[y, :] = False
    mask[GY + 400 - 128:GY + 400 - 64, GX + 8:GX + 8 + 214] = False             # the value card
    mask[GY + 8:GY + 8 + 8 + 14 * 4, GX + 8:GX + 8 + 210] = False               # the command ticker ("CURSOR set") of the remote overlay
    assert diff[GY:GY + 400, GX:GX + 640][mask[GY:GY + 400, GX:GX + 640]].sum() == 0
    sc.cursor_set(on=False)
    time.sleep(0.5)
    gone = c.screenshot()[GY:GY + 400, GX:GX + 640] == off[GY:GY + 400, GX:GX + 640]
    gone[8:8 + 8 + 14 * 4, 8:8 + 210] = True                                                    # (the ticker ages)
    assert gone.all()                                                                           # cursors off: the picture is the old one


# measurements

def test_measurements_sine(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "sine:10000:75", "-2", "square:1000:60"))
    t = table(sc)
    assert t, "window did not fill"
    m = t["ch1"]
    assert m["period"]["value"] == pytest.approx(100e-6, rel=0.003) and m["period"]["ok"]
    assert m["freq"]["value"] == pytest.approx(10_000, rel=0.003)
    assert m["duty"]["value"] == pytest.approx(50.0, abs=1.5)
    assert m["pulse_pos"]["value"] == pytest.approx(50e-6, rel=0.02) and m["pulse_neg"]["value"] == pytest.approx(50e-6, rel=0.02)
    assert m["rms"]["value"] == pytest.approx(75 / math.sqrt(2) * 0.04, rel=0.02)              # AC + DC, 53 counts x 40 mV
    assert abs(m["mean"]["value"]) < 0.05
    assert m["min"]["value"] == pytest.approx(-3.0, abs=0.08) and m["max"]["value"] == pytest.approx(3.0, abs=0.08)
    # 10 % .. 90 % of a sine: sin(phi) from -0.8 to +0.8 = 0.2952 periods
    assert m["rise"]["value"] == pytest.approx(0.2952 * 100e-6, rel=0.06) and not m["rise"]["unresolved"]
    assert m["fall"]["value"] == pytest.approx(0.2952 * 100e-6, rel=0.06)
    assert m["overshoot"]["value"] < 8
    assert m["pkpk"]["value"] == pytest.approx(6.0, abs=0.1) and m["shape"]["value"] == 1
    assert [t["cards"][i] for i in range(6)] == ["freq", "pkpk", "shape"] * 2                # default cards
    assert m["freq"]["shown"] and m["pkpk"]["shown"] and m["shape"]["shown"] and not m["period"]["shown"]


def test_measurements_pwm_and_square(spawn):
    c, d, sc = spawn(("-t", "13", "-1", "pwm:5000:60", "-2", "square:1000:60"))                 # CH1 25 % duty, 200 us period
    t = table(sc)
    assert t
    m = t["ch1"]
    assert m["period"]["value"] == pytest.approx(200e-6, rel=0.003)
    assert m["duty"]["value"] == pytest.approx(25.0, abs=1.0)
    assert m["pulse_pos"]["value"] == pytest.approx(50e-6, rel=0.02)
    assert m["pulse_neg"]["value"] == pytest.approx(150e-6, rel=0.01)
    assert m["mean"]["value"] == pytest.approx(0.04 * 60 * (0.25 - 0.75), abs=0.06)           # -0.5 x 2.4 V = -1.2 V
    assert m["rms"]["value"] == pytest.approx(2.4, rel=0.02)                                  # a square wave: rms = amplitude
    assert m["max"]["value"] == pytest.approx(2.4, abs=0.05) and m["min"]["value"] == pytest.approx(-2.4, abs=0.05)
    # the edges of the simulated square wave are ideal: faster than 3 samples (200 ns each) -> 'unresolved', never a number
    assert m["rise"]["unresolved"] and m["fall"]["unresolved"]
    assert m["rise"]["value"] < 3 * 200e-9
    assert m["overshoot"]["value"] < 6


def test_rise_time_of_ringing_edge(spawn):
    """source 'ringing': step = 1 - exp(-t/20 us) cos(2 pi 200 kHz t), amplitude 50 (levels +-25): the rise time between 10 % and 90 % is known"""
    c, d, sc = spawn(("-t", "12", "-1", "ringing:2000:50"))                                    # 100 ns per sample, record 406 us
    # level 20 lies above the ring swing after the falling edge (+14 counts): only the rising edge triggers
    assert c.config(level=20) == 0
    tt = np.arange(0, 5e-6, 1e-9)
    step = 1 - np.exp(-tt / 20e-6) * np.cos(2 * np.pi * 200e3 * tt)
    t10, t90 = tt[np.argmax(step >= 0.1)], tt[np.argmax(step >= 0.9)]
    want = t90 - t10                                                                           # about 0.8 us = 8 samples
    over = (step.max() - 1.0) * 100                                                            # overshoot in % of the amplitude
    assert 0.6e-6 < want < 1.0e-6 and over > 60
    t = wait_for(lambda: (x := sc.measurements())["ch1"]["rise"]["n"] >= 10 and x, timeout=10)
    assert t
    m = t["ch1"]
    assert m["rise"]["ok"] and not m["rise"]["unresolved"]
    assert m["rise"]["value"] == pytest.approx(want, rel=0.12), (m["rise"], want)
    assert m["overshoot"]["value"] == pytest.approx(over, abs=6), (m["overshoot"], over)


def test_unresolved_edge_gets_no_number_on_the_card(spawn):
    """a rise time below 3 sample periods is shown as '<' the resolution with 'unresolved', not as a measured value"""
    c, d, sc = spawn(("-t", "13", "-1", "square:5000:50"))                                     # 200 ns per sample: an ideal edge is less than one sample
    sc.measurement_card(1, 1, "rise")
    t = wait_for(lambda: (x := sc.measurements())["ch1"]["rise"]["n"] >= 10 and x, timeout=10)
    assert t and t["ch1"]["rise"]["unresolved"] and t["ch1"]["rise"]["shown"]
    # the card shows a value only after the calm display accepted it (3 s of a stable signal, docs/ui/stable_display.md)
    assert wait_for(lambda: count(c.screenshot(), AMBER, card_rows(0), (668, 800)) > 10, timeout=10)      # the amber 'unresolved' line
    fb = c.screenshot()
    save_png(fb, "measure_unresolved")


def test_measure_page_selects_the_cards(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "sine:10000:75", "-2", "square:1000:60"))
    time.sleep(0.6)
    default = c.screenshot()
    assert ext(c)["sel"] == [0, 1, 2, 0, 1, 2]
    assert c.ui_key(K["MENU-MEASURE"]) == 0 and c.status()["menu_page"] == 10
    for _ in range(3):
        assert c.ui_key(K["FN-0"]) == 0                                                        # CH1 card 1: FREQ -> PK-PK -> SHAPE -> PERIOD
    assert ext(c)["sel"] == [5, 1, 2, 0, 1, 2]   # skips the measurements already shown (PK-PK, SHAPE)
    for _ in range(10):
        c.ui_key(K["FN-5"])                                                                    # CH2 card 3: SHAPE (2) + 10 = MIN (12)
    assert ext(c)["sel"][5] == 12
    for _ in range(6):
        c.ui_key(K["FN-1"])                                                                    # CH1 card 2: PK-PK (1) + 6 = RISE (7)
    assert ext(c)["sel"][1] == 9   # RISE (7) is not special: already-shown cards are skipped
    for _ in range(7):
        c.ui_key(K["FN-1"])                                                                    # + 7 = 14: round the 14 measurements back to FREQ
    assert ext(c)["sel"][1] == 3   # wrapped round the 14 measurements, skipping the shown ones
    assert sc.measurement_card(1, 3, "duty") is None and ext(c)["sel"][2] == 4 and ext(c)["sel"][1] == 3
    sc.measurement_card(1, 2, "period")
    with pytest.raises(IOError):
        sc.measurement_card(4, 1, "duty")
    t = table(sc)
    assert t["ch1"]["period"]["shown"] and t["ch1"]["duty"]["shown"] and not t["ch1"]["shape"]["shown"] and not t["ch1"]["pkpk"]["shown"]
    c.ui_key(K["FN-6"])                                                                        # DEFAULT
    assert ext(c)["sel"] == [0, 1, 2, 0, 1, 2]
    sc.measurement_card(1, 2, "period"); sc.measurement_card(1, 3, "duty"); sc.measurement_card(2, 2, "rms")
    c.ui_key(K["MENU-MEASURE"])                                                                # next page: Log
    assert c.status()["menu_page"] == 11
    c.ui_key(K["MENU-MEASURE"])                                                                # MENU-MEASURE pages Measure, Log, Integrity (signal integrity page, 24) and only then closes
    assert c.status()["menu_page"] == 24
    c.ui_key(K["MENU-MEASURE"])
    assert c.status()["menu_page"] == -1
    time.sleep(0.5)
    cards = c.screenshot()
    assert (cards[34:478, 668:800] != default[34:478, 668:800]).mean() > 0.01                  # other labels and values
    save_png(cards, "measure_cards")


# log

LOG_ENV = {"OTD_LOG_INTERVAL_MS": "100", "OTD_LOG_FLUSH_MS": "1000", "OTD_LOG_MAX": "3000"}


def test_log_rows_flush_and_read(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "sine:10000:75", "-2", "square:1000:60"), env=dict(LOG_ENV, OTD_LOG_MAX="1000000"))
    i = sc.log_info()
    assert not i["running"] and i["interval_ms"] == 100 and i["flush_ms"] == 1000 and i["rows"] == 0
    assert not (d / "measure.csv").exists()
    time.sleep(1.2)                                                                            # let the window fill
    i = sc.log_start()
    assert i["running"] and ext(c)["log_on"] == 1
    assert wait_for(lambda: sc.log_info()["rows"] >= 12, timeout=10)
    mid = sc.log_info()
    assert mid["pending"] > 0 or mid["writes"] >= 1
    raw = sc.log_read()                                                                        # rows that are not on the flash yet are part of the read
    assert raw.startswith(b"t_ms,f1_mhz,pp1_mv,rms1_mv,mean1_mv,f2_mhz,pp2_mv,rms2_mv,mean2_mv\n") and len(raw) >= mid["size"]
    assert wait_for(lambda: sc.log_info()["writes"] >= 2, timeout=10)
    i = sc.log_stop()
    assert not i["running"] and i["pending"] == 0 and ext(c)["log_on"] == 0                    # stop writes what is pending
    assert i["writes"] <= 4 and i["rows"] >= 12, i                                             # many rows, few file writes (flash)
    data = (d / "measure.csv").read_bytes()
    assert sc.log_read() == data and i["size"] == len(data)
    rows = sc.log_rows()
    assert len(rows) == i["rows"]
    t = [r["t_ms"] for r in rows]
    assert all(b - a >= 90 for a, b in zip(t, t[1:])) and t == sorted(t)
    last = rows[-1]
    assert last["f1_mhz"] == pytest.approx(10_000_000, rel=0.003) and last["pp1_mv"] == pytest.approx(6000, abs=100)
    assert last["rms1_mv"] == pytest.approx(75 / math.sqrt(2) * 40, rel=0.02) and abs(last["mean1_mv"]) < 50
    assert last["f2_mhz"] == 0 and last["pp2_mv"] == pytest.approx(4800, abs=100)                # 1 ms period: only 1.6 periods in the 1.6 ms record, no frequency
    assert last["rms2_mv"] == pytest.approx(2400, rel=0.02)
    # chunked read with an offset, reads past the end
    r = c.request(0x43, 0x76, struct.pack("<BBIH", 4, 0, 10, 20))
    assert r[0] == 0 and struct.unpack_from("<II", r, 1) == (len(data), 10) and r[9:] == data[10:30]
    r = c.request(0x43, 0x76, struct.pack("<BBIH", 4, 0, len(data), 20))
    assert r[0] == 0 and len(r) == 9
    assert c.request(0x43, 0x76, struct.pack("<BBIH", 4, 2, 0, 20)) == b"\x01"                 # bad file
    assert c.request(0x43, 0x76, struct.pack("<BBIH", 4, 0, 0, 2001)) == b"\x01"               # chunk too large
    assert c.request(0x43, 0x76, b"\x04") == b"\x01" and c.request(0x43, 0x76, b"\x09") == b"\x03"
    # clear removes the files and the rows
    i = sc.log_clear()
    assert i["rows"] == 0 and i["size"] == 0 and not (d / "measure.csv").exists()
    assert sc.log_read() == b"" and sc.log_rows() == []


def test_log_rotates_at_the_size_limit(spawn):
    c, d, sc = spawn(("-t", "14", "-1", "sine:10000:75"), env=LOG_ENV)                          # limit 3000 bytes, a row has about 60
    sc.log_start()
    assert wait_for(lambda: sc.log_info()["rotations"] >= 2, timeout=30)
    i = sc.log_stop()
    cur, old = d / "measure.csv", d / "measure.1.csv"
    assert cur.exists() and old.exists()
    assert i["rotations"] >= 2 and i["size"] == cur.stat().st_size and i["old_size"] == old.stat().st_size
    assert cur.stat().st_size <= 3000 and old.stat().st_size <= 3000 and old.stat().st_size > 2000
    hdr = b"t_ms,f1_mhz,pp1_mv,rms1_mv,mean1_mv,f2_mhz,pp2_mv,rms2_mv,mean2_mv\n"
    assert cur.read_bytes().startswith(hdr) and old.read_bytes().startswith(hdr)                # every file has its header
    assert sc.log_read("old") == old.read_bytes()
    rows_old, rows_cur = sc.log_rows("old"), sc.log_rows("current")
    assert rows_old and rows_cur and rows_old[-1]["t_ms"] < rows_cur[0]["t_ms"]                 # the rotated file holds the older rows


def test_log_menu_page_and_resume_after_restart(spawn, tmp_path):
    c, d, sc = spawn(("-t", "14", "-1", "sine:10000:75"), env=dict(LOG_ENV, OTD_LOG_MAX="1000000", OTD_SETTINGS_MS="100"))
    assert c.ui_key(K["MENU-MEASURE"]) == 0 and c.ui_key(K["MENU-MEASURE"]) == 0 and c.status()["menu_page"] == 11     # Log page
    assert c.ui_key(K["FN-0"]) == 0                                                             # START
    assert wait_for(lambda: sc.log_info()["running"] and sc.log_info()["rows"] >= 5, timeout=10)
    time.sleep(0.4)
    save_png(c.screenshot(), "log")
    assert c.ui_key(K["FN-0"]) == 0 and not sc.log_info()["running"]                           # STOP
    assert (d / "measure.csv").stat().st_size > 100
    assert c.ui_key(K["FN-1"]) == 0 and not (d / "measure.csv").exists()                       # CLEAR
    assert c.ui_key(K["FN-0"]) == 0                                                             # START again and leave it running
    assert wait_for(lambda: (d / "settings.cfg").exists() and "log=1" in (d / "settings.cfg").read_text().split(), timeout=5)
    c.request(0x43, 0x7e)
    time.sleep(0.6)
    assert (d / "measure.csv").exists()                                                         # quit wrote the pending rows
    size = (d / "measure.csv").stat().st_size
    c2, _, sc2 = spawn(("-t", "14", "-1", "sine:10000:75"), env=dict(LOG_ENV, OTD_LOG_MAX="1000000"), d=d)         # same directory: the saved flag starts the log again
    assert sc2.log_info()["running"] and sc2.log_info()["size"] == size
    assert wait_for(lambda: sc2.log_info()["rows"] >= 3, timeout=5)
    sc2.log_stop()
    data = (d / "measure.csv").read_bytes()
    assert len(data) > size and data.count(b"t_ms") == 1                                         # appended, one header


# settings write limit

def test_settings_are_written_at_most_every_5_seconds(spawn):
    c, d, sc = spawn()
    assert ext(c)["writes"] == 0 and not (d / "settings.cfg").exists()
    time.sleep(1.0)
    assert ext(c)["writes"] == 0                                                                # nothing changed: nothing written
    c.ui_key(K["MENU-DISPLAY"])
    for _ in range(5):
        c.ui_key(K["FN-4"])                                                                     # brightness + (five keys within a moment)
    assert wait_for(lambda: ext(c)["writes"] == 1, timeout=2)                                   # the first change is written at once
    t_first = time.time()
    first = [x for x in (d / "settings.cfg").read_text().split() if x.startswith("brightness=")][0]
    c.ui_key(K["FN-3"]); c.ui_key(K["FN-3"])                                                    # two more changes: 106 -> 86
    time.sleep(1.5)
    assert c.status()["bkl"] == 86 and ext(c)["writes"] == 1, "no second write inside the 5 s"
    assert first in (d / "settings.cfg").read_text().split() and first != "brightness=86"      # the file still has the old value
    assert wait_for(lambda: ext(c)["writes"] == 2, timeout=7)
    assert 3.5 < time.time() - t_first < 6.5                                                    # five seconds after the first write
    assert "brightness=86" in (d / "settings.cfg").read_text().split()
    time.sleep(5.6)
    assert ext(c)["writes"] == 2, "unchanged settings are not written again"
    # a change shortly before the end is not lost: the quit writes it
    c.ui_key(K["MENU-DISPLAY"]) if c.status()["menu_page"] != 3 else None                       # (the menu closed itself after 10 s)
    c.ui_key(K["FN-3"])
    assert c.status()["bkl"] == 76 and ext(c)["writes"] == 2
    c.request(0x43, 0x7e)
    assert wait_for(lambda: "brightness=76" in (d / "settings.cfg").read_text().split(), timeout=3)


def test_card_selection_survives_a_restart(spawn):
    c, d, sc = spawn(env={"OTD_SETTINGS_MS": "100"})
    sc.measurement_card(1, 2, "period"); sc.measurement_card(2, 3, "rms")
    assert wait_for(lambda: (d / "settings.cfg").exists() and "m11=3" in (d / "settings.cfg").read_text().split(), timeout=3)
    c.request(0x43, 0x7e)
    time.sleep(0.6)
    c2, _, _ = spawn(d=d)
    assert ext(c2)["sel"] == [0, 3, 2, 0, 1, 11]
