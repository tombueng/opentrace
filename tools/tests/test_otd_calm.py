"""The calm display (docs/ui/stable_display.md): cards, key fact and annotations show a value only after a stable phase (STABLE_MS = 3 s), hold it
until the signal really changes, a restless value stays the placeholder "measuring"; STOP / SINGLE measure the record on the screen once; the position knob
moves a stopped record in display space.

Link 0x6e op 27 [27, k] = [0][card text changes u32] "value|unit|sub" of card k (counts a change of a card text while the same measurement stands in
the slot; the first value after the placeholder is one change); op 11 = time accounting (PF_MEAS = records measured). The host runs the calm
clock faster with OTD_CALM_SCALE (the 60 s of the steady test take 12 s)."""
import random
import struct
import time

import numpy as np
import pytest

from test_otd_host import binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_input import Knob, key_reg, pos, start_knob  # noqa: F401
from test_otd_insight import BADGE, dump, enable
from test_otd_ui import _afe_status, _shadow, spawn, wait_for  # noqa: F401  (spawn fixture)
from test_otd_vertical import COL_CH1, kspawn, live

PF_MEAS = 7
GX, GY, GW, GH = 14, 36, 640, 400


def cards(c):
    out = []
    for k in range(6):
        r = c.request(0x43, 0x6e, bytes([27, k]))
        assert r[0] == 0
        out.append(r[5:r.index(0, 5)].decode())
    return out, struct.unpack("<I", r[1:5])[0]


def measured(c, reset=0):
    r = c.request(0x43, 0x6e, bytes([11, reset]))
    return struct.unpack_from("<I", r, 2 + 16 * PF_MEAS + 8)[0]


def settled(t):
    """every card shows a value (not the placeholder, not the not yet drawn empty text)"""
    return all(x != "||" and "measuring" not in x for x in t)


def prims(c):
    d = dump(c)
    return d, [(p["type"], p["key"], p["x"], p["y"], p["w"], p["h"], p["text"]) for p in d["prims"] if p["type"] != BADGE], [(f["kind"], f["ch"], f["value"], f["x0"], f["x1"], f["y"]) for f in d["feats"]]


def turn(c, kb, n):
    """n counts of the position knob; a knob that rested for more than 1 s takes its first code as the rest position (menu.c), so that one is sent first"""
    time.sleep(1.05)
    key_reg(c, kb.codes(1))
    time.sleep(0.05)
    key_reg(c, kb.codes(n))


def grid_rows(fb, col=COL_CH1):
    """mean row and pixel count of the colour inside the grid (RGB565 frame)"""
    reg = fb[GY:GY + GH, GX:GX + GW].astype(int)
    d = ((((reg >> 11) & 31) - (col >> 11)) ** 2 * 64 + (((reg >> 5) & 63) - ((col >> 5) & 63)) ** 2 * 16 + ((reg & 31) - (col & 31)) ** 2 * 64)
    ys, _ = np.nonzero(d < 900)
    return (float(ys.mean()) if len(ys) else None), len(ys)


# 1. the phase of acceptance
def test_placeholder_first_then_the_value_and_it_stays(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60:20", "-2", "square:5000:60:-20"))
    time.sleep(0.8)
    t, _ = cards(c)
    assert all(x in ("-||measuring", "||") for x in t), t                  # nothing is shown before the signal stood still for the phase
    assert c.request(0x43, 0x6e, bytes([25]))[1] == 0, "no key fact yet"
    t = wait_for(lambda: settled(x := cards(c)[0]) and x, timeout=9)
    assert t, "the values never came"
    assert t[0].startswith("10.0") and t[0].endswith("kHz|stable") and t[2].startswith("SINE") and t[3].startswith("5.0") and t[5].startswith("SQUARE"), t
    assert c.request(0x43, 0x6e, bytes([25]))[1] == 2, "the key fact of both channels follows the cards"
    n = cards(c)[1]
    time.sleep(4)
    t2, n2 = cards(c)
    assert t2 == t and n2 == n, "the shown texts stay"


def test_signal_change_is_taken_over_after_the_phase_not_before(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60:20", "-2", "square:5000:60:-20"))
    assert wait_for(lambda: settled(cards(c)[0]), timeout=9)
    old = cards(c)[0]
    assert c.set_src(0, "sine:20000:60:20") == 0
    t0 = time.time()
    time.sleep(1.4)
    assert cards(c)[0] == old, "inside the phase of acceptance nothing changes"
    new = wait_for(lambda: (x := cards(c)[0])[0] != old[0] and x, timeout=10)
    assert new and new[0].startswith("20.0") and new[0].endswith("stable"), new
    assert time.time() - t0 >= 2.5, "the new value is not shown before it stood still for the phase"
    time.sleep(2.5)
    assert cards(c)[0] == new


def test_a_glitch_record_changes_nothing_that_is_shown(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60:20", "-2", "square:5000:60:-20"))
    enable(c)
    assert wait_for(lambda: settled(cards(c)[0]), timeout=9)
    d0 = wait_for(lambda: (x := prims(c)) and x[1] and x[0]["plans"] > 1 and x, timeout=8)
    assert d0, "annotations"
    time.sleep(1.0)
    t0, n0 = cards(c)
    d0, p0, f0 = prims(c)
    for i in range(6):                                                    # a few records of another signal, then the old one again
        assert c.set_src(0, "square:3000:90:0") == 0
        time.sleep(0.04 + 0.03 * (i % 3))
        assert c.set_src(0, "sine:10000:60:20") == 0
        time.sleep(1.1)
    t1, n1 = cards(c)
    d1, p1, f1 = prims(c)
    assert t1 == t0 and n1 == n0, (t0, t1)
    assert p1 == p0 and f1 == f0, "the annotations did not change"
    assert c.request(0x43, 0x6e, bytes([25]))[1] == 2


# 2. restless signal: the placeholder stays
def test_hopping_ch2_stays_the_placeholder_and_never_changes(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60:20", "-2", "square:5000:60:-20"))
    enable(c)
    rnd = random.Random(7)

    # the link is one socket: hop from this thread between the reads instead
    seen = {k: set() for k in range(3, 6)}
    changes0 = None
    t_end = time.time() + 14
    nxt = 0
    while time.time() < t_end:
        if time.time() >= nxt:
            f = rnd.choice([3000, 4500, 7000, 11000, 2200])
            c.set_src(1, f"square:{f}:{rnd.choice([60, 60, 60, 110])}:-20")
            nxt = time.time() + 0.15
        t, n = cards(c)
        for k in range(3, 6):
            seen[k].add(t[k])
        if changes0 is None and settled(t[:1]):
            changes0 = n
        time.sleep(0.05)
    assert seen[3] <= {"-||measuring", "||"} and "-||measuring" in seen[3], f"the frequency card of the hopping channel shows {seen[3]}"
    t, n = cards(c)
    assert "measuring" not in t[0] and t[0].startswith("10.0"), "the steady channel is shown"
    assert n <= 6 + 3, f"{n} changes of card texts"
    d, p, f = prims(c)
    assert not [x for x in f if x[1] == 1 and x[0] in ("period", "frequency")], "no period / frequency annotation of the hopping channel"
    tk = c.request(0x43, 0x6e, bytes([25]))
    assert tk[1] == 1, "the key fact names the steady channel only"


# 3. a steady signal: not a single change in 60 s
def test_steady_signal_60_seconds_of_simulated_time_change_nothing(spawn, monkeypatch):
    monkeypatch.setenv("OTD_CALM_SCALE", "5")
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60:20", "-2", "square:5000:60:-20"))
    enable(c)
    ok = wait_for(lambda: settled(cards(c)[0]) and (x := prims(c)) and len(x[1]) >= 3 and x[0]["plans"] > 2 and x, timeout=12)
    assert ok, "values and annotations after the phase"
    time.sleep(2.5)                                                       # let the last acceptance settle
    # on a slow or heavily loaded machine (instrumented build, parallel tests) a late acceptance still arrives after that: the baseline is taken only
    # when cards and annotations have stood still for 3 s (a wait condition; the 60 s of the real check start from a settled picture)
    quiet_since, last, give_up = time.time(), (cards(c), prims(c)[1]), time.time() + 60
    while time.time() - quiet_since < 3.0 and time.time() < give_up:
        time.sleep(0.25)
        now = (cards(c), prims(c)[1])
        if now != last:
            last, quiet_since = now, time.time()
    t0, n0 = cards(c)
    d0, p0, f0 = prims(c)
    toast0 = c.request(0x43, 0x6e, bytes([25]))
    assert p0
    t_start = time.time()
    samples = 0
    while time.time() - t_start < 12.3:                                   # 12.3 s x 5 = 61.5 s of simulated time
        t, n = cards(c)
        d, p, f = prims(c)
        assert t == t0 and n == n0, f"card texts changed after {time.time() - t_start:.1f} s: {t0} -> {t}"
        assert p == p0, f"annotation primitives changed after {time.time() - t_start:.1f} s"
        assert f == f0, "features changed"
        assert c.request(0x43, 0x6e, bytes([25])) == toast0, "key fact changed"
        samples += 1
        time.sleep(0.25)
    assert samples > 30


# 4. STOP / SINGLE: one complete measurement
def test_stop_measures_the_record_on_the_screen_once(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60:20", "-2", "square:5000:60:-20"))
    time.sleep(0.7)
    assert all(x in ("-||measuring", "||") for x in cards(c)[0])         # still inside the phase of acceptance
    n0 = measured(c, reset=1)
    assert c.config(mode=1) == 0                                          # STOP
    t = wait_for(lambda: settled(cards(c)[0]) and cards(c)[0], timeout=3)
    assert t, "STOP shows the full measurement of the record at once, without a phase of acceptance"
    assert t[0].startswith("10.0") and t[3].startswith("5.0")
    m1 = measured(c)
    assert 1 <= m1 <= 12, f"{m1} records measured while stopping"
    time.sleep(2.0)
    assert measured(c) == m1, "no running window, no re-evaluation per tick"
    # the source changes: the record on the screen does not
    assert c.set_src(0, "sine:33000:60:20") == 0
    time.sleep(1.5)
    assert cards(c)[0] == t
    # RUN: back to the live values after the phase
    assert c.config(mode=0) == 0
    new = wait_for(lambda: (x := cards(c)[0])[0].startswith("33.0") and x, timeout=12)
    assert new, cards(c)[0]


def test_single_gives_one_measurement_and_it_stays(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:60:20", "-2", "square:5000:60:-20"))
    assert wait_for(lambda: settled(cards(c)[0]), timeout=9)
    assert c.set_src(0, "sine:20000:60:20") == 0                          # the live window has not noticed yet when SINGLE comes
    time.sleep(0.3)
    measured(c, reset=1)
    assert c.config(mode=2) == 0                                          # SINGLE
    t = wait_for(lambda: (x := cards(c)[0])[0].startswith("20.0") and x, timeout=3)
    assert t, "the single record is measured completely and shown at once"
    m = measured(c)
    assert 1 <= m <= 3, m
    time.sleep(2.0)
    assert cards(c)[0] == t and measured(c) == m, "the single result stays, nothing is measured again"


# 5. the position knob in STOP
def test_stop_position_knob_moves_the_record_in_display_space(spawn):
    c, kb = start_knob(spawn)
    assert wait_for(lambda: grid_rows(c.screenshot())[1] > 200, timeout=6)
    sl0, pl0 = _shadow(c), pos(c)
    key_reg(c, kb.codes(10))                                              # the same knob while running: the registers that a turn writes through the gate
    assert wait_for(lambda: pos(c) == pl0 + 10, timeout=3)
    time.sleep(0.3)
    live_written = {i for i, (a, b) in enumerate(zip(sl0, _shadow(c))) if a != b}
    assert 0x24 in live_written
    assert c.config(mode=1) == 0
    time.sleep(0.8)
    fb0 = c.screenshot()
    y0, n0 = grid_rows(fb0)
    st0, sh0, p0 = _afe_status(c), _shadow(c), pos(c)
    turn(c, kb, 40)                                                       # 40 counts up = 80 pixel rows
    assert wait_for(lambda: pos(c) == p0 + 40, timeout=3), "the hardware offset follows (through the gated writer)"
    time.sleep(0.8)
    fb1 = c.screenshot()
    y1, n1 = grid_rows(fb1)
    assert (fb0 != fb1).sum() > 2000, "the picture changed"
    assert y0 - y1 == pytest.approx(80, abs=6), f"the trace moved {y0 - y1} rows"
    assert n1 >= n0 * 0.7, "the shifted trace is the same trace"
    st1, sh1 = _afe_status(c), _shadow(c)
    assert st1["fault"] == 0 and st1["refused"] == st0["refused"], st1
    changed = [i for i in range(len(sh0)) if sh0[i] != sh1[i]]
    assert 0x24 in changed and set(changed) <= live_written, f"stopped: {[hex(i) for i in changed]}, running: {[hex(i) for i in sorted(live_written)]} (the gated writer is the same)"
    # the position mark at the left edge follows, the trigger marker too
    def mark_rows(fb, x0, x1, col=COL_CH1):
        reg = fb[GY - 6:GY + GH + 6, x0:x1].astype(int)
        d = ((((reg >> 11) & 31) - (col >> 11)) ** 2 * 64 + (((reg >> 5) & 63) - ((col >> 5) & 63)) ** 2 * 16 + ((reg & 31) - (col & 31)) ** 2 * 64)
        ys, _ = np.nonzero(d < 900)
        return float(ys.mean()) if len(ys) else None
    assert mark_rows(fb0, 0, 8) - mark_rows(fb1, 0, 8) == pytest.approx(80, abs=4), "position mark"
    assert mark_rows(fb0, GX + GW + 2, GX + GW + 16) - mark_rows(fb1, GX + GW + 2, GX + GW + 16) == pytest.approx(80, abs=4), "trigger marker"
    # and back: the record returns, the samples were never touched
    turn(c, kb, -40)
    assert wait_for(lambda: pos(c) == p0, timeout=3)
    time.sleep(0.8)
    y2, _ = grid_rows(c.screenshot())
    assert y2 == pytest.approx(y0, abs=2)
    # RUN: the live trace carries its own position (nothing is shifted twice)
    turn(c, kb, 30)
    assert wait_for(lambda: pos(c) == p0 + 30, timeout=3)
    time.sleep(0.5)
    ys, _ = grid_rows(c.screenshot())
    assert c.config(mode=0) == 0
    time.sleep(1.0)
    yr, nr = grid_rows(c.screenshot())
    assert nr > 100 and yr == pytest.approx(ys, abs=8), f"stopped {ys}, running again {yr}"
