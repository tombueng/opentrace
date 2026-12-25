"""End-to-end, horizontal: position and zoom. The trigger point marker, the trace and the text of the time card must agree with each other and with
the real signal (a sine of known frequency)."""
import re
import time

import numpy as np
import pytest

from e2e import displayjudge as dj, truth
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401
from test_otd_horizontal import hop

PERIOD_NS = 400            # time base 14: 2.5 MS/s


def view(r, pos, zoom, f):
    r.src(0, f"sine:{f}:75")
    assert not isinstance(hop(r.c, 6, pos, zoom), int)
    time.sleep(1.3)
    return r.shot(f"hz_z{zoom}_p{pos}")


@pytest.mark.parametrize("zoom", [0, 1, 2, 3, 4])
def test_zoom_magnifies_what_it_says(rig, zoom):
    r = rig()
    r.src(1, "dc:0")
    f = 10_000 * 2 ** zoom                                  # the same picture at every zoom: 0.8 cycles per screen division
    s = view(r, 0, zoom, f)
    st = s.stats(1)
    assert st.freq_div == pytest.approx(0.8, rel=0.04), (zoom, st.freq_div)
    assert st.vpp_div == pytest.approx(6.0, abs=0.12)
    lines = [x.text for x in s.section_lines("H")]
    if zoom:
        assert any(re.match(rf"^x{1 << zoom}\b", t) for t in lines), lines


@pytest.mark.parametrize("zoom,pos", [(0, 100), (0, -100), (1, 100), (2, -40), (3, 60)])
def test_position_moves_marker_trace_and_text_together(rig, zoom, pos):
    r = rig()
    r.src(1, "dc:0")
    s = view(r, pos, zoom, 10_000)
    fr, mk = s.frame, s.markers
    px_per_sample = (1 << zoom) / 5.0                        # 5 samples per pixel at x1
    want_x = fr.x0 + fr.w / 2 + pos * px_per_sample
    assert mk["trig_x"] == pytest.approx(want_x, abs=3), (mk["trig_x"], want_x)
    # the trace crosses zero rising at the trigger point (sine, level 0)
    t = s.trace(1)
    col = int(round(mk["trig_x"] - fr.x0))
    ys = np.nanmean(t.mid[col - 2:col + 3])
    assert -3 <= mk["zero1"] - ys <= 16, (ys, mk["zero1"])      # on the level or up to the simulated comparator hysteresis (7 counts) beyond it, rising
    # the time card names the position as time
    lines = s.section_lines("H")[-1].text                  # the last line of the panel: zoom and position
    m = re.search(r"([+\-]?\d+(?:\.\d+)?)\s*(ns|µs|us|ms)", lines.replace("−", "-"))
    assert m, lines
    t_ns = float(m.group(1)) * {"ns": 1, "µs": 1e3, "us": 1e3, "ms": 1e6}[m.group(2)]
    assert t_ns == pytest.approx(pos * PERIOD_NS, abs=max(60, 0.02 * abs(pos * PERIOD_NS))), (lines, pos * PERIOD_NS)
