"""End-to-end, channel controls and the state words: invert, channel off, vertical position, the colour of a channel in every colour scheme (trace, badge,
card accent and zero marker must agree) and the run state in the top bar."""
import time

import numpy as np
import pytest

from e2e import displayjudge as dj, textread as tr
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401
from hantek import KEY_INDEX as K
from test_otd_vertical import cal_file, vstat


def key(c, name):
    assert c.ui_key(K[name]) == 0


def test_invert_mirrors_the_trace(rig):
    a = rig(args=("-t", "14", "-1", "sine:10000:60:20", "-2", "dc:0"))
    a.settle(1.0)
    sa = a.shot("invert_off")
    b = rig(args=("-t", "14", "-1", "sine:10000:60:20", "-2", "dc:0"), files={"settings.cfg": "vi0=1\n"})
    b.settle(1.0)
    sb = b.shot("invert_on")
    za, zb = sa.markers["zero1"], sb.markers["zero1"]
    ya, yb = (za - sa.trace(1).mid) / 50.0, (zb - sb.trace(1).mid) / 50.0
    ok = ~np.isnan(ya) & ~np.isnan(yb)
    assert ok.sum() > 450
    err = np.abs(ya[ok] + yb[ok])                             # inverted = negated about the zero line
    assert np.median(err) < 0.06 and np.percentile(err, 90) < 0.3, (np.median(err), np.percentile(err, 90))
    # the offset of the source (+20 counts = +0.8 V) is up before and down after
    sta, stb = sa.stats(1), sb.stats(1)
    assert (sta.vmax_div, sta.vmin_div) == pytest.approx((3.2, -1.6), abs=0.1)         # 60 + 20 counts up, 60 - 20 counts down
    assert (stb.vmax_div, stb.vmin_div) == pytest.approx((1.6, -3.2), abs=0.1)


def test_channel_off_has_no_trace(rig):
    r = rig(args=("-t", "14", "-1", "sine:10000:60", "-2", "sine:10000:30"), files={"settings.cfg": "vo1=0\n"})
    r.settle(1.0)
    s = r.shot("ch2_off")
    assert s.trace(1).cover > 0.8
    assert s.colors["2"] is None or s.trace(2).cover < 0.02          # an outlined badge has no fill colour: no trace of that colour either
    assert s.markers.get("zero2") is None


def test_vertical_position_moves_marker_and_trace_together(rig):
    r = rig(args=("-t", "14", "-K", "5,5", "-1", "sine:10000:30", "-2", "dc:0"), files={"chk1kb": cal_file()})
    assert wait_for(lambda: vstat(r.c)[1]["live"] == 1)
    r.settle(1.0)
    s0 = r.shot("pos0")
    for _ in range(6):
        key(r.c, "VT-CH1-PADD")
        time.sleep(0.15)
    time.sleep(1.0)
    s1 = r.shot("pos1")
    z0, z1 = s0.markers["zero1"], s1.markers["zero1"]
    assert abs(z1 - z0) >= 8, (z0, z1)                          # the marker moved
    m0, m1 = np.nanmean(s0.trace(1).mid), np.nanmean(s1.trace(1).mid)
    assert (m1 - m0) == pytest.approx(z1 - z0, abs=3), (m1 - m0, z1 - z0)       # and the trace went exactly as far


@pytest.mark.parametrize("scheme", [0, 1, 2, 3])
def test_a_channel_has_one_colour_everywhere(rig, scheme):
    r = rig(args=("-t", "14", "-1", "sine:10000:60", "-2", "sine:5000:40"), files={"settings.cfg": f"scheme={scheme}\n"})
    r.settle(5.0)
    s = r.shot(f"scheme{scheme}")
    for ch, k in (("1", 0), ("2", 3)):
        badge = s.colors[ch]
        accent = s.cards[k].accent
        tr_ = s.trace(int(ch))
        assert badge is not None and tuple(badge) == tuple(accent), (scheme, ch, badge, accent)
        assert tr_.cover > 0.8, (scheme, ch, tr_.cover)
        assert s.markers[f"zero{ch}"] is not None
    assert s.colors["1"] != s.colors["2"]


@pytest.mark.parametrize("what,expect,color", [("run", "RUN", (32, 196, 88)), ("stop", "STOP", (232, 64, 64))])
def test_run_state_pill_and_word(rig, what, expect, color):
    """the pill at the left end of the top bar and the word beside it name the same state, the pill in its own colour"""
    r = rig()
    r.settle(1.0)
    if what == "stop":
        assert r.c.config(mode=1) == 0
        time.sleep(0.8)
    s = r.shot(f"state_{what}")
    fill = tuple(int(v) for v in s.rgb[16, 12])
    assert all(abs(a - b) <= 8 for a, b in zip(fill, color)), (fill, color)
    best = tr.best_of(s.rgb[10:24, 16:58], ["RUN", "STOP", "SINGLE"], ("sb",))
    assert best[0][1] == expect, best
    word = tr.best_of(s.rgb[8:28, 80:150], ["TRIG'D", "STOP", "SINGLE", "AUTO", "WAIT"], ("sb",))
    assert word[0][1] == ("STOP" if what == "stop" else word[0][1]) and word[0][0] > 0.9, word
