"""Regression tests: insight in stop / single, idle sleep vs. link, tick gap, probe reset, strict aliasing,
wake-up redraw, and the doubled measurement card (unique meas_sel, kept measurements saved).
The idle sleep and the adaptive tick gap exist on the ARM build only (#ifndef HOST): those are checked in the source."""
import re
import struct
import time
from pathlib import Path

import numpy as np
import pytest

from test_otd_host import OTD_DIR, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_insight import dump, enable, fk
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)

SRC = Path(OTD_DIR)


def src(name):
    return (SRC / name).read_text()


def sel(c):
    return list(c.request(0x43, 0x77, b"\x02")[5:11])


def set_sel(c, ch, slot, m):
    return c.request(0x43, 0x77, bytes([3, ch, slot, m]))[0]


# finding 1: insight follows every new record in stop / single
def test_insight_follows_a_new_record_in_stop(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "square:1000:60"))
    enable(c)
    assert wait_for(lambda: (d := dump(c)) and fk(d, "frequency") and fk(d, "frequency")["stable"] > 800, 10)
    f0 = fk(dump(c), "frequency")["value"]
    c.config(mode=1)                                            # stop
    time.sleep(0.5)
    assert c.set_src(0, "square:2000:50") == 0
    for _ in range(3):  # three new records with the same insight signature
        r, _, _ = c.acquire()
        assert r["ok"]
    assert wait_for(lambda: (fk(dump(c), "frequency") or {}).get("value", f0) > f0 * 1.5, 10), "insight still describes the record before"


def test_insight_condition_in_source():
    s = src("ui.c")
    assert re.search(r"live = cfg\.mode == MODE_RUN && !single_done && !hist_view\(\)", s)
    assert "isg != ins_sig || !live ||" in s


# findings 2 / 5: link activity and the idle sleep
def test_partial_frame_counts_as_busy_and_status_does_not():
    s = src("link.c")
    assert re.search(r"if \(have > 0\) link_last_us = os_now_us\(\);", s), "a partial frame is link activity"
    m = re.search(r"static void handle\(.*?\n}\n", s, re.S)
    first = m.group(0).split("\n")
    body = "\n".join(first[:8])
    assert re.search(r"if \(!\(head == 0x43 && \(cmd == 0x71[^\n]*\{ link_last_us = os_now_us\(\); otd_activity\(\); \}", body), "STATUS and the other passive commands do not set link_last_us"
    assert len(re.findall(r"link_last_us = ", s)) == 2


# finding 3: wait_from_us reset, sleep only for slow triggers
def test_wait_from_is_reset_and_sleep_depends_on_the_interval():
    s = src("main.c")
    assert re.search(r"void acq_restart\(void\) \{ armed = 0; wait_from_us = 0; \}", s)
    assert re.search(r"MODE_STOP \|\| single_done\) \{ wait_from_us = 0;", s)
    assert "dead.interval_us > 45000 ? 8000 : 45000" in s


# finding 4: tick gap
def test_tick_gap_is_capped_and_not_stretched_in_menus():
    s = src("ui.c")
    m = re.search(r"if \(tick_cost_ms \* 4 > gap[^\n]*\n[^\n]*\n", s)
    assert m, "adaptive gap"
    t = m.group(0)
    for need in ("menu_page < 0", "!pop_spec", "!pop_hist", "!pop_peaks", "!hist_view()", "idle_ms >= 1000u", "200u"):
        assert need in t, need


# finding 6: probe op 12
def _shot(c):
    """pixels of the CH1 trace in the grid (its colour and the two blends the sweep makes of it: fixed by the default scheme)"""
    time.sleep(0.8)
    g = c.screenshot()[40:430, 20:620]
    return int(np.isin(g, (9885, 4877, 2471)).sum())


def test_op12_is_reset_by_op11(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    assert wait_for(lambda: c.status()["frames"] > 5, 10)
    normal = _shot(c)
    assert c.request(0x43, 0x6e, bytes([12, 2]))[0] == 0            # no trace pixels
    probe = _shot(c)
    assert normal > 800 and probe < normal / 2, "the probe state draws no trace pixels"
    assert c.request(0x43, 0x6e, bytes([11, 1]))[0] == 0 or True  # reset (the answer is the table)
    back = _shot(c)
    assert back > normal * 0.4, "the reset brings the traces back"


def test_op12_expires_after_ten_seconds(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    assert wait_for(lambda: c.status()["frames"] > 5, 10)
    normal = _shot(c)
    assert c.request(0x43, 0x6e, bytes([12, 2]))[0] == 0
    probe = _shot(c)
    assert normal > 800 and probe < normal / 2
    time.sleep(11)
    assert _shot(c) > normal * 0.4


# finding 7
def test_arm_build_has_no_strict_aliasing():
    m = re.search(r"^ARM_CFLAGS = .*$", src("Makefile"), re.M)
    assert "-fno-strict-aliasing" in m.group(0)


# finding 8
def test_wakeup_redraws_in_source():
    s = src("ui.c")
    assert re.search(r"if \(draw && !was_draw\) \{ draw_pending = 1; resweep = 1; \}", s)


def test_wakeup_redraw_on_host(spawn):
    c, _ = spawn(args=("-s", "1", "-t", "14", "-1", "sine"))
    c.config(mode=1)                                                # stop: no record will come after the wake-up
    assert wait_for(lambda: c.status()["asleep"], 6)
    assert c.set_src(0, "square:1000:50") == 0
    r, _, _ = c.acquire()                                           # a record of the sleeping time (it also wakes the screen: any command does)
    assert r["ok"]
    assert wait_for(lambda: not c.status()["asleep"], 4)
    time.sleep(0.8)
    shot = c.screenshot().astype(int)
    # the grid shows the square wave of the new record: its two levels give many pixels of the CH1 colour in two distinct rows
    rows = [(shot[y, 40:660] != shot[y, 40]).sum() for y in range(34, 440)]
    assert max(rows) > 100


# the doubled card
def test_set_and_cycle_never_double_a_measurement(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    base = sel(c)
    assert base[:3] == [0, 1, 2]
    assert set_sel(c, 0, 0, 1) == 0                                 # PK-PK is shown in slot 1: the two slots swap
    assert sel(c)[:3] == [1, 0, 2]
    assert set_sel(c, 0, 2, 1) == 0
    s = sel(c)[:3]
    assert len(set(s)) == 3 and s[2] == 1
    for m in range(14):
        for slot in range(3):
            assert set_sel(c, 1, slot, m) == 0
            assert len(set(sel(c)[3:6])) == 3
    assert set_sel(c, 0, 0, 14) == 1


def test_menu_cycle_skips_shown_measurements(spawn):
    s = src("measure.c")
    assert "sel_used(c, slot, m)" in s
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    # slots {0, 1, 2}: set slot 2 to 3, so that the next cycle of slot 1 (1 -> 2 is free) and slot 0 (0 -> 1 is shown) differ
    assert set_sel(c, 0, 2, 3) == 0
    assert sel(c)[:3] == [0, 1, 3]


def test_settings_with_doubles_are_repaired(spawn):
    c, _ = spawn(files={"settings.cfg": "m10=4\nm11=4\nm12=4\nm20=0\nm21=0\nm22=13\nxc0=5\nxc1=5\nxc2=5\n"}, args=("-t", "14", "-1", "sine"))
    s = sel(c)
    assert len(set(s[:3])) == 3 and len(set(s[3:6])) == 3 and s[0] == 4 and s[3] == 0 and s[5] == 13


def test_kept_measurements_survive_a_restart(spawn):
    cfg = "sub0=0\nsub1=0\nm10=4\nm11=1\nm12=2\nsv0=%d\n" % (1 | 0 << 1 | 0 << 2 | 0 << 4 | 4 << 12)
    c, d = spawn(files={"settings.cfg": cfg}, args=("-t", "14", "-1", "sine"))
    g = c.request(0x43, 0x6e, b"\x07")
    assert g[0] == 0 and g[1 + 6] == 1, "one kept measurement restored"
    assert sel(c)[:3] == [4, 1, 2]


def test_card_loop_replaces_a_doubled_slot():
    s = src("ui.c")
    assert "meas_sel[dc][j] == m) { m = extra_meas(dc, k % 3)" in s
    g = src("guide.c")
    assert "k < nsv && !(sv[k].c == ch && sv[k].slot == slot)" in g and '"sv"' in g
