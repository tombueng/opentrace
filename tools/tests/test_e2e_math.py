"""End-to-end, math channel M: its trace on the screen must be what the operation says of the two channel traces on the same screen (pointwise, in
divisions, read from the pixels), and the M badge must be lit."""
import numpy as np
import pytest

from e2e import displayjudge as dj
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401


def offsets(s, zero):
    """per column: height above the zero line in divisions for CH1, CH2, M (nan where a trace is hidden)"""
    return [(zero - s.trace(k).mid) / 50.0 for k in ("1", "2", "M")]


@pytest.mark.parametrize("op,sign", [(1, +1), (0, -1)])
def test_math_trace_is_the_sum_or_difference_of_the_channels(rig, op, sign):
    r = rig(args=("-t", "14", "-1", "sine:10000:40", "-2", "sine:5000:25:10"), files={"settings.cfg": f"pmath=1\npmop={op}\npmsc=5\n"})
    r.settle(2.0)
    s = r.shot(f"math_op{op}")
    assert s.colors["M"] is not None                      # the M badge is lit in its colour
    z = s.markers["zero1"]
    c1, c2, m = offsets(s, z)
    ok = ~np.isnan(c1) & ~np.isnan(c2) & ~np.isnan(m)
    assert ok.sum() > 400
    want = c1[ok] + sign * c2[ok]
    # steep parts of a trace are the least certain place to read a column: judge the median and the 90th percentile of the error
    err = np.abs(m[ok] - want)
    assert np.median(err) < 0.06 and np.percentile(err, 90) < 0.25, (np.median(err), np.percentile(err, 90))
    # and the sum has the size it should: 3.2 V + 2.0 V peak to peak, 5.2 divisions when the frequencies line up, never the size of a single channel
    assert np.nanmax(m) - np.nanmin(m) > max(np.nanmax(c1) - np.nanmin(c1), np.nanmax(c2) - np.nanmin(c2)) + 0.5


def test_math_off_draws_no_m_trace(rig):
    r = rig(files={"settings.cfg": "pmath=0\n"})
    r.settle(1.5)
    s = r.shot("math_off")
    assert s.colors["M"] is None
