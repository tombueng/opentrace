"""End-to-end: feed a signal into the simulated front end and judge what the screen shows (tools/e2e/displayjudge.py reads only pixels).
Each case compares three things: the truth of the signal (from its specification), what the trace on the screen measures in divisions, and the numbers
and words the screen prints."""
import pytest

from e2e import displayjudge as dj, truth
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401


def test_default_screen_geometry_and_scales(rig):
    r = rig()
    r.settle()
    s = r.shot("basic_default")
    g = s.grid
    assert (round(g.nx), round(g.ny)) == (16, 8) and (g.px_x, g.px_y) == (40.0, 50.0)
    assert (s.frame.w, s.frame.h) == (640, 400)
    lines = {k: [dj.tr.norm(x.text) for x in s.section_lines(k)] for k in "12HT"}
    assert lines["1"] == ["1.00 V", "DC 10x", "BW FULL"] and lines["2"] == ["1.00 V", "DC 10x", "BW FULL"]
    assert lines["H"][2] == "0 ns" and lines["T"][1:] == ["EDGE", "DC"]
    assert s.qty("H", "s").value == pytest.approx(truth.tdiv_s(14))
    assert s.qty("H", "S/s").value == pytest.approx(truth.sample_rate(14))
    assert s.qty("1", "V").value == 1.0 and s.qty("2", "V").value == 1.0 and s.qty("T", "V").value == 0.0
    # the screen says 80 us/div; do the divisions of the grid agree: the 10 kHz sine of CH1 has 1.25 divisions per period
    st = s.stats(1)
    assert st.freq_div == pytest.approx(10_000 * truth.tdiv_s(14), rel=0.03)
    assert st.vpp_div == pytest.approx(truth.Src.parse("sine:10000:75").vpp / 1.0, abs=0.08)       # 1 V/div: volts = divisions
    st2 = s.stats(2)
    assert st2.vpp_div == pytest.approx(truth.Src.parse("square:1000:60").vpp, abs=0.08)
    assert st2.high_div() == pytest.approx(0.5 * 1e-3 / truth.tdiv_s(14), rel=0.03)         # the high phase of 1 kHz at 50 % is 0.5 ms = 6.25 divisions


def test_default_cards_agree_with_trace_and_truth(rig):
    r = rig()
    r.settle(6)
    s = r.shot()
    cards = {c.label: c for c in s.cards}
    assert set(cards) == {"CH1 FREQ", "CH1 PK-PK", "CH1 SHAPE", "CH2 FREQ", "CH2 PK-PK", "CH2 SHAPE"}
    f = cards["CH1 FREQ"].qty
    assert f.unit == "Hz" and f.value == pytest.approx(10_000, abs=f.lsd)
    assert cards["CH1 PK-PK"].qty.value == pytest.approx(6.0, abs=0.01)
    assert cards["CH2 PK-PK"].qty.value == pytest.approx(4.8, abs=0.01)
    assert cards["CH1 SHAPE"].value == "SINE" and cards["CH2 SHAPE"].value == "SQUARE"
    # the trace on the screen says the same as the card
    st = s.stats(1)
    assert st.vpp_div * 1.0 == pytest.approx(cards["CH1 PK-PK"].qty.value, rel=0.02)
    assert st.freq_div / truth.tdiv_s(14) == pytest.approx(f.value, rel=0.03)
