"""End-to-end, scales: time base, voltage range, probe, position, invert, offsets. A signal of known physical size and frequency goes in; the judge reads
the picture. What must agree: the truth of the source, the trace measured in divisions against the text of the bottom strip, and the cards."""
import time

import pytest

from e2e import displayjudge as dj, truth
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401
from hantek import KEY_INDEX as K


def key(c, name):
    assert c.ui_key(K[name]) == 0


TBS = list(range(9, 22))


def test_time_base_sweep(rig):
    """every time base: the text says the time per division, the sine fed in has 0.8 cycles per division, and the screen shows exactly that"""
    r = rig()
    r.src(1, "dc:0")                                 # a flat second trace: the default 1 kHz square would turn into a solid block at slow time bases
    bad = []
    for tb in TBS:
        tdiv = truth.tdiv_s(tb)
        f = 0.8 / tdiv
        r.src(0, f"sine:{f:.6g}:75")
        assert r.c.config(tb=tb) == 0
        time.sleep(2.2 if tb >= 19 else 1.3)
        s = r.shot(f"tb{tb}")
        q, sr = s.qty("H", "s"), s.qty("H", "S/s")
        if q is None or sr is None:
            bad.append((tb, "unreadable", [x.text for x in s.section_lines("H")]))
            continue
        if abs(q.value - tdiv) > q.lsd * 0.51:
            bad.append((tb, "time/div", q.text, tdiv))
        if abs(sr.value - truth.sample_rate(tb)) > sr.lsd * 0.51:
            bad.append((tb, "sample rate", sr.text, truth.sample_rate(tb)))
        st = s.stats(1)
        if st is None or st.freq_div is None:
            bad.append((tb, "no trace"))
        else:
            if abs(st.freq_div - 0.8) > 0.04 * 0.8:
                bad.append((tb, "cycles per division", st.freq_div))
            if abs(st.vpp_div - 6.0) > 0.12:
                bad.append((tb, "height in divisions", st.vpp_div))
        if s.collisions():
            bad.append((tb, "text collision", s.collisions()))
    assert not bad, bad


@pytest.mark.parametrize("kind,spec,high", [("pwm25", "pwm:5000:60:0.25", 0.25), ("pwm75", "pwm:5000:60:0.75", 0.75), ("sq50", "square:5000:60", 0.5)])
def test_duty_on_the_screen(rig, kind, spec, high):
    r = rig()
    r.src(0, spec)
    r.settle(1.0)
    s = r.shot(f"duty_{kind}")
    st = s.stats(1)
    # 5 kHz at 80 us/div: 2.5 divisions per period
    assert st.period_div() == pytest.approx(2.5, rel=0.03)
    assert st.high_div() / st.period_div() == pytest.approx(high, abs=0.04) or (1 - st.high_div() / st.period_div()) == pytest.approx(high, abs=0.04)
    assert st.vpp_div == pytest.approx(4.8, abs=0.1)
