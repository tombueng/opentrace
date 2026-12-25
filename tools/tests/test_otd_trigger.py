"""Pulse / overtime trigger of otd (docs/trigger_types.md, docs/otd.md): register image of CONFIG, simulated trigger unit,
menu page 'Trigger type', trigger card, CONFIG payload compatibility, and the Python side (tbtrig, opentrace)."""
import struct
import time

import numpy as np
import pytest

import tbtrig
from hantek import KEY_INDEX as K
from test_otd_host import Client, binary, pytestmark, start  # noqa: F401  (fixtures)
from test_otd_ui import save_png, spawn, wait_for  # noqa: F401  (fixtures)

CENTER = 2022
TB = 13                                                   # 200 ns per sample, like the measurement on the device
PER = tbtrig.sample_period_ns(TB)
WHEN = {"=": 0, "!=": 1, ">": 2, "<": 3}
COND = {"=": 0x00, "!=": 0x20, ">": 0x40, "<": 0x60}


def expect_time_regs(ns):
    t = ns // 10
    lo, hi = t * 95 // 100, t * 105 // 100
    return {0x04: t & 0xFFFF, 0x05: t >> 16, 0x08: lo & 0xFFFF, 0x09: lo >> 16, 0x06: hi & 0xFFFF, 0x07: hi >> 16}


def pulse_widths(x, level=0):                # level 0 for the symmetric simulator signals
    """[(first sample, width in us, level)] of all complete runs; plain threshold of the record"""
    b = (x.astype(int) > level).astype(int)
    idx = np.flatnonzero(np.diff(b)) + 1
    return [(int(a), (e - a) * PER / 1000, int(b[a])) for a, e in zip(idx[:-1], idx[1:])]


def width_at_trigger(x, level=0):
    """width in us of the pulse that ends at the trigger point (index 2022), and its level"""
    best = None
    for a, w, lv in pulse_widths(x, level):
        d = abs(a + round(w * 1000 / PER) - CENTER)
        if d <= 2 and (best is None or d < best[0]):             # the run ending closest to the trigger point: at the start of the ramp a low pulse of only
            best = (d, w, lv)                                    # 2 samples (0.4 us) follows a high run that ends 2 samples earlier, and that one must not win
    return (best[1], best[2]) if best else (None, None)


def acq_triggered(c, n=3, timeout=3000):
    out = []
    for _ in range(n):
        info, c1, _ = c.acquire(timeout_ms=timeout)
        assert info["ok"]
        if info["status"] & 0x40:
            out.append(c1)
    return out


# register image

@pytest.mark.parametrize("neg", [0, 1])
@pytest.mark.parametrize("when", [">", "<", "=", "!="])
def test_pulse_config_writes_the_measured_register_sequence(start, when, neg):
    c = start("-t", str(TB))
    assert c.config(tb=TB, slope=0, level=0, sens=0x5500, auto=1, mode=1, trig=1, neg=neg, when=WHEN[when], time_ns=40000) == 0
    sh = c.shadow()
    assert sh[0x01] == 0x0204
    assert sh[0x00] == 0x8000 | 1 | neg << 4 | COND[when]
    for reg, val in expect_time_regs(40000).items():
        assert sh[reg] == val, hex(reg)
    assert (sh[0x04], sh[0x08], sh[0x06]) == (4000, 3800, 4200)
    st = c.status()
    assert (st["trig_type"], st["pulse_neg"], st["pulse_when"], st["pulse_time_ns"]) == (1, neg, WHEN[when], 40000)
    assert st["tb"] == TB and st["level"] == 0


def test_overtime_config_registers_and_32_bit_time(start):
    c = start("-t", str(TB))
    assert c.config(tb=TB, level=0, auto=1, mode=1, trig=4, neg=1, when=2, time_ns=3_000_000_000) == 0
    sh = c.shadow()
    assert sh[0x01] == 0x0202 and sh[0x00] == 0x8000 | 4 | 1 << 4            # condition bits cleared
    t = 300_000_000
    assert (sh[0x05] << 16 | sh[0x04]) == t
    assert (sh[0x07] << 16 | sh[0x06]) == t * 105 // 100 and (sh[0x09] << 16 | sh[0x08]) == t * 95 // 100


def test_back_to_edge_restores_registers_and_matches_tbtrig(start):
    c = start("-t", str(TB))
    assert c.config(tb=TB, slope=0, level=0, auto=1, mode=1) == 0
    edge = c.shadow()
    assert edge[0x01] == 0x0200 and edge[0x00] == 0x8000
    assert c.config(trig=1, neg=1, when=3, time_ns=1000) == 0
    assert c.shadow()[0x00] != edge[0x00]
    assert c.config(trig=0) == 0
    back = c.shadow()
    assert back[0x01] == 0x0200 and back[0x00] == 0x8000
    assert back[0x02:0x04] == edge[0x02:0x04] and back[0x13:0x16] == edge[0x13:0x16]
    assert c.config(slope=1, trig=0) == 0
    assert c.shadow()[0x00] == 0x8000 | 1 << 3
    # pulse -> overtime -> pulse: no stale type or condition bits
    assert c.config(trig=1, neg=0, when=3, time_ns=1000) == 0
    assert c.config(trig=4) == 0
    sh = c.shadow()
    assert sh[0x01] == 0x0202 and sh[0x00] == 0x8004
    assert c.config(trig=1) == 0
    sh = c.shadow()
    assert sh[0x01] == 0x0204 and sh[0x00] == 0x8001 | 0x60
    st = c.status()
    assert st["trig_type"] == 1 and st["pulse_when"] == 3 and st["pulse_time_ns"] == 1000
    # the Python image is the same as the C one
    for ty, neg, when, ns in [(1, 0, ">", 40000), (1, 1, "!=", 20), (4, 1, ">", 1_000_000), (0, 0, ">", 0)]:
        c.config(slope=0, trig=ty, neg=neg, when=WHEN[when], time_ns=ns if ty else 1000)
        sh = c.shadow()
        r1, r0, seq = tbtrig.trigger_image(ty, 0, neg, when, ns)
        assert (sh[1], sh[0]) == (r1, r0)
        assert all(sh[r] == v for r, v in seq)


def test_python_configure_sequence_is_the_c_register_image(start):
    c = start("-t", str(TB))
    for trig in (None, dict(type=1, neg=0, when=">", time_ns=40000), dict(type=1, neg=1, when="=", time_ns=25000),
                 dict(type=4, neg=0, when=">", time_ns=1_000_000)):
        from opentrace import _tb
        seq = _tb.config_sequence(TB, 0, True, 0, 0x5500, trigger=trig)
        assert c.write_regs(seq) == b"\x00"
        sh = c.shadow()
        ty = (trig or {}).get("type", 0)
        c.config(tb=TB, slope=0, level=0, sens=0x5500, auto=1, mode=1, trig=ty, neg=(trig or {}).get("neg", 0),
                 when=WHEN[(trig or {}).get("when", ">")], time_ns=(trig or {}).get("time_ns", 1000))
        sh2 = c.shadow()
        for r in (0x00, 0x01, 0x02, 0x13, 0x18, 0x22) + ((0x04, 0x05, 0x06, 0x07, 0x08, 0x09) if ty else ()):
            assert sh[r] == sh2[r], (trig, hex(r))


def test_config_payload_compatibility_and_validation(start):
    c = start("-t", str(TB))
    assert c.request(0x43, 0x70, struct.pack("<BBhHBB", TB, 0, 0, 0x5500, 1, 1)) == b"\x00"            # 8 bytes
    assert c.request(0x43, 0x70, struct.pack("<BBhHBBI", TB, 0, 0, 0x5500, 1, 1, 600)) == b"\x00"       # 12 bytes
    st = c.status()
    assert st["sleep_after_s"] == 600 and st["trig_type"] == 0
    assert len(c.request(0x43, 0x71)) == 318
    assert c.config(trig=1, neg=0, when=2, time_ns=500) == 0
    assert c.config(sleep_s=120) == 0                                  # shorter payload keeps the trigger
    st = c.status()
    assert (st["trig_type"], st["pulse_time_ns"], st["sleep_after_s"]) == (1, 500, 120)
    pl = struct.pack("<BBhHBBI", 0xFF, 0xFF, 0x7FFF, 0xFFFF, 0xFF, 0xFF, 0xFFFFFFFF) + bytes([0xFF, 0xFF, 0xFF])
    assert c.request(0x43, 0x70, pl) == b"\x00"                        # 15 bytes, all keep
    assert c.status()["pulse_time_ns"] == 500
    for kw in (dict(trig=2), dict(trig=3), dict(trig=1, neg=2), dict(trig=1, when=4),
               dict(trig=1, time_ns=19), dict(trig=4, time_ns=4_000_000_001)):
        assert c.config(**kw) == 1, kw
    assert c.config(trig=1, time_ns=20) == 0 and c.config(trig=1, time_ns=4_000_000_000) == 0
    assert c.status()["pulse_time_ns"] == 4_000_000_000


# simulated trigger unit

@pytest.fixture
def ramp(start):
    def _ramp(**kw):
        c = start("-1", "pwmramp", "-t", str(TB))
        assert c.config(tb=TB, slope=0, level=0, sens=0x5500, auto=1, mode=0, **kw) == 0
        return c
    return _ramp


def test_pwmramp_source_is_a_20khz_duty_ramp(start):
    c = start("-1", "pwmramp", "-t", str(TB))
    _, c1, _ = c.acquire()
    w = [x for _, x, lv in pulse_widths(c1) if lv == 1]
    assert 3 <= len(w) <= 20
    assert 0.4 <= min(w) and max(w) <= 50
    hi = [a for a, _, lv in pulse_widths(c1) if lv == 1]                    # rising edges: exactly 50 us apart
    per = [a2 - a1 for a1, a2 in zip(hi, hi[1:])]
    assert all(abs(p * PER - 50000) < 2 * PER for p in per)


@pytest.mark.parametrize("neg", [0, 1])
@pytest.mark.parametrize("when,T", [(">", 40), ("<", 10), ("=", 25)])
def test_pulse_trigger_width_at_trigger_point(ramp, when, T, neg):
    c = ramp(trig=1, neg=neg, when=WHEN[when], time_ns=T * 1000)
    recs = acq_triggered(c, 4)
    assert len(recs) >= 3                                                    # real triggers, not forced records
    for x in recs:
        w, lv = width_at_trigger(x)
        assert w is not None
        if neg == 0:
            assert lv == 1                                                   # a high pulse ended at the trigger point
            ok = {">": T < w <= 50, "<": 0 < w < T, "=": T * 0.9 <= w <= T * 1.1}[when]
        else:                                                                # low pulses: 50 us period minus the high pulse
            assert lv == 0
            ok = {">": T < w <= 50, "<": 0 < w < T, "=": T * 0.9 <= w <= T * 1.1}[when]
        assert ok, (when, T, neg, w)
        if when == "<":
            assert w >= T * 0.9 or w < T                                     # '<' 10 us: 9.8 us
        if when == ">":
            assert w < 50


def test_pulse_not_equal_and_window_edges(ramp):
    c = ramp(trig=1, neg=0, when=1, time_ns=25000)                          # '!=': outside 23.75 .. 26.25 us
    for x in acq_triggered(c, 3):
        w, lv = width_at_trigger(x)
        assert w is not None and not (23.7 <= w <= 26.3) and lv == 1


def test_no_matching_pulse_gives_forced_records_in_auto(start):
    c = start("-1", "square:1000:60", "-t", "14")                          # 500 us pulses
    assert c.config(tb=14, level=0, auto=1, mode=0, trig=1, neg=0, when=3, time_ns=10000) == 0
    info, _, _ = c.acquire(timeout_ms=3000)
    assert info["ok"] and not info["status"] & 0x40                         # forced by the auto trigger
    assert c.config(auto=0, trig=1, neg=0, when=2, time_ns=10000) == 0       # '>' 10 us and normal mode: triggers now
    info, c1, _ = c.acquire(timeout_ms=3000)
    assert info["ok"] and info["status"] & 0x40


def test_overtime_trigger(start):
    c = start("-1", "square:1000:60", "-t", "16")                          # 500 us high / 500 us low, 2 us per sample
    per = tbtrig.sample_period_ns(16)
    for neg, level_after in ((0, 1), (1, 0)):
        assert c.config(tb=16, level=0, auto=0, mode=0, trig=4, neg=neg, when=2, time_ns=200_000) == 0
        info, x, _ = c.acquire(timeout_ms=3000)
        assert info["ok"] and info["status"] & 0x40
        s = x.astype(int)
        assert s[CENTER] > 0 if not neg else s[CENTER] < 0                  # at the trigger point the signal is at the level
        k = 0
        while (s[CENTER - k] > 0) == (s[CENTER] > 0):                        # time spent at that level before the trigger point
            k += 1
        assert k * per >= 200_000 - 3 * per                                  # at least T (counting starts at arming at the latest)
    assert c.config(trig=4, neg=0, time_ns=700_000) == 0                    # longer than any high phase: never, normal mode
    info, _, _ = c.acquire(timeout_ms=600)
    assert not info["ok"]


def test_autolevel_stays_passive_for_pulse(start):
    c = start("-1", "square:1000:60", "-t", "14", "-L")
    assert c.config(tb=14, level=90, auto=1, mode=0, trig=1, neg=0, when=2, time_ns=100_000) == 0
    time.sleep(1.5)
    before = c.shadow()
    assert before[0x00] == 0x8001 | 0x40 and before[0x01] == 0x0204
    time.sleep(1.5)
    assert c.status()["level"] == 90                                         # not moved to the middle of the signal
    assert c.shadow()[0x01] == 0x0204


def test_autolevel_gives_way_to_a_manual_level(start):
    """-L must not fight the knob: a level set by hand stays, even when nothing triggers at it"""
    c = start("-1", "square:1000:60", "-t", "14", "-L")
    time.sleep(1.0)
    c.config(tb=14, level=120, auto=1, mode=0)                               # far above the signal: nothing triggers there
    time.sleep(1.2)  # autolevel must not pull it back (it keeps still 2 s in the simulation, 30 s on the scope)
    assert c.status()["level"] == 120


# menu and card

def test_menu_trigger_type_page(spawn):
    c, _ = spawn(args=("-1", "pwmramp", "-t", str(TB)))
    assert c.ui_key(K["TG-MENU"]) == 0 and c.status()["menu_page"] == 1
    assert c.ui_key(K["TG-MENU"]) == 0 and c.status()["menu_page"] == 5      # second press: Trigger type
    assert c.ui_key(K["FN-0"]) == 0                                          # type: Edge -> Pulse
    st = c.status()
    assert st["trig_type"] == 1 and c.shadow()[0x01] == 0x0204
    c.ui_key(K["FN-2"]); st = c.status()                                     # when: '>' -> '<' (wraps 2 -> 3)
    assert st["pulse_when"] == 3
    c.ui_key(K["FN-2"]); assert c.status()["pulse_when"] == 0
    c.ui_key(K["FN-2"]); c.ui_key(K["FN-2"]); assert c.status()["pulse_when"] == 2
    c.ui_key(K["FN-1"]); assert c.status()["pulse_neg"] == 1
    assert c.shadow()[0x00] == 0x8001 | 0x10 | 0x40
    t = []
    for _ in range(6):                                                       # 1 us + : 2, 5, 10, 20, 50, 100 us
        c.ui_key(K["FN-4"]); t.append(c.status()["pulse_time_ns"])
    assert t == [2000, 5000, 10000, 20000, 50000, 100000]
    c.ui_key(K["FN-3"]); assert c.status()["pulse_time_ns"] == 50000
    for _ in range(20):
        c.ui_key(K["FN-3"])
    assert c.status()["pulse_time_ns"] == 20                                 # lower end
    c.ui_key(K["FN-4"]); assert c.status()["pulse_time_ns"] == 50
    for _ in range(40):
        c.ui_key(K["FN-4"])
    assert c.status()["pulse_time_ns"] == 1_000_000_000                      # upper end 1 s
    assert c.shadow()[0x04] == (100_000_000 & 0xFFFF) and c.shadow()[0x05] == 100_000_000 >> 16
    c.ui_key(K["FN-0"])                                                      # Pulse -> Overtime
    st = c.status()
    assert st["trig_type"] == 4 and c.shadow()[0x01] == 0x0202 and c.shadow()[0x00] == 0x8004 | 0x10
    c.ui_key(K["FN-0"])                                                      # Overtime -> Edge
    assert c.status()["trig_type"] == 0 and c.shadow()[0x01] == 0x0200 and c.shadow()[0x00] == 0x8000
    assert c.ui_key(K["TG-MENU"]) == 0 and c.status()["menu_page"] == -1     # third press closes
    c.ui_key(K["TG-MENU"]); assert c.status()["menu_page"] == 1              # opens the trigger page again
    c.ui_key(K["FN-MZERO"]); assert c.status()["menu_page"] == -1


def test_trigger_card_shows_the_type(spawn):
    c, _ = spawn(args=("-1", "pwmramp", "-t", str(TB)))
    box = (slice(441, 480), slice(538, 662))                                 # the trigger card of the footer

    def card(**kw):
        assert c.config(**kw) == 0
        time.sleep(0.5)
        return c.screenshot()[box].copy()

    edge = card(trig=0)
    pulse = card(trig=1, neg=0, when=2, time_ns=40000)
    pulse2 = card(trig=1, neg=0, when=3, time_ns=40000)
    over = card(trig=4, time_ns=1_000_000)
    edge2 = card(trig=0)
    assert np.array_equal(edge, edge2)
    assert not np.array_equal(edge, pulse) and not np.array_equal(pulse, pulse2) and not np.array_equal(pulse, over)


def test_screenshot_trigger_type_page_for_the_docs(spawn):
    c, _ = spawn(args=("-1", "pwmramp", "-t", str(TB)))
    c.config(tb=TB, level=0, trig=1, neg=0, when=2, time_ns=40000)
    c.ui_key(K["TG-MENU"]); c.ui_key(K["TG-MENU"])
    time.sleep(0.8)
    fb = c.screenshot()
    save_png(fb, "trigger_type")
    assert c.status()["menu_page"] == 5


# Python side

def test_scope_configure_pulse_writes_the_same_registers():
    from opentrace import Scope
    sc = Scope.sim("pwm", freq=20e3, duty=0.5)
    info = sc.configure(timebase=TB, trigger={"type": "pulse", "when": ">", "width_ns": 40000, "polarity": "pos", "level": 0})
    assert info["type"] == "pulse" and info["when"] == ">" and info["width_ns"] == 40000 and info["polarity"] == "pos"
    r = sc.transport.regs
    assert r[0x01] == 0x0204 and r[0x00] == 0x8001 | 0x40
    assert (r[0x04], r[0x08], r[0x06]) == (4000, 3800, 4200)
    sc.configure(trigger={"type": "pulse", "when": "<", "polarity": "neg", "width_ns": 25000})
    assert sc.transport.regs[0x00] == 0x8001 | 0x10 | 0x60 and sc.transport.regs[0x04] == 2500
    sc.configure(trigger={"type": "overtime", "polarity": "pos", "width_ns": 1_000_000})
    assert sc.transport.regs[0x01] == 0x0202 and sc.transport.regs[0x00] == 0x8004
    sc.configure(trigger={"type": "edge", "slope": "fall"})
    assert sc.transport.regs[0x01] == 0x0200 and sc.transport.regs[0x00] == 0x8000 | 0x08
    for bad in ({"type": "video"}, {"when": "~"}, {"width_ns": 5}, {"width_ns": 5e9}, {"polarity": "up/down"}):
        with pytest.raises(ValueError):
            sc.configure(trigger=bad)


def test_scope_sim_pulse_trigger_finds_the_pulse():
    from opentrace import Scope
    sc = Scope.sim("pwm", freq=20e3, duty=0.4, noise=0.2, spike_rate=0)         # 20 us high pulses, 30 us low, 0..66 counts
    sc.configure(timebase=TB, trigger={"type": "pulse", "when": ">", "width_ns": 15000, "polarity": "pos",
                                      "level": 33, "mode": "normal"})
    rec = sc.grab()
    assert rec.triggered
    w, lv = width_at_trigger(rec.ch1, 33)
    assert lv == 1 and 18 <= w <= 22
    sc.configure(trigger={"width_ns": 30000})                                    # nothing wider than 30 us high
    with pytest.raises(Exception):
        sc.grab(timeout_ms=300)
    sc.configure(trigger={"polarity": "neg", "when": "=", "width_ns": 30000})    # low pulses are 30 us
    rec = sc.grab()
    w, lv = width_at_trigger(rec.ch1, 33)
    assert lv == 0 and 27 <= w <= 33


def test_autosens_widens_the_hysteresis_only_for_a_large_signal(start):
    """sensitivity DAC 0x22 follows the signal size in counts: small -> 0x39c0 (a 14-count signal never crossed 0x5500 on the scope), large -> 0x5500; off after a manual CONFIG"""
    small = start("-1", "square:1000:8", "-t", "14")
    assert wait_for(lambda: small.status()["sens"] == 0x39C0, timeout=6)
    time.sleep(2.0)
    assert small.status()["sens"] == 0x39C0
    big = start("-1", "square:1000:70", "-t", "14")
    assert wait_for(lambda: big.status()["sens"] == 0x5500, timeout=8)
    big.config(tb=14, sens=0x4500)                                           # chosen by hand: autosens leaves it
    time.sleep(3.5)
    assert big.status()["sens"] == 0x4500
