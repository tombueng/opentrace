"""otd vertical operation (target/otd/vert.c, analog.c): range, coupling, bandwidth limit, position, probe, invert, channel on / off,
the voltage scale in microvolts, the knobs (codes injected through 0x67), the gate rules of the analog writer (only -K mode opens it), the relay
rate limit and the robustness of the link. Host simulation: hw_sim.c scales the samples with the VGA code over the divider, so a source of fixed
amplitude gives the amplitude that belongs to the range (the source is defined as the signal at the default range 5 = 100 mV/div, probe 10x)."""
import os
import random
import struct
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from test_otd_host import Client, binary, pytestmark, start  # noqa: F401  (fixtures)
from test_otd_ui import _afe_spawn, _op, _shadow, count, save_png, spawn, wait_for  # noqa: F401  (fixtures)

VDIV_UV = [2000, 5000, 10000, 20000, 50000, 100000, 200000, 500000, 1000000, 2000000, 5000000]
VB_GAIN = [50, 20, 10, 5, 2, 1, 0.5, 0.2, 0.1, 0.05, 0.02]          # nominal counts per count of range 5
VMOVE_K = [1, 2, 4, 8, 20, 40, 80, 8, 16, 32, 80]
COL_CH1 = (0xFF >> 3) << 11 | (0xD4 >> 2) << 5 | (0x3B >> 3)
COL_CH2 = (0x22 >> 3) << 11 | (0xD3 >> 2) << 5 | (0xEE >> 3)
RIGHT = {"VT-CH1-VBADD": [92, 89, 93, 88], "VT-CH2-VBADD": [12, 9, 13, 8], "VT-CH1-PADD": [41, 45, 40, 44], "VT-CH2-PADD": [120, 124, 121, 125]}


def cal_file(zero=29300, fact=1.0, zoom=None):
    """calibration file with the same zero and factor everywhere (hw_sim.c reads the same file for the position DAC); zoom: zoomFactorM1k of every channel and range"""
    buf = bytearray(0x8A20)
    if zoom is not None:
        for i in range(22):
            struct.pack_into("<i", buf, 0x899C + 4 * i, zoom)
    for ch in range(2):
        for vb in range(11):
            struct.pack_into("<if", buf, 0x8894 + (ch * 11 + vb) * 8, zero, fact)
    return bytes(buf)


def vstat(c):
    """the vertical block of STATUS (offset 272) and the front end block (296)"""
    p = c.request(0x43, 0x71)
    assert len(p) == 318
    ch = []
    for i in range(2):
        b = p[272 + 12 * i:284 + 12 * i]
        ch.append({"vb": b[0], "couple": b[1], "bw": b[2], "probe": b[3], "inv": b[4], "on": b[5],
                   "pos": struct.unpack("<h", b[6:8])[0], "uv": struct.unpack("<I", b[8:12])[0]})
    fe = {"live": p[296], "armed": p[297], "relay": p[298], "wait": struct.unpack("<H", p[299:301])[0]}
    return ch, fe


def table(c):
    """0x77 op 2: for CH1, CH2: {measurement index: (flags, n, value, spread)} plus the appended exact microvolts"""
    r = c.request(0x43, 0x77, bytes([2]))
    assert r[0] == 0 and len(r) == 491
    out = []
    for ch in range(2):
        d = {}
        for m in range(14):
            b = 11 + 196 * ch + 14 * m
            d[m] = (r[b], r[b + 1], struct.unpack("<q", r[b + 2:b + 10])[0], struct.unpack("<I", r[b + 10:b + 14])[0])
        out.append(d)
    uvc = struct.unpack("<II", r[403:411])
    uv = [list(struct.unpack("<5q", r[411 + 40 * ch:451 + 40 * ch])) for ch in range(2)]     # PK-PK, MEAN, RMS, MIN, MAX
    return out, uvc, uv


M_PKPK, M_MEAN, M_RMS, M_MIN, M_MAX = 1, 10, 11, 12, 13


def codes(c, name, n, sleep=0.012):
    """n codes of a turn to the right (negative n: to the left) of a knob; the rest position of the quadrature is kept between calls"""
    seq = RIGHT[name]
    kp = c.__dict__.setdefault("_knob_pos", {})
    for _ in range(abs(n)):
        pos = (kp.get(name, -1 if n > 0 else 4) + (1 if n > 0 else -1)) % 4
        kp[name] = pos
        c.request(0x43, 0x67, seq[pos].to_bytes(2, "little"))
        time.sleep(sleep)


def key(c, name):
    assert c.ui_key(K[name]) == 0


def kspawn(spawn, extra=(), cal=True, src=("sine:10000:30", "sine:10000:30"), files=None):
    f = dict(files or {})
    if cal:
        f["chk1kb"] = cal_file()
    c, d = spawn(files=f, args=("-t", "14", *extra))
    for ch, s in enumerate(src):
        if s:
            assert c.set_src(ch, s) == 0
    return c, d


def live(c):
    return wait_for(lambda: vstat(c)[1]["live"] == 1)


def wait_vb(c, ch, vb, timeout=8):
    return wait_for(lambda: vstat(c)[0][ch]["vb"] == vb, timeout=timeout)


def pp_uv(c, ch=0):
    return table(c)[2][ch][0]


def near(v, ref, tol):
    return abs(v - ref) <= tol * abs(ref)


# default scale
def test_default_scale_is_the_old_fixed_value(spawn):
    c, _ = kspawn(spawn, cal=False)                                       # no -K: nothing touches the analog stage
    ch, fe = vstat(c)
    assert ch[0]["vb"] == 5 and ch[0]["probe"] == 1 and ch[0]["uv"] == 40000 and ch[1]["uv"] == 40000
    assert fe["live"] == 0 and fe["armed"] == 0
    st = c.status()
    assert wait_for(lambda: c.status()["meas"][0]["pp"] > 0 and c.status()["stat"][0]["n"] >= 8)
    st = c.status()
    t, uvc, uv = table(c)
    assert uvc == (40000, 40000)
    pp = st["meas"][0]["pp"]
    assert abs(t[0][M_PKPK][2] - pp * 40) <= 40  # counts x 40 mV
    assert abs(uv[0][0] - t[0][M_PKPK][2] * 1000) <= 500                   # the exact value rounds to the mV of the table
    assert t[0][M_MAX][2] > 0 > t[0][M_MIN][2]


def test_old_status_offsets_are_unchanged(spawn):
    c, _ = kspawn(spawn, cal=False)
    p = c.request(0x43, 0x71)
    assert len(p) == 318
    st = c.status()                                                       # the older fields still decode
    assert st["tb"] == 14 and st["period_ns"] == 400 and len(st["meas"]) == 2 and len(st["stat"]) == 2
    assert struct.unpack("<b", p[81:82])[0] == -1                         # menu page closed


# the scale per range and probe
def test_amplitude_matches_every_range(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("sine:10000:10", "sine:10000:10"))
    assert live(c)
    for vb in list(range(4, -1, -1)) + list(range(1, 11)):
        # a source that fills about 60 counts of amplitude at this range; its physical amplitude is amp counts of range 5 = amp x 40 mV
        amp = 60.0 / VB_GAIN[vb] / 2
        c.set_src(0, f"sine:10000:{amp:.4f}")
        c.set_src(1, f"sine:10000:{amp:.4f}")
        ref_uv = 2 * amp * 40000
        cur = vstat(c)[0][0]["vb"]
        for _ in range(abs(vb - cur)):
            key(c, "VT-CH1-VBADD" if vb > cur else "VT-CH1-VBSUB")
            key(c, "VT-CH2-VBADD" if vb > cur else "VT-CH2-VBSUB")
            time.sleep(0.02)
        assert wait_vb(c, 0, vb) and wait_vb(c, 1, vb), vb
        tol = 0.08 if vb in (0, 1, 9, 10) else 0.04
        ok = wait_for(lambda: all(near(pp_uv(c, k), ref_uv, tol) for k in (0, 1)) and vstat(c)[0][0]["uv"] == VDIV_UV[vb] * 10 // 25, timeout=12)
        assert ok, (vb, pp_uv(c, 0), pp_uv(c, 1), ref_uv)
    ch, fe = vstat(c)
    assert fe["relay"] == 0 or fe["relay"] <= 6                             # crossing the divider: one change per direction and channel


def test_probe_scales_the_volts_not_the_counts(spawn):
    c, _ = kspawn(spawn, cal=False)
    assert wait_for(lambda: c.status()["stat"][0]["n"] >= 8)
    counts = c.status()["meas"][0]["pp"]
    for k, (name, uvc) in enumerate((("1x", 4000), ("10x", 40000), ("100x", 400000))):
        key(c, "VT-CH1-MENU")
        if k == 0:
            assert c.status()["menu_page"] == 18                          # the CH1 page
        key(c, "FN-2")                                                    # PROBE: 10x -> 100x -> 1x -> 10x
        key(c, "VT-CH1-MENU")
        ch, _ = vstat(c)
        want = [400000, 4000, 40000][k]
        assert ch[0]["uv"] == want and ch[1]["uv"] == 40000
        assert wait_for(lambda: near(pp_uv(c, 0), counts * want, 0.04) and c.status()["stat"][0]["n"] >= 3), (k, pp_uv(c, 0), counts * want)
    assert vstat(c)[0][0]["probe"] == 1


def test_probe_survives_a_restart(spawn, tmp_path):
    c, d = kspawn(spawn, cal=False, files={"settings.cfg": "vp0=2\nvi1=1\nvo1=0\n"})
    ch, _ = vstat(c)
    assert ch[0]["probe"] == 2 and ch[0]["uv"] == 400000 and ch[1]["inv"] == 1 and ch[1]["on"] == 0 and ch[1]["probe"] == 1


# knobs and keys
def test_vb_knob_steps_one_range_per_detent_and_has_limits(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("sine:10000:5", "sine:10000:5"))
    assert live(c)
    codes(c, "VT-CH1-VBADD", 3)                                            # the first detent of a stepped knob needs three codes
    assert wait_vb(c, 0, 6) and vstat(c)[0][1]["vb"] == 5
    time.sleep(1.1)                                                        # stale: the rest position of the knob is forgotten
    codes(c, "VT-CH1-VBADD", 7)                                            # two steps
    assert wait_vb(c, 0, 8)
    assert _shadow(c)[0x41] & 0x0700 == 0 and _shadow(c)[0x40] & 0x0020 != 0   # divider in, trigger byte only
    for _ in range(8):
        key(c, "VT-CH1-VBADD")
        time.sleep(0.15)
    assert wait_vb(c, 0, 10) and vstat(c)[0][0]["uv"] == 5000000 * 10 // 25
    key(c, "VT-CH1-VBADD")
    time.sleep(0.4)
    assert vstat(c)[0][0]["vb"] == 10                                      # the largest range stays
    for _ in range(14):
        key(c, "VT-CH1-VBSUB")
        time.sleep(0.15)
    assert wait_vb(c, 0, 0, timeout=15)
    key(c, "VT-CH1-VBSUB")
    time.sleep(0.4)
    assert vstat(c)[0][0]["vb"] == 0 and vstat(c)[0][1]["vb"] == 5         # CH2 was never touched


def test_a_fast_knob_walks_one_range_per_100_ms(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"))
    assert live(c)
    for _ in range(4):                                                     # four steps at once: the target moves, the walk keeps 100 ms between ranges
        key(c, "VT-CH1-VBADD")
    t0 = time.time()
    assert wait_vb(c, 0, 9)
    assert time.time() - t0 >= 0.3                                         # 4 ranges, at least 3 gaps of 100 ms
    log = c.request(0x43, 0x7C, bytes([9]))
    vga = [struct.unpack("<H", log[3 * i + 1:3 * i + 3])[0] for i in range(len(log) // 3) if log[3 * i] == 0x41 and struct.unpack("<H", log[3 * i + 1:3 * i + 3])[0] & 0x0700]
    assert [v & 0xFF for v in vga][-4:] == [6, 65, 33, 16]                 # range 6 .. 9, the divider (relay) went in before 65


def test_position_knob_is_one_count_per_code_and_pzero(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("dc:0", "dc:0"))
    assert live(c)
    codes(c, "VT-CH1-PADD", 6)                                             # the first code only sets the rest position: 5 steps
    assert wait_for(lambda: vstat(c)[0][0]["pos"] == 5)
    assert _shadow(c)[0x24] == 29300 + 40 * 5 and _shadow(c)[0x20] == 29300
    codes(c, "VT-CH1-PADD", -3)
    assert wait_for(lambda: vstat(c)[0][0]["pos"] == 2)
    key(c, "VT-CH1-PZERO")
    assert vstat(c)[0][0]["pos"] == 0 and _shadow(c)[0x24] == 29300
    codes(c, "VT-CH2-PADD", -4)
    assert wait_for(lambda: vstat(c)[0][1]["pos"] == -3)


def test_position_moves_the_trace_and_the_absolute_values_follow_the_zero_line(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("dc:20", "dc:-20"))
    assert live(c)
    assert wait_for(lambda: table(c)[1][0] == 40000 and near(table(c)[2][0][1], 20 * 40000, 0.02) and c.status()["stat"][0]["n"] >= 4)
    for _ in range(10):
        key(c, "VT-CH1-PADD")
    assert vstat(c)[0][0]["pos"] == 10
    # the trace moved by 10 counts, the voltage did not: mean and extremes are read relative to the position of the record
    def rec_mean():
        r = c.request(0x43, 0x64, struct.pack("<HH", 1, 2 * 4064))
        return float(np.frombuffer(r, dtype=np.int8)[:4064].mean())

    assert wait_for(lambda: abs(rec_mean() - 30) < 1.5, timeout=8)         # the record itself holds the shifted trace (dc 20 + 10 counts)
    assert wait_for(lambda: near(table(c)[2][0][1], 20 * 40000, 0.02) and near(table(c)[2][0][4], 20 * 40000, 0.02), timeout=10)
    assert near(table(c)[2][1][1], -20 * 40000, 0.02)                      # CH2 did not move


def test_pzero_and_menu_key_toggle_pages(spawn):
    c, _ = kspawn(spawn, cal=False)
    key(c, "VT-CH1-MENU")
    assert c.status()["menu_page"] == 18
    key(c, "VT-CH2-MENU")
    assert c.status()["menu_page"] == 19                                  # the other channel's page, not closed
    key(c, "VT-CH2-MENU")
    assert c.status()["menu_page"] == -1
    key(c, "VT-CH1-MENU")
    key(c, "VT-CH1-MENU")
    assert c.status()["menu_page"] == -1


# menu: coupling, bandwidth, invert, channel on / off
def test_coupling_bandwidth_invert_and_channel_menu(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("dc:20", "sine:10000:20"))
    assert live(c)
    key(c, "VT-CH1-MENU")
    key(c, "FN-0")                                                         # DC -> AC
    ch, _ = vstat(c)
    assert ch[0]["couple"] == 1 and _shadow(c)[0x40] & 0x0080 == 0 and _shadow(c)[0x40] & 0x0004
    assert wait_for(lambda: abs(table(c)[2][0][1]) < 0.05 * 20 * 40000, timeout=10)      # AC removes the 20 count offset
    key(c, "FN-0")                                                         # AC -> GND
    assert vstat(c)[0][0]["couple"] == 2 and _shadow(c)[0x40] & 0x0004 == 0
    key(c, "FN-0")                                                         # GND -> DC goes through AC
    assert vstat(c)[0][0]["couple"] == 0 and _shadow(c)[0x40] & 0x0084 == 0x0084
    assert wait_for(lambda: near(table(c)[2][0][1], 20 * 40000, 0.03), timeout=10)
    assert vstat(c)[0][1]["couple"] == 0                                   # CH2 untouched
    key(c, "FN-1")                                                         # bandwidth limit on
    assert vstat(c)[0][0]["bw"] == 1 and _shadow(c)[0x1C] == 0xED80 and _shadow(c)[0x40] & 0x0008 == 0
    key(c, "FN-1")
    assert vstat(c)[0][0]["bw"] == 0 and _shadow(c)[0x1C] == 0xA8C0
    key(c, "FN-3")                                                         # invert
    assert vstat(c)[0][0]["inv"] == 1
    assert wait_for(lambda: near(table(c)[2][0][1], -20 * 40000, 0.03), timeout=10)
    t = table(c)[2][0]
    assert t[3] <= t[4] and t[3] < 0                                       # MIN < 0: the inverted view
    key(c, "FN-3")
    assert wait_for(lambda: near(table(c)[2][0][1], 20 * 40000, 0.03), timeout=10)
    fb = c.screenshot()
    rows = slice(36, 436)
    on_px = count(fb, COL_CH1, rows, (14, 654))
    assert on_px > 300
    key(c, "FN-4")                                                         # channel off: no trace
    assert vstat(c)[0][0]["on"] == 0
    time.sleep(0.5)
    fb = c.screenshot()
    assert count(fb, COL_CH1, rows, (14, 654)) < on_px // 20
    assert count(fb, COL_CH2, rows, (14, 654)) > 300                       # CH2 still drawn
    key(c, "VT-CH1-MENU")
    assert c.status()["menu_page"] == -1


def test_invert_negates_the_view_and_measurements_but_not_the_record(spawn):
    c, _ = kspawn(spawn, cal=False, src=("dc:30", "sine:10000:30"))
    assert wait_for(lambda: c.status()["stat"][0]["n"] >= 4)
    key(c, "VT-CH2-MENU")
    key(c, "FN-3")
    assert vstat(c)[0][1]["inv"] == 1
    assert wait_for(lambda: c.status()["stat"][1]["n"] >= 4)
    r = c.request(0x43, 0x64, struct.pack("<HH", 1, 2 * 4064))
    ch2 = np.frombuffer(r, dtype=np.int8)[4064:]
    assert abs(float(ch2.max()) - 30) <= 2                                 # raw record: the sine is still positive-going first
    t = table(c)[2][1]
    assert t[3] <= 0 <= t[4]


# the gate: -K mode, nothing
def test_without_k_and_gate_the_knobs_change_nothing(spawn):
    c, _ = kspawn(spawn, cal=True)
    ch, fe = vstat(c)
    assert fe["live"] == 0
    sh = _shadow(c)
    for name in ("VT-CH1-VBADD", "VT-CH1-VBSUB", "VT-CH2-VBADD", "VT-CH1-PADD", "VT-CH1-PZERO"):
        key(c, name)
    key(c, "VT-CH1-MENU")
    for slot in ("FN-0", "FN-1"):
        key(c, slot)
    time.sleep(0.4)
    ch, _ = vstat(c)
    assert ch[0]["vb"] == 5 and ch[0]["couple"] == 0 and ch[0]["bw"] == 0 and ch[0]["pos"] == 0
    assert _shadow(c) == sh                                                # not one register was written
    key(c, "FN-2")                                                         # probe is software: it works
    assert vstat(c)[0][0]["probe"] == 2


def test_failed_cold_start_keeps_the_gate_closed(spawn):
    c, d = kspawn(spawn, extra=("-K", "5,5"), cal=False)                    # no calibration file: the cold start fails
    assert wait_for(lambda: (d / "otd.cold").exists() and (d / "otd.cold").read_text().strip() == "cold start result 14", timeout=8)
    assert vstat(c)[1]["live"] == 0
    key(c, "VT-CH1-VBADD")
    time.sleep(0.4)
    assert vstat(c)[0][0]["vb"] == 5
    assert _op(c, 5, 0, 6, 0) == b"\x02"                                    # locked: not live


def test_the_gate_file_alone_does_not_open_the_knobs_without_k(spawn):
    c, d = spawn(files={"analog.enable": "1\n", "chk1kb": cal_file()})    # default boot: the gate file does not unlock the analog stage
    ANALOG = (0x16, 0x17, 0x1C, 0x1D, 0x1E, 0x1F, 0x20, 0x21, 0x24, 0x25, 0x40, 0x41, 0x42)
    sh = [_shadow(c)[r] for r in ANALOG]
    key(c, "VT-CH1-VBADD")
    key(c, "VT-CH1-MENU")
    key(c, "FN-0")
    time.sleep(0.4)
    assert vstat(c)[1]["live"] == 0 and vstat(c)[1]["armed"] == 0
    assert vstat(c)[0][0]["vb"] == 5 and vstat(c)[0][0]["couple"] == 0
    assert _op(c, 5, 0, 6, 0) == b"\x02"
    assert [_shadow(c)[r] for r in ANALOG] == sh                           # not one register of the analog stage was written


def test_k_opens_the_knobs_of_the_front_end(spawn):
    c, d = _afe_spawn(spawn)
    assert wait_for(lambda: vstat(c)[1]["armed"] == 1 and vstat(c)[1]["live"] == 1)
    key(c, "VT-CH1-VBADD")
    assert wait_vb(c, 0, 6)
    assert _op(c, 10) is not None
    key(c, "VT-CH2-MENU")
    key(c, "FN-0")
    assert vstat(c)[0][1]["couple"] == 1


def test_a_change_made_through_the_link_is_followed_by_the_display(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"))
    assert live(c)
    assert _op(c, 5, 0, 4, 0) == b"\x00"                                    # arm already done by -K
    assert wait_vb(c, 0, 4)
    assert vstat(c)[0][0]["uv"] == 20000
    assert _op(c, 8, 0, *struct.pack("<h", 7)) == b"\x00"
    assert wait_for(lambda: vstat(c)[0][0]["pos"] == 7)


# relay rate limit
def test_relay_limit_is_a_window_and_the_ui_shows_a_message(spawn, monkeypatch):
    monkeypatch.setenv("OTD_RELAY_WINDOW_MS", "2500")
    c, _ = kspawn(spawn, extra=("-K", "5,5"))
    assert live(c)
    assert vstat(c)[1]["relay"] == 0                                        # the start-up of -K is not counted
    res = []
    for i in range(44):                                                     # DC <-> AC: one relay bit each
        res.append(_op(c, 6, 0, 1 if i % 2 == 0 else 0)[0])
    assert res[:40] == [0] * 40 and res[40:] == [17, 0, 17, 0], res         # AC refused; DC is where it already is (no relay bit, no count)
    ch, fe = vstat(c)
    assert fe["relay"] == 40 and fe["wait"] >= 1
    key(c, "VT-CH1-MENU")
    key(c, "FN-0")                                                          # the menu refuses without breaking anything
    key(c, "VT-CH1-MENU")
    time.sleep(0.2)
    cp = vstat(c)[0][0]["couple"]
    assert cp == 0                                                          # 40 toggles ended on DC; the menu press (-> AC) was refused
    assert wait_for(lambda: vstat(c)[1]["wait"] == 0, timeout=6)            # the window slides: the oldest change leaves it
    assert _op(c, 6, 0, 1) == b"\x00"
    assert c.echo(b"alive") == b"alive"


def test_relay_limit_keeps_counting_across_a_repeated_cold_start(spawn, monkeypatch):
    monkeypatch.setenv("OTD_RELAY_WINDOW_MS", "60000")
    c, _ = kspawn(spawn, extra=("-K", "5,5"))
    assert live(c)
    for i in range(40):
        assert _op(c, 6, 0, 1 if i % 2 == 0 else 0) == b"\x00"
    assert _op(c, 11, 5, 5, 0, 0, 1) == b"\x11"                             # repeating the cold start does not give a fresh allowance
    assert vstat(c)[1]["relay"] == 40


# history keeps the scale of the record
def test_stored_records_are_measured_with_their_own_scale(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("sine:10000:20", "sine:10000:20"))
    assert live(c)
    assert wait_for(lambda: near(pp_uv(c, 0), 2 * 20 * 40000, 0.03) and c.status()["stat"][0]["n"] >= 8)
    time.sleep(0.5)
    key(c, "VT-CH1-VBSUB")                                                  # range 4: twice the counts, the same volts
    assert wait_vb(c, 0, 4)
    time.sleep(0.15)                                                        # a few records of range 4 in the ring (it holds 512, about a second at this time base)
    key(c, "CT-RS")                                                         # stop and browse
    time.sleep(0.3)
    for _ in range(60):
        key(c, "TG-PSUB")                                                   # ten records older per step: the oldest record
    seen = {}
    for _ in range(60):                                                     # walk to the newest record, ten records at a time
        time.sleep(0.2)
        pp = c.status()["meas"][0]["pp"]
        uv = pp_uv(c, 0)
        if abs(pp - 40) <= 3 or abs(pp - 80) <= 4:                          # a record of range 5 (40 counts) or of range 4 (80 counts)
            assert near(uv, 2 * 20 * 40000, 0.05), (pp, uv)                 # ... both are 1.6 V: each is measured with its own scale
            seen[40 if pp < 60 else 80] = seen.get(40 if pp < 60 else 80, 0) + 1
        key(c, "TG-PADD")
    assert 40 in seen and 80 in seen, seen


# link robustness
def test_link_survives_garbage_and_fast_knobs(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"))
    assert live(c)
    rnd = random.Random(7)
    for _ in range(60):
        n = rnd.randint(0, 9)
        pl = bytes(rnd.randrange(256) for _ in range(n))
        try:
            c.request(0x43, 0x7C, bytes([rnd.choice((4, 5, 6, 7, 8, 9, 10, 11, 1, 2, 3))]) + pl)
        except (AssertionError, EOFError):
            pass
        c.request(0x43, 0x72, struct.pack("<H", rnd.randrange(0, 60)))
    for i in range(80):
        c.request(0x43, 0x67, rnd.choice([92, 89, 93, 88, 41, 45, 40, 44, 12, 9, 13, 8, 120, 124, 121, 125]).to_bytes(2, "little"))
    time.sleep(1.0)
    assert c.echo(b"still here") == b"still here"
    ch, fe = vstat(c)
    assert all(0 <= x["vb"] <= 10 for x in ch) and fe["relay"] <= 40
    assert len(c.request(0x43, 0x71)) == 318


def test_ui_stays_responsive_while_the_range_walks(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"))
    assert live(c)
    for _ in range(10):
        key(c, "VT-CH1-VBADD")
    t0 = time.time()
    worst = 0.0
    while time.time() - t0 < 1.5:
        t1 = time.time()
        c.echo(b"x")
        worst = max(worst, time.time() - t1)
    assert worst < 0.12                                                     # a walk step blocks the loop for one 10 ms settle, not for the whole walk
    assert wait_vb(c, 0, 10)


# display
def test_cards_markers_and_screenshot(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("sine:10000:30", "dc:0"))
    assert live(c)
    time.sleep(0.6)
    fb0 = c.screenshot()
    strip0 = fb0[441:478, 2:310].copy()
    codes(c, "VT-CH1-PADD", 21)                                             # +20 counts = 40 pixels up
    assert wait_for(lambda: vstat(c)[0][0]["pos"] == 20)
    time.sleep(0.5)
    fb1 = c.screenshot()

    def marker_y(fb, color):
        reg = fb[30:442, 0:8].astype(int)
        d = ((((reg >> 11) & 31) - (color >> 11)) ** 2 * 64 + (((reg >> 5) & 63) - ((color >> 5) & 63)) ** 2 * 16 + ((reg & 31) - (color & 31)) ** 2 * 64)
        ys = np.nonzero((d < 900).any(axis=1))[0]
        return float(ys.mean()) + 30 if len(ys) else None

    y0, y1 = marker_y(fb0, COL_CH1), marker_y(fb1, COL_CH1)
    assert y0 is not None and y1 is not None and abs(y0 - 236) <= 2 and abs((y0 - y1) - 40) <= 2
    assert marker_y(fb1, COL_CH2) is not None and abs(marker_y(fb1, COL_CH2) - 236) <= 2        # CH2 did not move
    key(c, "VT-CH1-VBSUB")
    assert wait_vb(c, 0, 4)
    time.sleep(0.6)
    fb2 = c.screenshot()
    assert not np.array_equal(fb2[441:478, 2:154], fb1[441:478, 2:154])      # the V/div card shows the new range
    key(c, "VT-CH1-MENU")
    time.sleep(0.4)
    save_png(c.screenshot(), "vertical")


# zoomFactorM1k of the calibration file: volts per RAW count
@pytest.mark.parametrize("zoom", [None, 1089, 1118])
def test_zoom_factor_corrects_the_volts_not_the_samples(spawn, zoom):
    c, d = spawn(files={"chk1kb": cal_file(zoom=zoom)}, args=("-t", "14", "-K", "5,5"))
    c.set_src(0, "sine:10000:30")
    c.set_src(1, "dc:20")
    assert live(c)
    z = zoom or 1024
    ch, _ = vstat(c)
    assert ch[0]["uv"] == (40000 * z + 512) // 1024  # per raw count: 40 mV x zoom / 1024 (default zoom 1024)
    want = 2 * 30 * 40000                                                  # the source is 1.2 V peak at range 5, 10x, whatever the zoom
    assert wait_for(lambda: near(pp_uv(c, 0), want, 0.02) and near(table(c)[2][1][1], 20 * 40000, 0.02), timeout=10), (pp_uv(c, 0), table(c)[2][1][1])
    r = c.request(0x43, 0x64, struct.pack("<HH", 1, 2 * 4064))
    a = np.frombuffer(r, dtype=np.int8)
    assert abs(float(a[:4064].max()) - 30 * 1024 / z) <= 1.5               # the samples themselves are raw: smaller by 1024 / zoom
    for _ in range(10):
        key(c, "VT-CH2-PADD")                                              # position +10 calibrated counts = 10 x 1024 / zoom raw counts
    assert wait_for(lambda: abs(float(np.frombuffer(c.request(0x43, 0x64, struct.pack("<HH", 1, 2 * 4064)), dtype=np.int8)[4064:].mean()) - (20 + 10) * 1024 / z) < 1.0, timeout=8)
    assert wait_for(lambda: near(table(c)[2][1][1], 20 * 40000, 0.02), timeout=8)         # the voltage does not move with the position


def test_trigger_level_follows_the_position_of_ch1(spawn):
    """the level is a voltage: moving the curve moves the trigger level (and the marker) with it, so the trigger keeps cutting the same point"""
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("dc:0", "dc:0"))
    assert live(c)
    lv0 = c.status()["level"]
    codes(c, "VT-CH1-PADD", 6)                                             # position +5
    assert wait_for(lambda: vstat(c)[0][0]["pos"] == 5)
    assert wait_for(lambda: c.status()["level"] == lv0 + 5)
    codes(c, "VT-CH1-PADD", -3)                                            # position +2
    assert wait_for(lambda: c.status()["level"] == lv0 + 2)
    key(c, "VT-CH1-PZERO")
    assert wait_for(lambda: c.status()["level"] == lv0)
    codes(c, "VT-CH2-PADD", -4)                                            # CH2 is not the trigger channel
    time.sleep(0.3)
    assert c.status()["level"] == lv0
