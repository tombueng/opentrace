"""End-to-end, spectrum popup: the peak frequencies it prints, the position of the bars it draws and the real frequencies of the sources (the display of
a 512-point FFT: 4.88 kHz per bin at 2.5 MS/s, peaks refined to 1/16 bin)."""
import re
import time

import numpy as np
import pytest

from e2e import displayjudge as dj
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401
from hantek import KEY_INDEX as K

BIN_HZ = 2.5e6 / 512


def open_spectrum(r):
    r.c.ui_key(K["MENU-DISPLAY"])
    time.sleep(0.4)
    r.c.ui_key(K["FN-2"])                       # SPECTRUM
    time.sleep(0.4)
    r.c.ui_key(K["MENU-DISPLAY"])               # close the menu: the popup stays
    time.sleep(1.5)


def popup_box(s):
    """the popup card sits at the upper left of the grid: its first text line says SPECTRUM (the rectangle itself is not told apart from the ticker of
    link commands that floats over the same corner in a remote-driven run)"""
    box = (238, 44, 440, 166)
    head = dj.read_blocks(s.rgb, (box[0] + 4, box[1] + 4, box[2], box[1] + 24), gap=8)
    return box if any(bl.text.strip().upper().startswith("SPECTRUM") for bl in head) else None


@pytest.mark.parametrize("f1,f2", [(100e3, 400e3), (60e3, 250e3), (10e3, 25e3)])
def test_spectrum_peaks_in_text_and_bars(rig, f1, f2):
    r = rig(args=("-t", "14", "-1", f"sine:{f1}:60", "-2", f"sine:{f2}:30"))
    r.settle(1.0)
    open_spectrum(r)
    s = r.shot(f"spectrum_{int(f1/1e3)}_{int(f2/1e3)}")
    box = popup_box(s)
    assert box, "no spectrum popup on the screen"
    a, b, c, d = box
    text = " ".join(x.text for x in dj.tr.read_lines(s.rgb[b + 84:d - 4, a + 10:c - 6], max_lines=3, max_gap=14))
    pk = {int(ch): dj.parse_quantity(f"{v} {u}") for ch, v, u in re.findall(r"CH(\d) peak ([\d.]+) ([kMG]?Hz)", text)}
    assert set(pk) == {1, 2}, text
    for ch, f in ((1, f1), (2, f2)):
        assert pk[ch].value == pytest.approx(f, abs=0.15 * BIN_HZ + 0.5 * pk[ch].lsd), (ch, pk[ch].text, f)
    # the bars: the tallest yellow / cyan column stands at that frequency of the 0 .. 1.25 MHz axis
    sub = s.rgb[b + 20:b + 88, a + 4:c - 4]
    axis_x0, axis_w = 0, sub.shape[1]
    for ch, color, f in ((1, s.colors["1"], f1), (2, s.colors["2"], f2)):
        m = dj.chan_mask(sub, color, 0.6)
        heights = m.sum(0)
        x_peak = int(np.argmax(heights))
        # axis left edge: first column of the popup content; the plot runs to the right edge of the card (minus margins) = 1.25 MHz
        f_x = (x_peak - 6) / (axis_w - 12) * 1.25e6
        assert f_x == pytest.approx(f, abs=0.05 * 1.25e6), (ch, x_peak, f_x, f)
