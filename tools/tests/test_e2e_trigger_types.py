"""End-to-end, trigger types: the trigger panel names type, condition and time that were set (pulse width, overtime), and the screen stays live."""
import time

import pytest

from e2e import textread as tr
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401

CASES = [
    (dict(trig=1, neg=0, when=2, time_ns=40000), "PULSE >40us", ["PULSE <40us", "PULSE >100us", "PULSE =40us", "PULSE !=40us", "OVERTIME 40us"]),
    (dict(trig=1, neg=1, when=3, time_ns=100000), "PULSE <100us", ["PULSE >100us", "PULSE <40us", "PULSE =100us", "PULSE <10us"]),
    (dict(trig=1, neg=0, when=0, time_ns=20000), "PULSE =20us", ["PULSE !=20us", "PULSE =200us", "PULSE >20us"]),
    (dict(trig=4, neg=0, when=2, time_ns=1000000), "OVERTIME 1ms", ["OVERTIME 2ms", "OVERTIME 1us", "PULSE >1ms"]),
]


@pytest.mark.parametrize("kw,text,others", CASES, ids=[c[1] for c in CASES])
def test_trigger_panel_names_what_was_set(rig, kw, text, others):
    r = rig(args=("-t", "14", "-1", "pwm:5000:60:0.25", "-2", "dc:0"))
    r.settle(1.0)
    assert r.c.config(tb=14, level=0, auto=1, mode=0, **kw) == 0
    time.sleep(1.5)
    s = r.shot("trigtype_" + text.replace(" ", "_").replace(">", "gt").replace("<", "lt").replace("=", "eq"))
    a, b = s.sections["T"]
    reg = s.rgb[444:462, a + 48:b - 4]
    best = tr.best_of(reg, [text] + others, ("xs", "s"))
    assert best[0][1] == text and best[0][0] > 0.93 and best[0][0] > best[1][0] + 0.02, best
    # the second line is the level and the coupling
    lv = tr.best_of(s.rgb[462:476, a + 48:b - 4], ["+0.00 V"], ("xs", "s", "sb"))
    assert lv[0][0] > 0.9, lv
    assert s.stats(1) is not None                                  # a trace is on the screen


def test_setups_a_and_b_bring_back_what_was_saved(rig):
    """save the picture settings in A, change the time base and save B; loading A and B puts the time base of each back on the screen"""
    from e2e import truth
    r = rig(args=("-t", "14", "-1", "sine:10000:60", "-2", "dc:0"))
    r.settle(1.0)

    def snap(cmd, slot):
        rep = r.c.request(0x43, 0x6e, bytes([13, cmd, slot]))
        assert rep[0] == 0, (cmd, slot, rep)
        time.sleep(1.0)

    def tdiv():
        return r.shot().qty("H", "s").value
    assert tdiv() == pytest.approx(truth.tdiv_s(14))
    snap(0, 0)                                               # save A
    assert r.c.config(tb=17) == 0
    time.sleep(1.2)
    assert tdiv() == pytest.approx(truth.tdiv_s(17))
    snap(0, 1)                                               # save B
    snap(1, 0)                                               # load A
    assert tdiv() == pytest.approx(truth.tdiv_s(14), rel=1e-3)
    snap(1, 1)                                               # load B
    assert tdiv() == pytest.approx(truth.tdiv_s(17), rel=1e-3)
