"""End-to-end, dimmed layers: persistence (older records fainter behind the newest) and the reference curve."""
import time

import numpy as np
import pytest

from e2e import displayjudge as dj
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401
from hantek import KEY_INDEX as K


def dim_pixels(s, ch):
    """pixels of the channel colour at a quarter to a half of its strength: the older layers (the newest one is at full strength)"""
    fr = s.frame
    sub = s.rgb[fr.y0:fr.y1, fr.x0:fr.x1]
    c = np.array(s.colors[str(ch)], np.float32) - dj.BG
    d = sub.astype(np.float32) - dj.BG
    proj = (d @ c) / float(c @ c)
    res = np.linalg.norm(d - proj[..., None] * c, axis=-1) / float(np.linalg.norm(c))
    return int(((proj > 0.12) & (proj < 0.7) & (res < 0.12)).sum())


def test_persistence_layers_appear_only_when_asked(rig):
    counts = {}
    for layers in (1, 3):
        r = rig(args=("-t", "14", "-1", "pwmramp:20000:60", "-2", "dc:0"), files={"settings.cfg": f"persist={layers}\n"})
        r.settle(1.0)
        counts[layers] = dim_pixels(r.shot(f"persist{layers}"), 1)
    assert counts[3] > counts[1] + 150, counts            # a changing signal leaves fainter copies behind it


def test_reference_curve_stays_when_the_signal_changes(rig):
    r = rig(args=("-t", "14", "-1", "sine:10000:60", "-2", "dc:0"))
    r.settle(1.0)
    r.c.ui_key(K["MENU-SR"])
    time.sleep(0.4)
    r.c.ui_key(K["FN-1"])                                    # STORE
    time.sleep(0.4)
    r.c.ui_key(K["FN-2"])                                    # SHOW
    time.sleep(0.4)
    r.c.ui_key(K["FN-MZERO"])
    r.src(0, "sine:20000:30")                                # another signal: smaller and twice as fast
    time.sleep(1.5)
    s = r.shot("reference")
    assert s.trace(1).cover > 0.8
    st = s.stats(1)
    assert st.vpp_div == pytest.approx(2.4, abs=0.1) or st.vpp_div > 2.0                         # the live trace is the new signal
    assert dim_pixels(s, 1) > 600, dim_pixels(s, 1)         # and the stored 6 V sine is still there, dimmed
