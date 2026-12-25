"""End-to-end, cursors: the lines drawn in the grid (blue vertical T1 / T2, orange horizontal V1 / V2) against the numbers on the cursor card."""
import re
import time

import numpy as np
import pytest

from e2e import displayjudge as dj, textread as tr, truth
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401
from hantek import KEY_INDEX as K

BLUE, ORANGE = (96, 164, 248), (240, 156, 8)


def lines_of(s, color, vertical):
    fr = s.frame
    m = np.abs(s.rgb[fr.y0:fr.y1, fr.x0:fr.x1].astype(int) - np.array(color)).sum(-1) < 24
    cnt = m.sum(0 if vertical else 1)
    idx = np.flatnonzero(cnt >= (60 if vertical else 100))
    groups, cur = [], []
    for i in idx:
        if cur and i - cur[-1] > 2:
            groups.append(cur)
            cur = []
        cur.append(i)
    if cur:
        groups.append(cur)
    return [(fr.x0 if vertical else fr.y0) + float(np.mean(g)) for g in groups]


def test_cursor_lines_match_the_card(rig):
    r = rig(args=("-t", "14", "-1", "sine:10000:60", "-2", "dc:0"))
    r.settle(1.0)
    r.c.ui_key(K["MENU-CURSOR"])
    time.sleep(0.4)
    r.c.ui_key(K["FN-0"])
    time.sleep(0.4)
    r.c.ui_key(K["FN-MZERO"])
    time.sleep(1.2)
    s = r.shot("cursors")
    xs, ys = lines_of(s, BLUE, True), lines_of(s, ORANGE, False)
    assert len(xs) == 2 and len(ys) == 2, (xs, ys)
    tdiv = truth.tdiv_s(14)
    t1, t2 = [(x - s.markers["trig_x"]) / 40.0 * tdiv for x in xs]
    v1, v2 = [(s.markers["zero1"] - y) / 50.0 for y in sorted(ys)]
    card = [x.text for x in tr.read_lines(s.rgb[310:372, 22:236], max_lines=5, max_gap=14)]
    txt = " ".join(card).replace("−", "-")
    m = re.search(r"dt ([\d.]+) (µs|us|ms)", txt)
    dt = float(m.group(1)) * (1e-6 if m.group(2) in ("µs", "us") else 1e-3)
    assert dt == pytest.approx(t2 - t1, rel=0.01), (dt, t2 - t1)
    m = re.search(r"V1 ([+-][\d.]+) V\s+V2 ([+-][\d.]+) V", txt)
    assert m and float(m.group(1)) == pytest.approx(v1, abs=0.05) and float(m.group(2)) == pytest.approx(v2, abs=0.05), (txt, v1, v2)
    m = re.search(r"T1 ([+-]?\d+) us\s+T2 ([+-]?\d+) us", txt)
    assert m and float(m.group(1)) * 1e-6 == pytest.approx(t1, abs=2e-6) and float(m.group(2)) * 1e-6 == pytest.approx(t2, abs=2e-6), (txt, t1, t2)
    m = re.search(r"1/dt ([\d.]+) kHz", txt)
    assert m and float(m.group(1)) * 1e3 == pytest.approx(1 / dt, rel=0.01), txt
