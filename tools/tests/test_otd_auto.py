"""AUTO mode, persistence layers, COMPARE, the KEY FACT toast of both channels, the notice in the carousel (docs/ui/auto_mode.md).
Link 0x6e op 24 = AUTO state ([24, 0xFF] asks, [24, n] sets like presses would), op 25 = toast text, op 26 = notice text; the LED log of the simulated FPGA
(OTD_LED=1) shows what the AUTOSET LED does. Same host build as test_otd_host.py."""
import struct
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from test_otd_host import ASSETS, OTD_DIR, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_insight import dump, enable
from test_otd_keys2 import press
from test_otd_paint import SCREEN, TW, quiet, shot, tw
from test_otd_ui import AMBER, _afe_status, _shadow, count, spawn, wait_for  # noqa: F401  (spawn fixture)
from test_otd_vertical import kspawn, live, vstat

NOTICE_OFF = "AUTO off (you took over)"
BG = None


def auto(c, level=0xFF):
    r = c.request(0x43, 0x6e, bytes([24, level]))
    assert r[0] == 0 and len(r) == 10
    return {"level": r[1], "presses": r[2], "touches": struct.unpack("<I", r[3:7])[0], "led": r[7], "autoset": r[8], "detect": r[9]}


def say(c):
    r = c.request(0x43, 0x6e, bytes([26]))
    return r[1:r.index(0, 1)].decode()


def toast(c):
    r = c.request(0x43, 0x6e, bytes([25]))
    n = r[1]
    t, l1, l2 = (x.decode() for x in r[2:].split(b"\0")[:3])
    return {"n": n, "title": t, "l1": l1, "l2": l2}


def key(c, name):
    assert c.ui_key(K[name]) == 0


def hand_off(c, level):
    """AUTO on at `level` without the autoset / DETECT runs getting in the way of the check"""
    a = auto(c, level)
    assert a["level"] == level
    return a


def keyreg(c, name):
    press(c, name)
    time.sleep(0.15)


# 1. the state machine
def test_presses_step_through_the_levels_and_the_fourth_ends_auto(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60:20", "-2", "sine:10000:60:20"))
    a = auto(c)
    assert a["level"] == 0 and a["led"] == 0 and a["touches"] == 0, "the scope starts with AUTO off"
    seen = []
    for _ in range(3):
        key(c, "CT-AUTOSET")
        seen.append(auto(c))
    assert [s["level"] for s in seen] == [1, 2, 3]
    assert [s["presses"] for s in seen] == [1, 2, 3], "the presses are counted inside the 3 s window"
    assert seen[0]["autoset"] == 0, "the first press only keeps the traces apart: no autoset yet"
    assert seen[1]["autoset"] == 1, "the second press runs the classic autoset once"
    assert all(s["led"] == 1 for s in seen[:1])
    key(c, "CT-AUTOSET")
    a = auto(c)
    assert a["level"] == 0 and a["autoset"] == 0 and a["detect"] != 1 and a["led"] == 0, "the fourth press ends AUTO and what it started"
    assert say(c) == "AUTO off"


def test_a_press_after_the_window_still_steps_and_restarts_the_count(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60:20"))
    key(c, "CT-AUTOSET")
    assert auto(c)["presses"] == 1
    time.sleep(3.3)
    key(c, "CT-AUTOSET")
    a = auto(c)
    assert a["level"] == 2 and a["presses"] == 1, "later than 3 s: the count starts again, the level still steps"


def test_level_two_runs_the_classic_autoset_and_keeps_auto_on(spawn):
    c, _ = spawn(args=("-t", "20", "-1", "sine:10000:60:20"))
    key(c, "CT-AUTOSET"); key(c, "CT-AUTOSET")
    st = wait_for(lambda: (s := c.status())["autoset"] == 0 and s, timeout=15)
    assert st and st["tb"] == 12, "10 kHz: 20 us per division, like the autoset key before"
    assert auto(c)["level"] == 2, "the autoset is part of AUTO; AUTO stays on"


def test_level_three_starts_detect_after_the_autoset(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60:20"))
    for _ in range(3):
        key(c, "CT-AUTOSET")
    assert wait_for(lambda: auto(c)["detect"] != 0, timeout=20), "DETECT started by level 3"
    assert auto(c)["level"] == 3


def test_auto_follows_a_big_change_of_the_signal_at_level_two_and_not_at_level_zero(spawn):
    c, _ = spawn(args=("-t", "20", "-1", "sine:10000:60:20", "-2", "dc:0"))
    key(c, "CT-AUTOSET"); key(c, "CT-AUTOSET")
    assert wait_for(lambda: c.status()["autoset"] == 0 and c.status()["tb"] == 12, timeout=15)
    time.sleep(8)                                                            # the frame is taken; let the follow logic see the stable values
    c.set_src(0, "sine:100000:60:20")                                        # ten times the frequency: a big, lasting change
    assert wait_for(lambda: c.status()["tb"] in (9, 10, 11), timeout=40), "AUTO frames the new signal again"
    assert auto(c)["level"] == 2


def test_without_auto_a_changed_signal_is_left_alone(spawn):
    c, _ = spawn(args=("-t", "12", "-1", "sine:10000:60:20", "-2", "dc:0"))
    time.sleep(2)
    c.set_src(0, "sine:100000:60:20")
    time.sleep(9)
    assert c.status()["tb"] == 12 and c.status()["autoset"] == 0, "nothing helps on its own while AUTO is off"


def test_the_level_is_not_saved(spawn, tmp_path):
    c, d = spawn(args=("-t", "14", "-1", "sine"))
    key(c, "CT-AUTOSET")
    assert auto(c)["level"] == 1
    c.request(0x43, 0x7e)
    time.sleep(1)
    if (d / "settings.cfg").exists():
        assert b"auto" not in (d / "settings.cfg").read_bytes()
    c2, _ = spawn(args=("-t", "14", "-1", "sine"), d=d)
    assert auto(c2)["level"] == 0, "hand control is the default at every start"


# 2. a hand on any control ends AUTO
ACTIONS = {
    "ch1 position up": lambda c: key(c, "VT-CH1-PADD"),
    "ch2 position down": lambda c: key(c, "VT-CH2-PSUB"),
    "ch1 position zero": lambda c: key(c, "VT-CH1-PZERO"),
    "ch1 volts per division": lambda c: key(c, "VT-CH1-VBADD"),
    "ch2 volts per division": lambda c: key(c, "VT-CH2-VBSUB"),
    "time base slower": lambda c: key(c, "HZ-TBADD"),
    "time base faster": lambda c: key(c, "HZ-TBSUB"),
    "trigger level up": lambda c: key(c, "TG-PADD"),
    "trigger level down": lambda c: key(c, "TG-PSUB"),
    "trigger level zero": lambda c: key(c, "TG-PZERO"),
    "trigger level half": lambda c: key(c, "TG-PHALF"),
    "trigger menu entry": lambda c: (key(c, "TG-MENU"), press(c, "FN-1")),
    "trigger type page entry": lambda c: (key(c, "TG-MENU"), key(c, "TG-MENU"), press(c, "FN-1")),
    "time base menu entry": lambda c: (key(c, "HZ-MENU"), press(c, "FN-1")),
    "cursor on": lambda c: (key(c, "MENU-CURSOR"), press(c, "FN-1")),
    "channel menu: probe": lambda c: (key(c, "VT-CH1-MENU"), press(c, "FN-3")),
    "channel menu: invert": lambda c: (key(c, "VT-CH2-MENU"), press(c, "FN-4")),
}


@pytest.mark.parametrize("name", sorted(ACTIONS))
def test_every_manual_change_ends_auto_within_a_tick_and_says_so_once(spawn, name):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("sine:10000:30", "sine:10000:30"))
    assert live(c)
    level = 1 + sorted(ACTIONS).index(name) % 3
    hand_off(c, level)
    t0 = time.time()
    ACTIONS[name](c)
    assert wait_for(lambda: auto(c)["level"] == 0, timeout=1.0, step=0.01), f"{name}: AUTO is still on"
    a = auto(c)
    assert a["touches"] == 1 and a["led"] == 0 and a["autoset"] == 0 and a["detect"] != 1, a
    assert say(c) == NOTICE_OFF, say(c)
    notice = "elsewhere"
    c.request(0x43, 0x6e, bytes([19]) + notice.encode() + b"\0")
    ACTIONS[name](c)
    assert say(c) == notice and auto(c)["touches"] == 1, "the notice comes once, not with every turn"
    assert time.time() - t0 < 8


def test_a_knob_through_the_key_register_ends_auto_too(spawn):
    from test_otd_input import Knob, key_reg                                # the quadrature codes of the CH1 position knob
    c, _ = kspawn(spawn, extra=("-K", "5,5"))
    assert live(c)
    kb = Knob()
    key_reg(c, kb.codes(1))
    time.sleep(0.2)
    hand_off(c, 1)
    key_reg(c, kb.codes(4))
    assert wait_for(lambda: auto(c)["level"] == 0, timeout=1.0, step=0.01)
    assert say(c) == NOTICE_OFF and auto(c)["touches"] == 1


def test_a_touch_stops_a_running_autoset_and_detect_so_nothing_runs_on_against_the_hand(spawn):
    c, _ = spawn(args=("-t", "20", "-1", "sine:10000:60:20"))
    key(c, "CT-AUTOSET"); key(c, "CT-AUTOSET"); key(c, "CT-AUTOSET")
    assert auto(c)["autoset"] == 1 or auto(c)["detect"] == 1
    key(c, "HZ-TBADD")                                                       # the hand takes the time base
    time.sleep(0.2)
    tb = c.status()["tb"]
    time.sleep(3)
    a = auto(c)
    assert a["level"] == 0 and a["autoset"] == 0 and a["detect"] != 1
    assert c.status()["tb"] == tb, "the time base stays where the hand put it"


@pytest.mark.parametrize("what", ["menu browse", "colour scheme", "v0 walk", "menu page"])
def test_browsing_a_menu_the_colour_scheme_and_v0_do_not_count_as_a_hand_on_the_scope(spawn, what):
    c, _ = spawn(args=("-t", "14", "-1", "sine", "-2", "square"))
    hand_off(c, 1)
    if what == "menu browse":
        key(c, "MENU-DISPLAY")
        press(c, "FN-3"); press(c, "FN-4")                                  # rows of the Display page: cards, popups (no trigger, range or cursor)
        press(c, "FN-0")
    elif what == "colour scheme":
        base = shot(c)
        assert c.request(0x43, 0x6e, bytes([16, 1, 4, 12])) == b"\x00"                      # menu_probe: UTILITY page, entry 12 (COLOUR SCHEME), value mode
        key(c, "FN-MRIGHT")
        time.sleep(0.5)
        assert (shot(c) != base).sum() > 1000, "the scheme changed"
    elif what == "v0 walk":
        key(c, "MENU-UTILITY")
        for _ in range(5):
            key(c, "FN-MRIGHT")
        for _ in range(2):
            key(c, "FN-MLEFT")
    else:
        for k in ("MENU-ACQUIRE", "MENU-DISPLAY", "MENU-UTILITY", "MENU-MEASURE", "VT-MATH-MENU"):
            key(c, k)
    time.sleep(0.4)
    a = auto(c)
    assert a["level"] == 1 and a["touches"] == 0, (what, a)


# 3. separation only with AUTO; the analog stage is not written
def test_without_auto_annotations_only_describe_and_never_move_a_trace(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine", "-2", "square"))
    enable(c, 2)                                                             # annotations on (Full), tips and badges on
    d = wait_for(lambda: (dd := dump(c)) and any(p["type"] == 0 for p in dd["prims"]) and dd, timeout=12)       # the features come after the calm phase of 3 s
    assert d, "the annotations still describe the signal (bubbles)"
    time.sleep(1.0)
    d = dump(c)
    assert d["sep"] == 0 and d["xf"][0][0] == 0 and d["xf"][1][0] == 0, "no AUTO: nothing is moved"


def test_layout_separates_and_a_touch_gives_the_traces_back_at_once(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("sine:10000:60", "sine:10000:60"))
    assert live(c)
    enable(c, 1)
    time.sleep(1.0)
    assert dump(c)["sep"] == 0
    key(c, "CT-AUTOSET")                                                     # AUTO 1 LAYOUT
    d = wait_for(lambda: (dd := dump(c)) and dd["sep"] and dd["xf"][0][0] and dd["xf"][1][0] and dd, timeout=5)
    assert d, "the channels are held apart"
    assert d["xf"][0][2] < 0 < d["xf"][1][2], "CH1 up, CH2 down"
    key(c, "VT-CH1-PADD")                                                    # a hand on the position
    assert wait_for(lambda: (dd := dump(c)) and dd["sep"] == 0 and dd["xf"][0][0] == 0 and dd["xf"][1][0] == 0 and dd, timeout=1.0, step=0.01), "released within a tick"
    time.sleep(1.5)
    assert dump(c)["sep"] == 0, "and it stays released: no fight with the hand"
    assert auto(c)["level"] == 0


def test_the_status_bar_shows_the_level(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    time.sleep(0.6)
    region = (slice(8, 30), (545, 600))
    off = count(c.screenshot(), AMBER, *region[:1], region[1])
    key(c, "CT-AUTOSET")
    time.sleep(0.6)
    on = count(c.screenshot(), AMBER, *region[:1], region[1])
    assert off == 0 and on > 8, ("AUTO n/3 in the status bar", off, on)
    key(c, "VT-CH1-PADD")
    time.sleep(0.6)
    assert count(c.screenshot(), AMBER, *region[:1], region[1]) == 0, "gone with AUTO"


def test_auto_never_writes_the_analog_stage(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("sine:10000:60:20", "sine:10000:60:20"))
    assert live(c)
    regs = (0x1C, 0x20, 0x21, 0x24, 0x25, 0x40)
    sh0 = [_shadow(c)[r] for r in regs]
    w0, st0 = _afe_status(c)["writes"], vstat(c)
    for _ in range(3):
        key(c, "CT-AUTOSET")
    assert wait_for(lambda: auto(c)["autoset"] == 0 and auto(c)["detect"] != 1, timeout=60, step=0.3), "autoset and DETECT finished"
    time.sleep(1)
    key(c, "CT-AUTOSET")
    assert [_shadow(c)[r] for r in regs] == sh0, "the registers of the analog stage are as they were"
    assert _afe_status(c)["writes"] == w0, "no write of the analog writer"
    assert vstat(c) == st0, "range and position are untouched"


# 4. the AUTOSET LED
def led_rows(d):
    f = d / "led.log"
    return [tuple(int(x) for x in ln.split()) for ln in f.read_text().splitlines()] if f.exists() else []


def bit2(rows, t_from=0):
    out, last = [], None
    for t, m in rows:
        b = (m >> 1) & 1
        if b != last and t >= t_from:
            out.append((t, b))
        last = b
    return out


def test_the_led_shows_the_level_and_goes_dark_with_a_touch(spawn, monkeypatch):
    monkeypatch.setenv("OTD_LED", "1")
    c, d = spawn(files={"settings.cfg": "ledlevel=1\n"}, args=("-t", "14", "-1", "sine:10000:60:20"))
    time.sleep(2.4)                                                          # the boot animation is over
    assert not led_rows(d) or (led_rows(d)[-1][1] >> 1) & 1 == 0, "AUTO off: the AUTOSET LED is dark"
    t_press = led_rows(d)[-1][0] if led_rows(d) else 0
    key(c, "CT-AUTOSET")
    time.sleep(2.5)
    r1 = [(t, m) for t, m in led_rows(d) if t > t_press]
    assert r1 and (r1[-1][1] >> 1) & 1 == 1, "level 1: steady on"
    assert all((m >> 1) & 1 for t, m in r1), "no blink at level 1"
    c.request(0x43, 0x6e, bytes([24, 2]))
    t_mark = led_rows(d)[-1][0]
    time.sleep(6.3)
    ev = [x for x in bit2(led_rows(d), t_mark) if x[0] > t_mark]
    offs = [(a[0], b[0] - a[0]) for a, b in zip(ev, ev[1:]) if a[1] == 0 and b[1] == 1]
    assert len(offs) >= 2, ev
    assert all(200 <= dt <= 340 for _, dt in offs), f"short blinks of 250 ms (the host loop polls every few ms): {offs}"
    gaps = [b[0] - a[0] for a, b in zip(offs, offs[1:])]
    assert all(1800 <= g <= 2200 for g in gaps), f"one blink every 2 s: {gaps}"
    c.request(0x43, 0x6e, bytes([24, 3]))
    t_mark = led_rows(d)[-1][0]
    time.sleep(6.3)
    ev = [x for x in bit2(led_rows(d), t_mark) if x[0] > t_mark]
    offs3 = [(a[0], b[0] - a[0]) for a, b in zip(ev, ev[1:]) if a[1] == 0 and b[1] == 1]
    assert len(offs3) >= 5 and all(200 <= dt <= 340 for _, dt in offs3), offs3
    assert len(offs3) >= len(offs) + 2, "two blinks per 2 s against one"
    key(c, "VT-CH1-PADD")                                                    # a hand on the position knob
    time.sleep(0.2)
    assert (led_rows(d)[-1][1] >> 1) & 1 == 0, "the LED is dark within 200 ms of the touch"
    assert auto(c)["level"] == 0


def test_the_led_steps_never_below_250_ms(spawn, monkeypatch):
    monkeypatch.setenv("OTD_LED", "1")
    c, d = spawn(files={"settings.cfg": "ledlevel=1\n"}, args=("-t", "14", "-1", "sine"))
    time.sleep(2.4)
    key(c, "CT-AUTOSET"); key(c, "CT-AUTOSET"); key(c, "CT-AUTOSET")
    time.sleep(4.5)
    ev = bit2(led_rows(d), led_rows(d)[0][0] + 2300)
    gaps = [b[0] - a[0] for a, b in zip(ev, ev[1:])]
    assert gaps and min(gaps) >= 200, gaps


# 5. persistence layers do not keep an earlier position
def rgb565(r, g, b):
    return (r >> 3) << 11 | (g >> 2) << 5 | (b >> 3)


def blend(d, col, a):
    """the blend of ui.c (five alpha bits) on RGB565 pixels"""
    a5 = min((a + 4) >> 3, 32)
    d = d.astype(np.int64)
    dd = (d | (d << 16)) & 0x07E0F81F
    cc = (col | (col << 16)) & 0x07E0F81F
    r = (dd + (((cc - dd) * a5) >> 5)) & 0x07E0F81F
    return ((r | (r >> 16)) & 0xFFFF).astype(np.uint16)


CH1, CH2 = rgb565(0xFF, 0xD4, 0x3B), rgb565(0x22, 0xD3, 0xEE)


def bg_image():
    return np.fromfile(ASSETS / "bg.raw", dtype="<u2").reshape(480, 800)


def grid_only(m):
    m = m.copy()
    m[:36] = 0; m[436:] = 0; m[:, :14] = 0; m[:, 654:] = 0
    return m


def pixels_of(fb, col, alphas):
    bg = bg_image()
    fb = np.asarray(fb)
    r = np.zeros(fb.shape, bool)
    for al in alphas:
        r |= fb == blend(bg, col, al)
    return grid_only(r & (fb != bg))


def test_moving_a_trace_drops_the_persistence_layers_instead_of_keeping_the_old_place(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("sine:100:20", "sine:100:0"))
    c.config(tb=22)                                                          # one record per second: the layers live for seconds
    assert live(c)
    time.sleep(5)
    assert pixels_of(c.screenshot(), CH1, (110, 55)).sum() == 0, "a steady signal at one place: the layers lie under the newest trace"
    for _ in range(80):
        key(c, "VT-CH1-PADD")                                                # 80 counts = 160 px
    worst, moved = 0, 0
    t0 = time.time()
    while time.time() - t0 < 4.5:
        fb = c.screenshot()
        worst = max(worst, int(pixels_of(fb, CH1, (110, 55)).sum()))
        moved = int(pixels_of(fb, CH1, (255,)).sum())
        time.sleep(0.2)
    assert moved > 300, "the trace did reach its new place during the test"
    assert worst == 0, f"{worst} dimmed pixels of earlier pictures at the old place"


def test_persistence_still_works_when_nothing_moves(spawn):
    """positive control of the check above: the layers are not dropped for no reason (a change of the signal alone does not touch them)"""
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("sine:100:20", "sine:100:0"), files={"settings.cfg": "persist=3\n"})
    c.config(tb=22)
    assert live(c)
    time.sleep(3)
    c.set_src(0, "sine:100:50")
    worst = 0
    t0 = time.time()
    while time.time() - t0 < 4:
        worst = max(worst, int(pixels_of(c.screenshot(), CH1, (110, 55)).sum()))
        time.sleep(0.2)
    assert worst > 200, "the afterglow of the earlier records is there"


# 6. COMPARE
def cfg_words(d):
    try:
        return (d / "settings.cfg").read_text().split()
    except OSError:
        return []


def probe(c, pg, e):
    r = c.request(0x43, 0x6e, bytes([16, 0, pg, e]))
    assert r[0] == 0
    body = r[5:]
    label, value = body.split(b"\0")[:2]
    return r[1], label.decode(), value.decode()


def test_compare_is_a_menu_entry_default_off_and_saved(spawn, monkeypatch):
    monkeypatch.setenv("OTD_SETTINGS_MS", "20")
    c, d = spawn(args=("-t", "14", "-1", "sine"))
    ex, label, value = probe(c, 2, 9)
    assert (ex, label, value) == (1, "COMPARE", "Off")
    for want, saved in (("Faint", "compare=1"), ("Strong", "compare=2"), ("Off", "compare=0")):
        assert c.request(0x43, 0x6e, bytes([16, 1, 2, 9])) == b"\x00"       # the page, the entry, value mode
        key(c, "FN-MRIGHT")
        assert probe(c, 2, 9)[2] == want
        assert wait_for(lambda: saved in cfg_words(d), timeout=5), cfg_words(d)


def test_compare_loads_from_the_settings_and_toast_channel_too(spawn):
    c, _ = spawn(files={"settings.cfg": "compare=2\ntoastch=2\n"}, args=("-t", "14", "-1", "sine"))
    assert probe(c, 2, 9)[2] == "Strong" and probe(c, 10, 7) == (1, "TOAST CH", "CH2")


def ghost_rows(fb, col, alpha=64):
    m = pixels_of(fb, col, (alpha,))
    ys = np.nonzero(m.sum(axis=1))[0]
    return m, ys


def test_compare_draws_the_other_channel_faintly_at_this_baseline_and_rebuilds_with_the_knob(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"), src=("sine:10000:20", "square:10000:30"),
                  files={"settings.cfg": "compare=1\npersist=1\n"})
    assert live(c)
    for _ in range(60):
        key(c, "VT-CH2-PSUB")                                                # CH2 60 counts (120 px) lower: the two baselines differ
    time.sleep(1.2)
    fb = c.screenshot()
    m2, ys2 = ghost_rows(fb, CH2)                                            # CH2 at the baseline of CH1
    m1, ys1 = ghost_rows(fb, CH1)                                            # CH1 at the baseline of CH2
    assert m2.sum() > 150 and m1.sum() > 150, ("both ghosts are there", m2.sum(), m1.sum())
    base1, base2 = 36 + 200, 36 + 200 + 120
    assert abs(int(np.median(np.nonzero(m2)[0])) - base1) < 50, "CH2 hangs on the baseline of CH1"
    assert abs(int(np.median(np.nonzero(m1)[0])) - base2) < 50, "CH1 hangs on the baseline of CH2"
    # the position knob of CH1 up: the ghost of CH2 follows CH1's baseline, nothing stays at the old place
    old_lo, old_hi = int(ys2.min()), int(ys2.max())
    for _ in range(60):
        key(c, "VT-CH1-PADD")                                                # 60 counts = 120 px up
    time.sleep(1.0)
    fb2 = c.screenshot()
    n2, ys2n = ghost_rows(fb2, CH2)
    assert n2.sum() > 150, "the ghost is rebuilt"
    assert int(np.median(ys2n)) < int(np.median(ys2)) - 80, ("it moved up with the baseline", np.median(ys2), np.median(ys2n))
    new_lo, new_hi = int(ys2n.min()), int(ys2n.max())
    old_only = [y for y in range(old_lo, old_hi + 1) if not new_lo <= y <= new_hi]
    assert old_only, "sanity: the old and the new ghost are apart"
    assert sum(int(n2[y].sum()) for y in old_only) == 0, "no ghost pixel at the old place"


def test_compare_off_draws_nothing_extra(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:20", "-2", "square:10000:30"))
    time.sleep(1.0)
    fb = c.screenshot()
    assert pixels_of(fb, CH1, (64,)).sum() == 0 and pixels_of(fb, CH2, (64,)).sum() == 0


def test_compare_does_not_flicker_and_stays_out_of_the_menu(spawn):
    c, _ = spawn(files={"settings.cfg": "compare=1\nmenurows=5\n"}, args=("-t", "14", "-1", "sine:10000:20", "-2", "square:10000:30"))
    quiet(c)
    time.sleep(0.8)
    tw(c, SCREEN, 1)
    time.sleep(2.0)
    n_on = tw(c, (14, 36, 640, 400))
    key(c, "MENU-CURSOR")
    time.sleep(0.8)
    mr = (668 - 134, 34, 800 - 668 + 134, 444)
    tw(c, SCREEN, 1)
    time.sleep(2.0)
    assert tw(c, mr) == 0, "the compare layers never write into the menu"
    assert n_on == 0, f"transient writes in the grid with COMPARE on: {n_on}"


# 7. the key fact toast
def test_the_toast_names_the_channel_with_the_signal(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "dc:0", "-2", "sine:10000:60"))
    t = wait_for(lambda: (x := toast(c))["n"] > 0 and x, timeout=15)
    assert t and t["title"] == "KEY FACT · CH2", t
    assert "10" in t["l1"] and "kHz" in t["l1"] and "sine" in t["l1"]


def test_the_toast_follows_ch1_when_only_ch1_has_a_signal(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60", "-2", "dc:0"))
    t = wait_for(lambda: (x := toast(c))["n"] > 0 and x, timeout=15)
    assert t and t["title"] == "KEY FACT · CH1", t


def test_the_toast_shows_both_channels_when_both_have_a_signal(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60", "-2", "square:5000:40"))
    t = wait_for(lambda: (x := toast(c))["n"] == 2 and x, timeout=15)
    assert t and t["title"] == "KEY FACT · CH1 + CH2", t
    assert t["l1"].startswith("CH1 ") and t["l2"].startswith("CH2 ") and "square" in t["l2"] and "sine" in t["l1"], t


@pytest.mark.parametrize("setting,title", [(1, "KEY FACT · CH1"), (2, "KEY FACT · CH2")])
def test_toast_channel_setting_picks_the_channel(spawn, setting, title):
    c, _ = spawn(files={"settings.cfg": f"toastch={setting}\n"}, args=("-t", "14", "-1", "sine:10000:60", "-2", "square:5000:40"))
    t = wait_for(lambda: (x := toast(c))["n"] > 0 and x, timeout=15)
    assert t and t["title"] == title and t["n"] == 1, t


def test_toast_channel_entry_cycles_and_is_saved(spawn, monkeypatch):
    monkeypatch.setenv("OTD_SETTINGS_MS", "20")
    c, d = spawn(args=("-t", "14", "-1", "sine:10000:60", "-2", "square:5000:40"))
    assert probe(c, 10, 7)[2] == "Auto"
    assert wait_for(lambda: toast(c)["n"] == 2, timeout=15)
    assert c.request(0x43, 0x6e, bytes([16, 1, 10, 7])) == b"\x00"
    key(c, "FN-MRIGHT")
    assert probe(c, 10, 7)[2] == "CH1"
    assert wait_for(lambda: toast(c)["title"] == "KEY FACT · CH1", timeout=5)
    assert wait_for(lambda: "toastch=1" in cfg_words(d), timeout=5), cfg_words(d)


# 8. the notice in the carousel
CAR = (392, 34, 408, 444)
NOTE = (22, 406, 320, 22)


def region(fb, rect):
    x, y, w, h = rect
    return np.asarray(fb)[y:y + h, x:x + w]


def test_a_notice_without_room_left_of_the_knob_menu_shows_in_the_carousel(spawn, monkeypatch):
    monkeypatch.setenv("OTD_NOTE_ROOM", "40")                                # test hook: the knob menu leaves 40 px left of it
    c, _ = spawn(args=("-t", "14", "-1", "dc:0", "-2", "dc:0"))
    quiet(c)
    press(c, "FN-MZERO")
    assert wait_for(lambda: c.status()["menu_page"] == 22)
    time.sleep(0.8)
    before = np.asarray(c.screenshot()).copy()
    c.request(0x43, 0x6e, bytes([19]) + b"no way back: turn right\0")
    time.sleep(0.6)
    after = np.asarray(c.screenshot()).copy()
    assert (region(before, CAR) != region(after, CAR)).sum() > 200, "the notice is a line in the carousel"
    assert (region(before, NOTE) == region(after, NOTE)).all(), "and not at the left, where it has no room"
    time.sleep(3.6)                                                          # the notice runs out: the carousel is as before
    gone = np.asarray(c.screenshot()).copy()
    assert (region(before, CAR) == region(gone, CAR)).all()


def test_a_notice_with_room_stays_left_of_the_knob_menu(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "dc:0", "-2", "dc:0"))
    quiet(c)
    press(c, "FN-MZERO")
    assert wait_for(lambda: c.status()["menu_page"] == 22)
    time.sleep(0.8)
    before = np.asarray(c.screenshot()).copy()
    c.request(0x43, 0x6e, bytes([19]) + b"no way back: turn right\0")
    time.sleep(0.6)
    after = np.asarray(c.screenshot()).copy()
    assert (region(before, CAR) == region(after, CAR)).all(), "the carousel is left alone"
    assert (region(before, NOTE) != region(after, NOTE)).sum() > 100


def test_a_long_notice_over_a_menu_with_many_columns_is_cut_to_the_room_not_dropped(spawn):
    c, _ = spawn(files={"settings.cfg": "menurows=3\n"}, args=("-t", "14", "-1", "dc:0", "-2", "dc:0"))
    quiet(c)
    key(c, "MENU-ACQUIRE")
    time.sleep(0.8)
    assert c.request(0x43, 0x6e, bytes([20]))[1] == 4, "four columns: the menu starts at x = 266"
    before = np.asarray(c.screenshot()).copy()
    c.request(0x43, 0x6e, bytes([19]) + b"a long notice that needs more than the room\0")
    time.sleep(0.6)
    after = np.asarray(c.screenshot()).copy()
    assert (region(before, (22, 406, 244, 22)) != region(after, (22, 406, 244, 22))).sum() > 100, "shown, cut to the room"
    assert (region(before, (266, 406, 100, 22)) == region(after, (266, 406, 100, 22))).all(), "never over the menu"
