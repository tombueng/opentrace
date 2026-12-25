"""Pictures painted on purpose, with known contents, to test the judge itself: a judge that cannot find what was drawn, or finds what was not, is worthless.
Text is drawn from the font atlas, grid and traces from plain formulas; nothing here uses otd."""
import numpy as np

from . import textread as tr
from .displayjudge import BG

CH1 = (248, 212, 56)
CH2 = (32, 208, 232)
TRIG = (248, 136, 56)
PANEL = (16, 24, 32)
BORDER = (32, 48, 64)
DOT = (32, 48, 56)
TEXT = (224, 236, 240)
DIM = (152, 164, 184)


def blank():
    img = np.zeros((480, 800, 3), np.uint8)
    img[:] = BG
    return img


def draw_text(img, font, x, base, string, color=TEXT, bg=None):
    """string in one font, pen at x, baseline row `base`; alpha blended like the firmware does (colour over what is there)"""
    f = next(v for v in tr.fonts() if v.name == font)
    pen = x
    for ch in string:
        g = f.glyphs[ord(ch)]
        if g.alpha is not None:
            ys, xs = base + g.yo, pen + g.xo
            reg = img[ys:ys + g.h, xs:xs + g.w].astype(np.float32)
            a = g.alpha[..., None]
            img[ys:ys + g.h, xs:xs + g.w] = np.clip(reg + (np.array(color, np.float32) - reg) * a, 0, 255).astype(np.uint8)
        pen += g.adv
    return pen


def scope(sig1=None, sig2=None, vdiv_px=50, zero=236, trig_x=334):
    """a scope screen in the colours of the classic scheme: frame, dotted grid (16 x 8 divisions of 40 x 50 px), zero markers, trigger marker, and the bottom
    badges that carry the channel colours. sig1 / sig2 are functions of the column x (0..639) -> row offset in pixels from the zero line (up = negative)"""
    img = blank()
    x0, y0, x1, y1 = 14, 36, 654, 436
    img[y0 - 1, x0 - 1:x1 + 1] = BORDER
    img[y1, x0 - 1:x1 + 1] = BORDER
    img[y0 - 1:y1 + 1, x0 - 1] = BORDER
    img[y0 - 1:y1 + 1, x1] = BORDER
    for gx in range(0, 640, 40):
        img[y0:y1:5, x0 + gx] = DOT
    for gy in range(0, 400, 50):
        img[y0 + gy, x0:x1:5] = DOT
    for ch, color, s in ((1, CH1, sig1), (2, CH2, sig2)):
        if s is None:
            continue
        prev = None
        for x in range(640):
            y = int(round(zero + s(x)))
            lo, hi = (y, y) if prev is None else (min(prev, y), max(prev, y))
            img[max(y0, lo):min(y1, hi + 1), x0 + x] = color
            prev = y
        for r in range(-5, 6):                                  # zero marker at the left edge
            img[zero + r, 1 + (ch - 1) * 6:1 + (ch - 1) * 6 + 6 - abs(r)] = color
    for r in range(0, 9):                                       # trigger point triangle on the top edge
        img[y0 + r, trig_x - (8 - r) // 2:trig_x + (8 - r) // 2 + 1] = TRIG
    # bottom panels with channel badges (the judge takes the channel colours from them)
    for (a, b), color, ch in (((2, 154), CH1, "1"), ((158, 310), CH2, "2"), ((354, 504), (200, 212, 224), "H"), ((508, 666), TRIG, "T")):
        img[443:477, a:b] = PANEL
        img[449:471, a + 6:a + 26] = color
        draw_text(img, "l", a + 11, 466, ch, (8, 12, 16))
    img[443:477, 314:350] = PANEL
    return img
