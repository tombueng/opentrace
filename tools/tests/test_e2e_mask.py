"""End-to-end, mask test: the card says pass or fail with counts; the counts must add up to the percentage, and the verdict must follow the signal."""
import re
import time

import pytest

from e2e import textread as tr
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401
from hantek import KEY_INDEX as K

CARD = (352, 374, 644, 426)


def card_text(s):
    return " ".join(x.text for x in tr.read_lines(s.rgb[CARD[1]:CARD[3], CARD[0]:CARD[2]], max_lines=3, max_gap=14)).replace("−", "-")


def arm_mask(r):
    r.c.ui_key(K["MENU-SR"])
    time.sleep(0.3)
    r.c.ui_key(K["FN-1"])                                   # STORE the live record in R1
    time.sleep(0.3)
    r.c.ui_key(K["MENU-SR"])                                # page 2: Mask
    time.sleep(0.3)
    r.c.ui_key(K["FN-0"])                                   # MASK on
    time.sleep(0.3)
    r.c.ui_key(K["FN-MZERO"])


def read_mask(r):
    s = r.shot("mask")
    t = card_text(s)
    m = re.search(r"MASK R1: (PASS|FAIL) ([\d.]+) %.*pass (\d+), fail (\d+) \(([\d.]+) %\)", t)
    return (m, t) if m else None


def test_mask_verdict_follows_the_signal_and_the_counts_add_up(rig):
    r = rig(args=("-t", "14", "-1", "sine:10000:60", "-2", "dc:0"))
    r.settle(1.0)
    arm_mask(r)
    r.src(0, "sine:10000:30")                               # half the amplitude: outside the band around the stored 6 V sine
    got = wait_for(lambda: (x := read_mask(r)) and int(x[0].group(3)) + int(x[0].group(4)) > 300 and x, timeout=30, step=1.0)
    assert got, "no mask card"
    m, t = got
    npass, nfail = int(m.group(3)), int(m.group(4))
    assert m.group(1) == "FAIL" and float(m.group(2)) > 30, t
    assert float(m.group(5)) == pytest.approx(100.0 * nfail / (npass + nfail), abs=0.15), t          # the percentage is what the counts say
    r.src(0, "sine:10000:60")                               # back to the stored signal: the new records pass
    time.sleep(0.5)

    def passing():
        x = read_mask(r)
        return x and int(x[0].group(4)) > 0 and int(x[0].group(3)) > 3 * int(x[0].group(4)) and x
    assert wait_for(passing, timeout=60, step=1.5), read_mask(r)
