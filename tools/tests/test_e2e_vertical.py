"""End-to-end, vertical: every voltage range, probe, invert, channel off and channel position. The source has a fixed physical size; the screen must show
that size in divisions of the range it announces, in the trace, in the bottom strip and on the card."""
import time

import numpy as np
import pytest

from e2e import displayjudge as dj, truth
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401
from hantek import KEY_INDEX as K
from test_otd_vertical import VDIV_UV, cal_file, vstat

CH1_CARD_PKPK = "m10=1\nm11=0\nm12=10\n"       # PK-PK first, FREQ second, MEAN third


def key(c, name):
    assert c.ui_key(K[name]) == 0


def kernel_rig(rig, src=("sine:10000:10", "dc:0"), files=None):
    f = {"chk1kb": cal_file()}
    f.update(files or {})
    r = rig(args=("-t", "14", "-K", "5,5"), files=f)
    for ch, s in enumerate(src):
        r.src(ch, s)
    assert wait_for(lambda: vstat(r.c)[1]["live"] == 1)
    return r


def goto_range(r, vb):
    cur = vstat(r.c)[0][0]["vb"]
    for _ in range(abs(vb - cur)):
        key(r.c, "VT-CH1-VBADD" if vb > cur else "VT-CH1-VBSUB")
        time.sleep(0.03)
    assert wait_for(lambda: vstat(r.c)[0][0]["vb"] == vb, timeout=10)


def fmt_close(text, volts):
    q = dj.parse_quantity(text)
    return q is not None and q.unit == "V" and abs(q.value - volts) <= 0.51 * q.lsd + 1e-9


def test_every_range_shows_its_scale(rig):
    r = kernel_rig(rig)
    bad = []
    for vb in list(range(5, -1, -1)) + list(range(1, 11)):
        vdiv = VDIV_UV[vb] * 10 / 1e6                     # volts per division at probe 10x
        amp = 2.0 * vdiv / truth.V_PER_COUNT              # the source: 4 divisions peak to peak at this range (amplitude = 2 divisions), in counts
        r.src(0, f"sine:10000:{amp:.5f}")
        goto_range(r, vb)
        time.sleep(1.4)
        s = r.shot(f"vb{vb}")
        v = s.qty("1", "V")
        if v is None or abs(v.value - vdiv) > 0.51 * v.lsd + 1e-9:
            bad.append((vb, "V/div text", v and v.text, vdiv))
            continue
        st = s.stats(1)
        if st is None or abs(st.vpp_div - 4.0) > 0.12 and not (vb in (0, 1, 9, 10) and abs(st.vpp_div - 4.0) < 0.5):
            bad.append((vb, "trace height in divisions", st and st.vpp_div))
    assert not bad, bad


@pytest.mark.parametrize("probe_presses,probe,vdiv", [(0, "10x", 1.0), (1, "100x", 10.0), (2, "1x", 0.1)])
def test_probe_scales_text_and_card_not_the_trace(rig, probe_presses, probe, vdiv):
    r = kernel_rig(rig, src=("sine:10000:37.5", "dc:0"), files={"settings.cfg": CH1_CARD_PKPK})
    key(r.c, "VT-CH1-MENU")
    for _ in range(probe_presses):
        key(r.c, "FN-2")                                  # PROBE: 10x -> 100x -> 1x
    key(r.c, "VT-CH1-MENU")
    time.sleep(0.5)
    r.settle(5.0)
    s = r.shot(f"probe_{probe}")
    lines = [x.text for x in s.section_lines("1")]
    assert lines[1].startswith("DC") and lines[1].endswith(probe), lines
    v = s.qty("1", "V")
    assert v.value == pytest.approx(vdiv, abs=0.51 * v.lsd), v.text
    st = s.stats(1)
    # the same 150 counts (3 V at 10x) fill the same divisions whatever the probe says: the probe only renames the scale
    assert st.vpp_div == pytest.approx(3.0, abs=0.1)
    card = next(c for c in s.cards if c.label == "CH1 PK-PK")
    assert card.qty.value == pytest.approx(st.vpp_div * vdiv, rel=0.03), (card.value, st.vpp_div * vdiv)
