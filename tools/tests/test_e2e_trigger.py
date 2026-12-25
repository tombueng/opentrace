"""End-to-end, trigger: the trigger point marker, the level marker and the level text must agree with where the trace on the screen really crosses the level."""
import numpy as np
import pytest

from e2e import truth
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401


@pytest.mark.parametrize("slope,level", [(0, 30), (0, -20), (1, 30), (1, -45), (0, 0)])
def test_edge_trigger_point_is_where_the_trace_crosses_the_level(rig, slope, level):
    r = rig()
    r.src(1, "dc:0")
    assert r.c.config(tb=14, slope=slope, level=level, sens=0x5500, auto=1, mode=0) == 0
    r.settle(1.5)
    s = r.shot(f"trig_{slope}_{level}")
    fr, mk = s.frame, s.markers
    zero = mk["zero1"]
    want_y = zero - level * 2.0                                    # 25 counts = 50 pixels
    tx = mk["trig_x"]
    assert tx == pytest.approx(fr.x0 + fr.w / 2, abs=2)             # no horizontal position: the trigger point is the centre of the grid
    # the level marker at the right edge
    assert mk["level1_y"] == pytest.approx(want_y, abs=3)
    # the level text: volts of CH1 at 1 V/div and 25 counts per division
    q = s.qty("T", "V")
    assert q.value == pytest.approx(level * truth.V_PER_COUNT, abs=0.006), q.text
    # the trace crosses that level at the trigger point, in the right direction
    t = s.trace(1)
    col = int(round(tx - fr.x0))
    y_at = np.nanmean(t.mid[col - 1:col + 2])
    # the simulated trigger fires on the first sample past the level and its comparator has a hysteresis of up to 7 counts (14 px): the point lies on the
    # level or just beyond it in the direction of the slope, never before it and never further than that
    past = (want_y - y_at) if slope == 0 else (y_at - want_y)                 # pixels beyond the level in the direction of the edge
    assert -3 <= past <= 16, (y_at, want_y)
    assert s.trigger_slope() == ("rising" if slope == 0 else "falling")
    before, after = np.nanmean(t.mid[col - 12:col - 6]), np.nanmean(t.mid[col + 6:col + 12])
    assert (after < before) == (slope == 0), (slope, before, after)      # a rising edge goes up on the screen: smaller y
