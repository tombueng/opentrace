#!/usr/bin/env python3
"""Make a custom background for the scope from your own picture (docs/ui/themes.md).

    python3 tools/make_bg.py photo.jpg                      # -> ui_build/bg/photo.raw
    python3 tools/make_bg.py photo.png -o mybg.raw --dim 0.3 --blur 4
    python3 tools/install.py --background ui_build/bg/photo.raw      # upload to /own/ui/bg (md5 checked), choose it in the menu: System -> BACKGROUND

The picture is cropped to 800x480 (cover), blurred and darkened so that traces stay readable, and put behind the chrome of the standard
background (ui_build/bg.raw: top bar, cards, bottom strip, grid dots and axes). Only the plain dark areas of the standard background are replaced
by the picture; every pixel that carries chrome is kept. The result is 800x480 RGB565 little endian (768000 bytes). No picture is shipped.
"""
import argparse
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
W, H = 800, 480
GX, GY, GW, GH = 14, 36, 640, 400          # the grid, as in ui.c / tools/ui_assets.py
SCREEN_BG = (0x0A, 0x0D, 0x13)             # the plain colours of the standard background that the picture replaces
GRID_BG = (0x0B, 0x0F, 0x16)


def _w565(rgb):
    r, g, b = rgb
    return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)


def convert(src, chrome=None, dim=0.32, blur=3.0, dim_outside=0.18):
    """picture file -> bytes of the .raw. `chrome` = the standard bg.raw (default ui_build/bg.raw)."""
    from PIL import Image, ImageFilter
    chrome = Path(chrome or ROOT / "ui_build" / "bg.raw")
    base = np.frombuffer(chrome.read_bytes(), "<u2")
    if base.size != W * H:
        raise ValueError(f"{chrome} is not an 800x480 RGB565 background")
    base = base.reshape(H, W)
    im = Image.open(src).convert("RGB")
    k = max(W / im.width, H / im.height)                       # cover: scale up to fill, crop the middle
    im = im.resize((max(W, round(im.width * k)), max(H, round(im.height * k))), Image.LANCZOS)
    x0, y0 = (im.width - W) // 2, (im.height - H) // 2
    im = im.crop((x0, y0, x0 + W, y0 + H))
    if blur > 0:
        im = im.filter(ImageFilter.GaussianBlur(blur))
    a = np.asarray(im).astype(np.float32)
    f = np.full((H, W, 1), dim_outside, np.float32)            # strongly dimmed outside the grid, softer inside
    f[GY:GY + GH, GX:GX + GW] = dim
    a = np.clip(a * f, 0, 255).astype(np.uint16)
    pic = ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)
    plain = (base == _w565(SCREEN_BG)) | (base == _w565(GRID_BG))
    out = np.where(plain, pic, base).astype("<u2")
    return out.tobytes()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", help="PNG or JPG")
    ap.add_argument("-o", "--out", help="output file (default ui_build/bg/<name>.raw)")
    ap.add_argument("--chrome", help="the standard background to put behind the picture (default ui_build/bg.raw)")
    ap.add_argument("--dim", type=float, default=0.32, help="brightness factor inside the grid, 0..1 (default 0.32)")
    ap.add_argument("--blur", type=float, default=3.0, help="blur radius in px (default 3)")
    args = ap.parse_args(argv)
    if not 0 < args.dim <= 1:
        ap.error("--dim must be in (0, 1]")
    out = Path(args.out) if args.out else ROOT / "ui_build" / "bg" / (Path(args.image).stem + ".raw")
    try:
        blob = convert(args.image, args.chrome, args.dim, args.blur)
    except (OSError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(blob)
    print(f"{out} ({len(blob)} B). Upload: python3 tools/install.py --background {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
