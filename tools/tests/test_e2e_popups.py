"""End-to-end, popups: the levels popup (histogram) against the levels of the source."""
import re
import time

import pytest

from e2e import displayjudge as dj, textread as tr
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401
from hantek import KEY_INDEX as K


@pytest.mark.parametrize("src1,src2,hi,lo,dc", [
    ("square:5000:60", "dc:25", 2.40, -2.40, 1.00),
    ("square:5000:40:10", "dc:-30", 1.60 + 0.40, -1.60 + 0.40, -1.20),
])
def test_levels_popup_reads_the_levels_it_was_given(rig, src1, src2, hi, lo, dc):
    r = rig(args=("-t", "14", "-1", src1, "-2", src2))
    r.settle(1.0)
    r.c.ui_key(K["MENU-DISPLAY"])
    time.sleep(0.4)
    r.c.ui_key(K["FN-1"])                                    # HISTOGRAM
    time.sleep(0.4)
    r.c.ui_key(K["MENU-DISPLAY"])
    time.sleep(1.5)
    s = r.shot("levels_popup")
    head = tr.read_text(s.rgb[44:62, 450:646])
    assert head.text.strip().upper().startswith("LEVELS"), head.text
    ls = " ".join(x.text for x in tr.read_lines(s.rgb[126:166, 450:646], max_lines=3, max_gap=14)).replace("−", "-")
    m = re.search(r"CH1 digital ([+-][\d.]+) V / ([+-][\d.]+) V", ls)
    assert m, ls
    assert float(m.group(1)) == pytest.approx(hi, abs=0.021) and float(m.group(2)) == pytest.approx(lo, abs=0.021), (m.groups(), hi, lo)
    m = re.search(r"CH2 DC ([+-][\d.]+) (m?)V", ls)
    assert m, ls
    assert float(m.group(1)) * (1e-3 if m.group(2) else 1.0) == pytest.approx(dc, abs=0.021), (m.group(0), dc)


def test_trend_popup_min_max_avg_follow_the_signal(rig):
    r = rig(args=("-t", "14", "-1", "sine:10000:60", "-2", "dc:0"))
    r.settle(1.0)
    for _ in range(4):
        r.c.ui_key(K["VT-MATH-MENU"])                        # Trend is the 4th page
        time.sleep(0.3)
    r.c.ui_key(K["FN-0"])                                    # TREND on
    time.sleep(0.3)
    r.c.ui_key(K["VT-MATH-MENU"])
    time.sleep(8.0)
    r.src(0, "sine:20000:60")                                # the frequency doubles
    time.sleep(9.0)
    s = r.shot("trend")
    head = tr.read_text(s.rgb[176:190, 352:560])
    assert head.text.upper().startswith("TREND CH1 FREQ"), head.text
    t = " ".join(x.text for x in tr.read_lines(s.rgb[254:272, 352:644], max_lines=1, max_gap=20))
    m = re.search(r"min ([\d.]+) kHz\s+max ([\d.]+) kHz\s+avg ([\d.]+) kHz", t)
    assert m, t
    lo, hi, avg = (float(m.group(i)) for i in (1, 2, 3))
    assert lo == pytest.approx(10.0, abs=0.06) and hi == pytest.approx(20.0, abs=0.06), t
    assert 11.0 < avg < 19.0, t                              # a mean of values that were 10 kHz for a while and then 20 kHz
