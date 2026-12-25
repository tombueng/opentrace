#!/usr/bin/env python3
"""Bake the static parts of the OpenTrace UI for the device (ui_build/):

    bg.raw         800x480 RGB565: grid, header bar, cards, footer without anything dynamic
    font.bin       font atlas (xs, s, sb, l, m, xl, xxl) with 8-bit alpha
    python3 tools/ui_assets.py [upload]    -> with "upload" to /own/ui/ on the device
"""
import struct
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "docs" / "ui" / "mockups"))
sys.path.insert(0, str(ROOT / "tools"))
import make_mockups as mm   # noqa: E402

OUT = ROOT / "ui_build"
C, F = mm.C, mm.F
LEVEL = -40
TB_LABEL, RATE_LABEL = ("80", "µs"), "2.5 MS/s"      # timebase idx 14, as in tools/ui_live.py


def to565(rgb):
    p = rgb.astype(np.uint16)
    return (((p[..., 0] >> 3) << 11) | ((p[..., 1] >> 2) << 5) | (p[..., 2] >> 3)).astype("<u2").tobytes()


def build_bg():
    cv = mm.Canvas()

    def tab(cv, x):
        cv.rrect(178, 6, 220, 20, 4, C["panel_lo"])
        cv.rrect_outline(178, 6, 220, 20, 4, C["border"])
        cv.text(410, 16, "4k", "sb", C["text"], "lm")
        cv.text(430, 16, "NORMAL", "xs", C["text2"], "lm")
        return 560

    mm.top_bar(cv, "RUN", "", tab, None)
    cv.fill(70, 8, 120, 16, mm.hx("#161D29"))            # space for dot, status and mode (drawn by the device)
    mm.grid(cv)
    # the trigger point marker at the top edge of the grid is drawn by the device (ui.c draw_hmark): it moves with the horizontal position
    # the trigger level marker is drawn by the device (ui.c draw_trig_marker), it is not baked into the background
    # footer
    y, h = mm.BOT_Y + 1, mm.BOT_H - 3
    mm.channel_card(cv, 2, y, 152, h, "1", C["ch1"], "1.00", "V", "DC 10×", "BW FULL")
    mm.channel_card(cv, 158, y, 152, h, "2", C["ch2"], "1.00", "V", "DC 10×", "BW FULL")
    mm.channel_card(cv, 314, y, 36, h, "M", C["math"], "", "", "", "", on=False)
    x = 354
    cv.rrect(x, y, 150, h, 6, C["panel"])
    mm.badge(cv, x + 6, y + 8, 22, "H", mm.hx("#CBD5E1"))
    mm.value_unit(cv, x + 36, y + 26, TB_LABEL[0], TB_LABEL[1], "l", "sb")
    cv.text(x + 142, y + 16, RATE_LABEL, "xs", C["text2"], "rm")
    cv.text(x + 142, y + 29, "0.000 s", "xs", C["text2"], "rm")
    x = 508
    cv.rrect(x, y, 158, h, 6, C["panel"])
    mm.badge(cv, x + 6, y + 8, 22, "T", C["trig"])
    mm.edge_icon(cv, x + 35, y + 13, C["ch1"], True, 11)
    mm.value_unit(cv, x + 52, y + 26, f"{LEVEL / 25:+.2f}", "V", "l", "sb")
    cv.text(x + 150, y + 16, "EDGE", "xs", C["text2"], "rm")
    cv.text(x + 150, y + 29, "DC", "xs", C["text2"], "rm")
    # right column: six cards, static labels
    labels = [(1, "FREQ"), (1, "PK-PK"), (1, "SHAPE"), (2, "FREQ"), (2, "PK-PK"), (2, "SHAPE")]
    for k, (chan, lab) in enumerate(labels):
        yy = mm.SLOT_Y0 + k * mm.SLOT_H
        col = C["ch1"] if chan == 1 else C["ch2"]
        cv.rrect(mm.COL_X, yy, mm.COL_W - 2, mm.SLOT_H - 3, 6, C["panel"])
        cv.fill(mm.COL_X, yy + 8, 3, mm.SLOT_H - 19, col)
        cv.text(mm.COL_X + 10, yy + 15, f"CH{chan} {lab}", "xs", C["text2"], "lm")
    return to565(np.clip(np.round(cv.px), 0, 255))


def build_font():
    names = ["xs", "s", "sb", "l", "m", "xl", "xxl"]
    fonts = [F[n] for n in names]
    hdr = struct.pack("<HH", len(fonts), 0)
    recs, blob = [], bytearray()
    glyph_total = sum(len(f.glyphs) for f in fonts)
    base = len(hdr) + 4 * len(fonts) + 12 * glyph_total
    for f in fonts:
        out = []
        for ch, (a, ox, oy, adv) in f.glyphs.items():
            if a is None:
                w = h = 0
                off = 0
            else:
                h, w = a.shape
                off = base + len(blob)
                blob += bytes(np.round(a * 255).astype(np.uint8).tobytes())
            out.append(struct.pack("<HBBbbBBI", ord(ch), w, h, ox, oy, min(255, adv + f.track), 0, off))
        recs.append(struct.pack("<HBB", len(out), f.cap, f.asc) + b"".join(out))
    return hdr + b"".join(recs) + bytes(blob)


def main():
    mm.load_fonts()
    OUT.mkdir(exist_ok=True)
    (OUT / "bg.raw").write_bytes(build_bg())
    (OUT / "font.bin").write_bytes(build_font())
    print("gebaut:", [(p.name, p.stat().st_size) for p in (OUT / "bg.raw", OUT / "font.bin")])
    if "upload" in sys.argv:
        import hantek, ownd_client as oc
        d = hantek.HantekDSO()
        oc.shell(d, "mkdir -p /own/ui")
        for p in (OUT / "bg.raw", OUT / "font.bin"):
            secs, rounds = oc.write_file(d, f"/own/ui/{p.name}", p.read_bytes())
            print(f"  {p.name}: {p.stat().st_size} B in {secs:.1f} s")


if __name__ == "__main__":
    main()
