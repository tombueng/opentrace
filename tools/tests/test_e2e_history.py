"""End-to-end, history browser: the counter in the top bar and the record that is shown (an older record of a signal that has changed since)."""
import re
import time

import pytest

from e2e import displayjudge as dj, textread as tr
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401
from hantek import KEY_INDEX as K


def counter(s):
    t = " ".join(b.text for b in dj.read_blocks(s.rgb, (396, 6, 470, 30), gap=12, pad=3))
    m = re.search(r"(\d+)/(\d+)", t)
    return (int(m.group(1)), int(m.group(2))) if m else None


def test_history_counter_and_the_record_shown(rig):
    r = rig(args=("-t", "14", "-1", "sine:10000:60", "-2", "dc:0"))
    r.settle(2.0)
    r.src(0, "sine:10000:30")                                # the signal gets smaller ...
    time.sleep(0.5)
    assert r.c.config(mode=1) == 0                           # ... and the scope stops: about half a second of the small one is in the history, the large one before it
    time.sleep(0.5)
    for _ in range(2):
        r.c.ui_key(K["MENU-CURSOR"])                         # page 2: History
        time.sleep(0.3)
    r.c.ui_key(K["FN-0"])                                    # BROWSE on: the newest stored record
    time.sleep(0.8)
    s0 = r.shot("hist_newest", assume_frame=True)          # the open menu hides the right border of the grid
    n, total = counter(s0)
    assert total == 512 and n == 512, (n, total)
    assert s0.stats(1, pitch=(40, 50)).vpp_div == pytest.approx(2.4, abs=0.12)           # the small signal
    r.c.ui_key(K["FN-1"])                                    # OLDER -1
    time.sleep(0.6)
    assert counter(r.shot(assume_frame=True))[0] == 511
    for _ in range(40):                                      # BACK 10, forty times: 400 records back
        r.c.ui_key(K["FN-3"])
        time.sleep(0.05)
    time.sleep(0.8)
    s1 = r.shot("hist_old", assume_frame=True)
    n1, _ = counter(s1)
    assert n1 == pytest.approx(111, abs=2), n1
    assert s1.stats(1, pitch=(40, 50)).vpp_div == pytest.approx(4.8, abs=0.15)           # the large signal of before
