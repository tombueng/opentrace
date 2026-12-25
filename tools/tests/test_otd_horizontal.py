"""Horizontal position, zoom window and hold-off of otd (target/otd/horiz.c, config.c, link.c; docs/manual/03-main-view.md, 06-trigger.md).
The position is a display setting: the window of 3200 samples moves over the record of 4064 (trigger point at sample 2022). Hold-off is written to
the trigger registers 0x0a / 0x0b only. Settings.cfg keeps the time base, the trigger, the hold-off and the position."""
import struct
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from test_otd_host import binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_keys2 import press
from test_otd_robust import asan_binary, start_asan  # noqa: F401  (fixtures: the sanitizer build)
from test_otd_ui import ORANGE, save_png, spawn, wait_for  # noqa: F401  (fixtures)

CENTER = 2022
GX, GY, GW = 14, 36, 640
CH1 = (0xFF >> 3) << 11 | (0xD4 >> 2) << 5 | (0x3B >> 3)


def hstat(c):
    """the horizontal block of STATUS (offset 301): position, zoom, window, first sample, hold-off"""
    p = c.request(0x43, 0x71)
    assert len(p) >= 312
    pos, zoom, span, start, hold = struct.unpack_from("<hBHHI", p, 301)
    return {"pos": pos, "zoom": zoom, "span": span, "start": start, "hold": hold}


def hop(c, op, pos=0x7FFF, zoom=0xFF):
    """link 0x77 op 5 get, 6 set, 7 reset: the reply as a dict, or the result code when it is not 0"""
    pl = struct.pack("<BhB", op, pos, zoom) if op == 6 else bytes([op])
    r = c.request(0x43, 0x77, pl)
    if r[0]:
        return r[0]
    pos, zoom, span, start, lo, hi, per, pos_ns, hold = struct.unpack("<hBHHhhIqI", r[1:])
    return {"pos": pos, "zoom": zoom, "span": span, "start": start, "lo": lo, "hi": hi, "period_ns": per, "pos_ns": pos_ns, "hold": hold}


def marker_x(fb):
    """centre column of the trigger point marker in the top row of the grid"""
    cols = np.flatnonzero(fb[GY, GX:GX + GW] == ORANGE)
    return None if not len(cols) else GX + float(cols.mean())


def ch1_mask(fb):
    reg = fb[GY + 20:GY + 380, GX:GX + GW].astype(int)
    d = ((((reg >> 11) & 31) - (CH1 >> 11)) ** 2 * 64 + (((reg >> 5) & 63) - ((CH1 >> 5) & 63)) ** 2 * 16 + ((reg & 31) - (CH1 & 31)) ** 2 * 64)
    return d < 2500


def stopped(c):
    assert c.config(mode=1) == 0
    assert wait_for(lambda: c.status()["mode"] == 1)
    time.sleep(0.3)


# position by knob, key press and link

def test_default_block_and_limits(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    h = hstat(c)
    assert h == {"pos": 0, "zoom": 0, "span": 3200, "start": CENTER - 1600, "hold": 50}
    r = hop(c, 5)
    assert (r["lo"], r["hi"]) == (-442, 422), "the window of 3200 stays inside the record of 4064 samples: -2.2 .. +2.1 divisions"
    assert r["period_ns"] > 0
    assert r["pos_ns"] == 0 and r["hold"] == 50


def test_knob_steps_and_stops_at_the_limits(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    assert c.ui_key(K["HZ-PADD"]) == 0
    assert hstat(c)["pos"] == 5, "one code = one pixel = 5 samples at x1 (four codes make a detent: 20 samples = 1/160 of the window)"
    for _ in range(100):
        c.ui_key(K["HZ-PADD"])
    h = hstat(c)
    assert h["pos"] == 422 and h["start"] == 0, "the window reaches the start of the record and stops"
    for _ in range(200):
        c.ui_key(K["HZ-PSUB"])
    h = hstat(c)
    assert h["pos"] == -442 and h["start"] == 4064 - 3200, "and the end of the record"
    assert c.status()["mode"] == 0, "a display setting: the acquisition runs on"


def test_press_resets_the_position(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    for _ in range(20):
        c.ui_key(K["HZ-PSUB"])
    assert hstat(c)["pos"] == -100
    press(c, "HZ-PZERO")
    assert hstat(c)["pos"] == 0
    press(c, "HZ-PZERO")
    assert hstat(c)["pos"] == 0


def test_link_op_set_reset_and_refusals(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    r = hop(c, 6, 200, 0xFF)
    assert r["pos"] == 200 and r["start"] == CENTER - 1600 - 200 and r["pos_ns"] == 200 * r["period_ns"]
    assert hop(c, 6, 423) == 1 and hop(c, 6, -443) == 1, "out of range: refused, nothing changes"
    assert hop(c, 5)["pos"] == 200
    assert hop(c, 6, 0x7FFF, 9) == 1, "bad zoom"
    r = hop(c, 6, 0x7FFF, 2)                                    # x4: the window is 800 samples, the position stays
    assert (r["zoom"], r["span"], r["pos"]) == (2, 800, 200) and r["start"] == CENTER - 400 - 200
    assert (r["lo"], r["hi"]) == (CENTER - 400 - (4064 - 800), CENTER - 400)
    r = hop(c, 6, 1500, 2)
    assert r["pos"] == 1500 and r["start"] == 122, "zoomed the window can go much further: the position range grows"
    r = hop(c, 6, 0x7FFF, 0)                                    # back to x1: a position that no longer fits is clamped
    assert r["pos"] == 422
    assert hop(c, 7)["pos"] == 0
    assert c.request(0x43, 0x77, bytes([6, 1])) == b"\x01", "short payload"


def test_position_follows_the_time_base_in_time(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    hop(c, 6, 200)
    t0 = hop(c, 5)
    assert t0["pos_ns"] == 200 * t0["period_ns"]
    assert c.config(tb=17) == 0                                 # ten times the time per division: the same time is a tenth of the samples
    assert wait_for(lambda: hop(c, 5)["pos"] == 20, timeout=4)
    assert hop(c, 5)["pos_ns"] == t0["pos_ns"], "the position is kept in time"


# what the screen shows

def test_marker_and_trace_move_with_the_position(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    stopped(c)
    for _ in range(50):                                         # a slow machine needs longer for the first trace
        base = c.screenshot()
        if ch1_mask(base).sum() > 200:
            break
        time.sleep(0.2)
    m0 = marker_x(base)
    assert m0 == pytest.approx(GX + 320, abs=1), "default: the trigger point is in the middle"
    hop(c, 6, 200)                                              # one division = 40 pixels to the right
    for _ in range(50):
        time.sleep(0.2)
        fb = c.screenshot()
        if marker_x(fb) == m0 + 40 and ch1_mask(fb).sum() > 200:
            break
    assert marker_x(fb) == pytest.approx(m0 + 40, abs=1)
    a, b = ch1_mask(base), ch1_mask(fb)
    sh = np.zeros_like(a)
    sh[:, 40:] = a[:, :-40]                                     # the old picture moved 40 pixels to the right
    keep = np.zeros_like(a)
    keep[:, 60:GW - 20] = True
    both, either = (sh & b & keep).sum(), ((sh | b) & keep).sum()
    assert either > 200 and both / either > 0.8, "the trace is the same curve, 40 pixels further right (%d of %d)" % (both, either)
    hop(c, 6, -442)
    time.sleep(0.5)
    fb2 = c.screenshot()
    assert marker_x(fb2) == pytest.approx(GX + 320 - 442 / 5, abs=1.5)
    hop(c, 6, 0)
    time.sleep(0.5)
    again = c.screenshot()
    assert marker_x(again) == pytest.approx(m0, abs=1)
    area = (slice(GY + 80, GY + 380), slice(GX, GX + GW))             # below the ticker of the remote commands
    assert (again[area] == base[area]).mean() > 0.97, "position 0 restores the picture"


def test_the_knob_on_the_panel_register_moves_the_window_and_gives_the_manual_picture(spawn):
    """the quadrature codes of HZ-PADD (108, 105, 109, 104; four make a detent) through the key register: 10 detents = 40 codes = 200 samples = one division = 40 pixels
    to the right. No link command is involved, so the picture has no remote ticker (docs/img/otd_ui_horizontal_position.png, chapter 3)"""
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    time.sleep(1.0)
    for _ in range(10):
        for code in (108, 105, 109, 104):
            c.request(0x43, 0x67, code.to_bytes(2, "little"))
    assert wait_for(lambda: 190 <= hstat(c)["pos"] <= 200, timeout=4), hstat(c)         # the first code of a knob only finds its place
    time.sleep(0.8)
    fb = c.screenshot()
    assert marker_x(fb) == pytest.approx(GX + 320 + hstat(c)["pos"] / 5, abs=1)
    save_png(fb, "horizontal_position")


def test_marker_leaves_the_window_as_an_arrow(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    stopped(c)
    hop(c, 6, 0x7FFF, 4)                                        # x16: 200 samples
    hop(c, 6, 1000)                                             # the trigger point is 1000 samples = 5 windows to the right of the centre
    time.sleep(0.5)
    fb = c.screenshot()
    assert marker_x(fb) is not None and marker_x(fb) > GX + GW - 14, "an arrow at the right edge"
    hop(c, 6, -1000)
    time.sleep(0.5)
    fb = c.screenshot()
    assert marker_x(fb) is not None and marker_x(fb) < GX + 14, "an arrow at the left edge"


def test_zoom_shows_a_part_of_the_record_larger(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    stopped(c)
    full = ch1_mask(c.screenshot())
    hop(c, 6, 0, 1)                                             # x2
    time.sleep(0.5)
    z = ch1_mask(c.screenshot())
    cols = lambda m: np.flatnonzero(m.any(axis=0))
    assert len(cols(z)) > 500 and len(cols(full)) > 500
    # the square wave has fewer edges in half the window
    edges = lambda m: int((np.abs(np.diff(m.sum(axis=0).astype(int))) > 60).sum())
    assert edges(z) < edges(full)
    c.ui_key(K["HZ-MENU"])
    p = c.request(0x43, 0x6e, bytes([16, 0, 0, 6]))             # entry 6 of the page: ZOOM
    assert p[1] == 1 and b"ZOOM" in p


def test_minimap_frame_follows_the_window(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    stopped(c)
    a = c.screenshot()
    hop(c, 6, 0x7FFF, 3)                                        # x8: the frame narrows to 400 of 4064 samples
    time.sleep(0.5)
    b = c.screenshot()
    area = (slice(6, 26), slice(178, 398))
    assert (a[area] != b[area]).sum() > 100


# the page and the history

def test_page_entries_and_value_mode(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    c.ui_key(K["HZ-MENU"])
    assert c.status()["menu_page"] == 0
    for e, label in ((4, b"POSITION -"), (5, b"POSITION +"), (6, b"ZOOM"), (7, b"CENTER")):
        r = c.request(0x43, 0x6e, bytes([16, 0, 0, e]))
        assert r[1] == 1 and label in r, (e, r)
    c.request(0x43, 0x6e, bytes([16, 1, 0, 5]))                 # value mode on POSITION +
    c.ui_key(K["FN-MRIGHT"])
    assert hstat(c)["pos"] == 5
    c.ui_key(K["FN-MLEFT"]); c.ui_key(K["FN-MLEFT"])
    assert hstat(c)["pos"] == -5
    c.request(0x43, 0x6e, bytes([16, 1, 0, 6]))                 # ZOOM cycles
    c.ui_key(K["FN-MRIGHT"])
    assert hstat(c)["zoom"] == 1
    c.ui_key(K["FN-MLEFT"])
    assert hstat(c)["zoom"] == 0
    c.request(0x43, 0x6e, bytes([16, 1, 0, 7]))                 # CENTER is an action: turning only says so, the press runs it
    c.ui_key(K["FN-MRIGHT"])
    assert hstat(c)["pos"] == -5


def test_the_knob_browses_the_history_on_the_history_pages(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    assert wait_for(lambda: struct.unpack_from("<H", c.request(0x43, 0x71), 110)[0] >= 12, timeout=15)
    stopped(c)
    c.ui_key(K["HZ-PSUB"])
    assert hstat(c)["pos"] == -5, "the history is not browsed by the knob any more: the window moves"
    assert struct.unpack_from("<H", c.request(0x43, 0x71), 114)[0] == 0
    c.ui_key(K["MENU-CURSOR"]); c.ui_key(K["MENU-CURSOR"])      # the History page
    assert c.status()["menu_page"] == 6
    c.ui_key(K["HZ-PSUB"])
    assert struct.unpack_from("<H", c.request(0x43, 0x71), 114)[0] > 0, "on the History page the knob walks through the records"
    assert hstat(c)["pos"] == -5
    c.ui_key(K["FN-MZERO"])                                     # the menu is closed, the record stays
    c.ui_key(K["HZ-PSUB"])
    assert hstat(c)["pos"] == -5, "while a stored record is shown the knob keeps walking the records"
    press(c, "HZ-PZERO")
    assert hstat(c)["pos"] == 0 and struct.unpack_from("<H", c.request(0x43, 0x71), 114)[0] == 0, "one press: position 0 and the live record"


def test_cursors_follow_the_window(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    stopped(c)
    assert c.request(0x43, 0x77, struct.pack("<BBBhhhh", 1, 1, 0, -800, 800, 25, -25))[0] == 0
    time.sleep(0.4)
    a = c.screenshot()
    hop(c, 6, 200)
    time.sleep(0.5)
    b = c.screenshot()
    area = (slice(GY + 1, GY + 399), slice(GX, GX + GW))
    assert (a[area] != b[area]).sum() > 500


# hold-off

def config_holdoff(c, ticks):
    pl = struct.pack("<BBhHBBIBBBI", 0xFF, 0xFF, 0x7FFF, 0xFFFF, 0xFF, 0xFF, 0xFFFFFFFF, 0xFF, 0xFF, 0xFF, 0xFFFFFFFF) + b"\xff" * 18 + struct.pack("<I", ticks)
    assert len(pl) == 41
    return c.request(0x43, 0x70, pl)[0]


def test_holdoff_registers_and_limits(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    sh = c.shadow()
    assert (sh[0x0a], sh[0x0b]) == (50, 0), "the default is 500 ns (50 clocks of 10 ns)"
    assert config_holdoff(c, 1000) == 0
    sh = c.shadow()
    assert (sh[0x0a], sh[0x0b]) == (1000, 0) and hstat(c)["hold"] == 1000
    assert config_holdoff(c, 70000) == 0
    sh = c.shadow()
    assert sh[0x0a] | (sh[0x0b] << 16) == 70000, "the high word goes to register 0x0b"
    assert config_holdoff(c, 9) == 1 and config_holdoff(c, 1_000_000_001) == 1
    assert hstat(c)["hold"] == 70000, "a value out of range changes nothing"
    assert config_holdoff(c, 10) == 0 and config_holdoff(c, 1_000_000_000) == 0
    assert hstat(c)["hold"] == 1_000_000_000
    assert config_holdoff(c, 0xFFFFFFFF) == 0 and hstat(c)["hold"] == 1_000_000_000, "keep"
    assert c.config(tb=15) == 0
    sh = c.shadow()
    assert sh[0x0a] | (sh[0x0b] << 16) == 1_000_000_000, "a new time base writes the hold-off again, it is not forgotten"


def test_holdoff_steps_on_the_trigger_page(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    c.ui_key(K["TG-MENU"])
    assert c.status()["menu_page"] == 1
    for e, label in ((7, b"HOLDOFF -"), (8, b"HOLDOFF +")):
        r = c.request(0x43, 0x6e, bytes([16, 0, 1, e]))
        assert r[1] == 1 and label in r
    assert b"500 ns" in c.request(0x43, 0x6e, bytes([16, 0, 1, 8]))
    c.request(0x43, 0x6e, bytes([16, 1, 1, 8]))                 # value mode on HOLDOFF +
    seq = []
    for _ in range(4):
        c.ui_key(K["FN-MRIGHT"])
        seq.append(hstat(c)["hold"])
    assert seq == [100, 200, 500, 1000], "the 1-2-5 series: 1 us, 2 us, 5 us, 10 us"
    for _ in range(40):
        c.ui_key(K["FN-MRIGHT"])
    assert hstat(c)["hold"] == 1_000_000_000, "10 s at the most"
    for _ in range(80):
        c.ui_key(K["FN-MLEFT"])
    assert hstat(c)["hold"] == 10, "100 ns at the least"
    sh = c.shadow()
    assert sh[0x0a] == 10 and sh[0x0b] == 0


def test_holdoff_only_touches_trigger_registers(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square"))
    before = c.shadow()
    assert config_holdoff(c, 2000) == 0
    after = c.shadow()
    changed = {i for i in range(len(before)) if before[i] != after[i]}
    assert changed <= {0x0a, 0x0b, 0x2e, 0x2d}, [hex(i) for i in sorted(changed)]


# settings.cfg

def test_time_base_trigger_holdoff_and_position_survive_a_restart(spawn, tmp_path):
    d = tmp_path / "persist"
    c, d = spawn(args=("-t", "14", "-1", "square"), d=d)
    assert c.config(tb=16, slope=1, level=-20, auto=0) == 0
    assert c.config(trig=1, neg=1, when=3, time_ns=40000) == 0
    assert config_holdoff(c, 7000) == 0
    hop(c, 6, -140, 1)
    c.request(0x43, 0x7e)                                       # quit: the settings are written at once
    time.sleep(0.6)
    txt = (d / "settings.cfg").read_text()
    tcfg = (16 - 9) | 1 << 5 | 0 << 6 | 1 << 7 | 1 << 9 | 3 << 10 | (-20 + 1000) << 12           # tb 16, falling, normal, pulse, negative, '<', level -20
    for k, v in (("tcfg", tcfg), ("tpt", 40000), ("thold", 7000), ("hz", (4096 - 140) | 1 << 13)):
        assert f"\n{k}={v}\n" in "\n" + txt, (k, txt)
    assert "tsens=" not in txt, "the automatic sensitivity is not saved"
    c2, _ = spawn(args=("-1", "square"), d=d)                   # no -t: the time base comes from the file
    st = c2.status()
    assert (st["tb"], st["slope"], st["level"], st["auto"], st["mode"]) == (16, 1, -20, 0, 0)
    assert (st["trig_type"], st["pulse_neg"], st["pulse_when"], st["pulse_time_ns"]) == (1, 1, 3, 40000)
    assert hstat(c2) == {"pos": -140, "zoom": 1, "span": 1600, "start": CENTER - 800 + 140, "hold": 7000}
    sh = c2.shadow()
    assert sh[0x0a] == 7000
    c2.request(0x43, 0x7e)
    time.sleep(0.5)
    c3, _ = spawn(args=("-t", "12", "-1", "square"), d=d)       # -t wins over the file for the time base only
    assert c3.status()["tb"] == 12 and hstat(c3)["hold"] == 7000


def test_a_damaged_file_leaves_the_defaults(spawn, tmp_path):
    d = tmp_path / "bad"
    d.mkdir()
    (d / "settings.cfg").write_text("tcfg=4294967295\ntpt=5\nthold=3\nhz=8191\n")
    c, _ = spawn(args=("-t", "14", "-1", "square"), d=d)
    st = c.status()
    assert (st["tb"], st["slope"], st["level"], st["trig_type"], st["pulse_time_ns"]) == (14, 0, 0, 0, 1000), "a bad tcfg and a bad pulse time leave the defaults"
    h = hstat(c)
    assert h["hold"] == 50 and h["zoom"] == 0 and h["pos"] == 422, "a hold-off below 100 ns is ignored; the position is clamped into the window"
    d2 = tmp_path / "bad2"
    d2.mkdir()
    (d2 / "settings.cfg").write_text("hz=61440\ntcfg=%d\n" % ((20 - 9) | 1 << 6 | 2 << 7 | (500 + 1000) << 12))      # zoom 7 does not exist; tb 20 is fine, overtime, level +500
    c2, _ = spawn(args=("-1", "square"), d=d2)
    st = c2.status()
    assert hstat(c2)["zoom"] == 0 and (st["tb"], st["trig_type"], st["level"], st["auto"]) == (20, 4, 500, 1)


# the sanitizer build

def test_asan_window_zoom_cursors_and_annotations_run_clean(start_asan, monkeypatch):
    """every zoom at the ends and the middle of its range, with annotations, cursors, the compare layer and a reference on the screen: no memory error, no undefined behaviour"""
    monkeypatch.setenv("OTD_INSIGHT", "1")
    c = start_asan("-t", "14", "-1", "square", "-2", "sine")
    assert wait_for(lambda: c.status()["stat"][0]["n"] >= 5, timeout=20)
    assert c.request(0x43, 0x77, struct.pack("<BBBhhhh", 1, 1, 0, -1500, 1500, 90, -90))[0] == 0
    for z in range(6):
        lo, hi = hop(c, 6, 0x7FFF, z)["lo"], hop(c, 5)["hi"]
        for pos in (lo, lo + 1, (lo + hi) // 2, 0, hi - 1, hi):
            r = hop(c, 6, pos, z)
            assert isinstance(r, dict) and r["pos"] == pos
            time.sleep(0.12)
            assert c.screenshot().shape == (480, 800)
    stopped(c)
    for z in (0, 3, 5):
        hop(c, 6, 0, z)
        for _ in range(30):
            c.ui_key(K["HZ-PADD"])
        time.sleep(0.2)
        c.screenshot()
    assert c.config(tb=17) == 0 and c.config(tb=9) == 0, "a time base change rescales the position inside the limits"
    r = hop(c, 5)
    assert r["lo"] <= r["pos"] <= r["hi"]
    assert c.echo() == b"hello"
