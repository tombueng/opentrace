"""Front panel input path of otd (main.c key_drain / key_pump, menu.c panel_key_q / panel_flush, vert.c vert_pos_move; docs/ui/input_latency.md).
Guards against the position knob running on in the old direction after a change of turning direction, and the menu key reacting late.
Host simulation: codes go through the simulated key register (0x67, several codes per command = a quick turn) or the injection of link 0x6e op 22; the counters
come from link 0x6e op 21. OTD_SLOW_TICK_US makes the host tick take as long as the device's (about 30 ms) so the input path is tested under the same load."""
import struct
import time

import pytest

from test_otd_host import binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_ui import spawn, wait_for  # noqa: F401  (fixture)
from test_otd_vertical import kspawn, live, vstat

RIGHT = {0: [41, 45, 40, 44], 1: [120, 124, 121, 125]}
KS = ("polls codes burst_max qmax qdrop gap_max_us gap_h0 gap_h1 gap_h2 gap_h3 gap_h4 gap_h5 gap_h6 gap_h7 lat_n lat_sum_us lat_max_us lat_h0 lat_h1 lat_h2 lat_h3 lat_h4 lat_h5 lat_h6 "
      "show_n show_sum_us show_max_us knob_codes steps_in steps_out flushes keys inj caphit batch_max_us drains_draw pass_max_us").split()
F0 = (34, 35)                                                              # MENU ON/OFF: press code (even), release code (odd)


def stats(c, reset=False):
    r = c.request(0x43, 0x6e, bytes([21, 1 if reset else 0]))
    assert r[0] == 0 and r[1] == len(KS)
    d = dict(zip(KS, struct.unpack_from("<%dI" % len(KS), r, 2)))
    d["legacy"] = r[2 + 4 * len(KS)]
    return d


class Knob:
    """quadrature codes of a knob; the rest position is kept between calls (the first code of a knob only sets it)"""

    def __init__(self, ch=0):
        self.seq, self.k = RIGHT[ch], 0

    def codes(self, n):
        out = []
        for _ in range(abs(n)):
            self.k = (self.k + (1 if n > 0 else -1)) % 4
            out.append(self.seq[self.k])
        return out


def key_reg(c, codes):
    """codes into the simulated key register, as many per command as fit (a quick turn arrives in bursts)"""
    for i in range(0, len(codes), 60):
        assert c.request(0x43, 0x67, b"".join(struct.pack("<H", x) for x in codes[i:i + 60])) == b"\x00"


def pos(c, ch=0):
    return vstat(c)[0][ch]["pos"]


def menu_page(c):
    return struct.unpack("<b", c.request(0x43, 0x71)[81:82])[0]


@pytest.fixture
def slow(monkeypatch):
    monkeypatch.setenv("OTD_SLOW_TICK_US", "30000")


def start_knob(spawn):
    c, _ = kspawn(spawn, extra=("-K", "5,5"))
    assert live(c)
    kb = Knob()
    key_reg(c, kb.codes(1))                                                # rest position
    time.sleep(0.3)
    return c, kb


def test_burst_with_reversal_follows_the_net_and_does_not_run_on(spawn, slow):
    c, kb = start_knob(spawn)
    p0 = pos(c)
    stats(c, reset=True)
    key_reg(c, kb.codes(160))                                              # a quick turn to the right ...
    key_reg(c, kb.codes(-96))                                              # ... and straight back to the left
    trace = []
    t0 = time.time()
    while time.time() - t0 < 1.5:
        trace.append(pos(c))
        time.sleep(0.01)
    assert trace[-1] == p0 + 64, trace[-5:]
    assert max(trace) <= p0 + 160                                          # never beyond what was turned
    i = trace.index(trace[-1])                                             # no run-on: once the final value is reached it stays
    assert all(v == p0 + 64 for v in trace[i:])
    s = stats(c)
    assert s["steps_in"] == 256 and s["knob_codes"] == 256 and s["qdrop"] == 0
    assert s["steps_out"] <= s["steps_in"]


def test_a_reversal_inside_one_batch_cancels_out(spawn, slow):
    c, kb = start_knob(spawn)
    p0 = pos(c)
    stats(c, reset=True)
    key_reg(c, kb.codes(30) + kb.codes(-30))                               # one command: 60 codes, net 0
    time.sleep(0.5)
    s = stats(c)
    assert pos(c) == p0
    assert s["steps_out"] < s["steps_in"], s                               # summed up: fewer steps applied than codes seen
    assert s["codes"] == 60


def test_net_step_is_one_write_of_the_front_end(spawn):
    c, kb = start_knob(spawn)
    p0 = pos(c)
    stats(c, reset=True)
    key_reg(c, kb.codes(40))
    assert wait_for(lambda: pos(c) == p0 + 40, timeout=3)
    st = stats(c)
    assert st["steps_out"] == 40 and st["flushes"] <= 40


def test_position_stops_at_the_limit(spawn):
    c, kb = start_knob(spawn)
    key_reg(c, kb.codes(560))                                              # range 5: limit 500 counts
    assert wait_for(lambda: pos(c) == 500, timeout=5)
    time.sleep(0.5)
    assert pos(c) == 500
    key_reg(c, kb.codes(-560))
    assert wait_for(lambda: pos(c) == -60, timeout=5)


def test_menu_on_off_200_times_without_loss(spawn, slow):
    c, _ = kspawn(spawn)
    assert menu_page(c) == -1
    stats(c, reset=True)
    for i in range(200):
        key_reg(c, list(F0))
        want_open = i % 2 == 0
        ok = wait_for(lambda: (menu_page(c) >= 0) == want_open, timeout=1.0, step=0.002)
        assert ok, f"toggle {i} lost"
    s = stats(c)
    assert menu_page(c) == -1                                              # 200 toggles: closed again
    assert s["keys"] == 400 and s["qdrop"] == 0
    assert s["lat_max_us"] < 50000, s["lat_max_us"]


def test_menu_key_between_knob_codes_is_not_swallowed(spawn, slow):
    c, kb = start_knob(spawn)
    stats(c, reset=True)
    for i in range(40):
        key_reg(c, kb.codes(16) + list(F0) + kb.codes(-16))
        assert wait_for(lambda: (menu_page(c) >= 0) == (i % 2 == 0), timeout=1.0, step=0.002), i
    assert stats(c)["qdrop"] == 0


def test_latency_under_50_ms_with_a_device_like_tick(spawn, slow):
    c, kb = start_knob(spawn)
    stats(c, reset=True)
    for _ in range(30):
        key_reg(c, kb.codes(24) + kb.codes(-24))
        time.sleep(0.03)
    s = stats(c)
    assert s["lat_n"] >= 1000
    assert s["lat_max_us"] < 50000, s
    assert s["lat_sum_us"] // s["lat_n"] < 5000


def test_codes_are_taken_while_the_picture_is_drawn(spawn, monkeypatch):
    monkeypatch.setenv("OTD_SLOW_TICK_US", "160000")                       # a tick of 160 ms
    c, kb = start_knob(spawn)
    stats(c, reset=True)
    for _ in range(10):
        key_reg(c, kb.codes(8))
        time.sleep(0.05)
    s = stats(c)
    assert s["pass_max_us"] >= 100000                                      # the picture takes that long ...
    assert s["gap_max_us"] < 40000, s                                      # ... but the register is looked at inside it, never left alone that long


def test_menu_shows_within_a_tick_after_idle(spawn):
    c, _ = kspawn(spawn)
    time.sleep(2.0)                                                        # idle: the tick may be stretched on the device
    stats(c, reset=True)
    key_reg(c, list(F0))
    assert wait_for(lambda: menu_page(c) >= 0, timeout=1.0)
    assert wait_for(lambda: stats(c)["show_n"] >= 1, timeout=2.0)
    assert stats(c)["show_max_us"] < 60000


def test_legacy_switch_and_counters(spawn):
    c, kb = start_knob(spawn)
    assert c.request(0x43, 0x6e, bytes([23, 1])) == b"\x00" and stats(c)["legacy"] == 1
    p0 = pos(c)
    stats(c, reset=True)
    key_reg(c, kb.codes(30) + kb.codes(-10))
    assert wait_for(lambda: pos(c) == p0 + 20, timeout=3)                  # the old path reaches the same net (one step per code)
    s = stats(c)
    assert s["steps_out"] == 40 and s["caphit"] >= 1                       # ... with 8 codes per pass
    assert c.request(0x43, 0x6e, bytes([23, 0])) == b"\x00" and stats(c)["legacy"] == 0


def test_injection_op_and_reset(spawn):
    c, kb = start_knob(spawn)
    p0 = pos(c)
    stats(c, reset=True)
    r = c.request(0x43, 0x6e, bytes([22]) + b"".join(struct.pack("<H", x) for x in kb.codes(12)))
    assert r == b"\x00\x0c"
    assert wait_for(lambda: stats(c)["inj"] == 12 and pos(c) == p0 + 12, timeout=3)
    stats(c, reset=True)
    assert stats(c)["inj"] == 0
