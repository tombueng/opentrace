#!/usr/bin/env python3
"""Host test for the splash renderer.

 1. regenerate target/splash_data.h
 2. build target/splash_host.c with gcc (x86) and render the animation at several times
 3. compare against the reference frames (rsvg-convert of frames_dark/frame_NN.svg)
 4. write docs/img/splash_t*.png and splash_contact.png
 5. cross-compile target/splash.c for ARM (soft float, freestanding) and check unresolved symbols
"""
import glob
import os
import re
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TGT = os.path.join(ROOT, "target")
WORK = os.path.join(ROOT, "ui_build", "splash")
IMG = os.path.join(ROOT, "docs", "story", "img")
FRAMES = os.path.join(ROOT, "ui_assets", "frames", "frames_dark")
TIMES = [0, 300, 600, 900, 1200, 1500, 1800, 2400]
SIZE = 480


def run(*cmd, **kw):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw)


def q565(a):
    """Quantise an RGB uint8 image to RGB565 and expand again (what the renderer can represent)."""
    a = a.astype(int)
    return np.stack([(a[..., 0] >> 3) * 255 // 31, (a[..., 1] >> 2) * 255 // 63, (a[..., 2] >> 3) * 255 // 31], 2)


def load(path):
    return np.asarray(Image.open(path).convert("RGB")).astype(int)


def render(w, h, extra, prefix, times):
    host = os.path.join(WORK, "splash_host")
    r = subprocess.run([host, str(w), str(h), str(extra), os.path.join(WORK, prefix)] + [str(t) for t in times],
                       capture_output=True, text=True)
    if r.stderr:
        print(r.stderr.strip())
        sys.exit("host render reported errors")
    out = {}
    for t in times:
        p = os.path.join(WORK, "%s_t%04d" % (prefix, t))
        Image.open(p + ".ppm").save(p + ".png")
        out[t] = load(p + ".png")
    return out


def main():
    os.makedirs(WORK, exist_ok=True)
    os.makedirs(IMG, exist_ok=True)
    print(run(sys.executable, os.path.join(HERE, "splash_build.py")).stdout.splitlines()[0])
    run("gcc", "-O2", "-Wall", "-Wextra", "-o", os.path.join(WORK, "splash_host"),
        os.path.join(TGT, "splash_host.c"), os.path.join(TGT, "splash.c"), "-I", TGT)

    ok = True
    imgs = render(SIZE, SIZE, 0, "t480", TIMES + [2600])
    for t in TIMES:
        Image.fromarray(imgs[t].astype("uint8")).save(os.path.join(IMG, "splash_t%04d.png" % t))

    # final image vs the static reference frame
    ref = {}
    for f in sorted(glob.glob(os.path.join(FRAMES, "frame_*.svg"))):
        n = int(re.search(r"frame_(\d+)", f).group(1))
        png = os.path.join(WORK, "ref%02d_%d.png" % (n, SIZE))
        run("rsvg-convert", "-w", str(SIZE), "-h", str(SIZE), f, "-o", png)
        ref[n] = load(png)
    last = max(ref)
    d = np.abs(imgs[2600] - q565(ref[last]))
    d_raw = np.abs(imgs[2600] - ref[last])
    print("final image vs frame_%02d @%d: mean abs diff %.3f (vs RGB565-quantised ref), %.3f (raw ref), "
          "pixels with diff>48: %d" % (last, SIZE, d.mean(), d_raw.mean(), int((d.max(axis=2) > 48).sum())))
    if d.mean() > 0.6:
        ok = False
        print("FAIL: final image deviates from reference")
    if np.abs(imgs[2400] - imgs[2600]).max() != 0:
        print("note: t=2400 differs from final image")

    # every reference frame against our render at the best-matching time
    fine = list(range(0, 2650, 50))
    fi = render(SIZE, SIZE, 0, "fine", fine)
    print("reference frames: best matching t (ms) and mean abs diff")
    prev = -1
    for n in sorted(ref):
        diffs = [(np.abs(fi[t] - q565(ref[n])).mean(), t) for t in fine]
        dm, tm = min(diffs)
        print("  frame_%02d  t=%4d  diff %.2f" % (n, tm, dm))
        if tm < prev:
            ok = False
            print("  FAIL: frame order not monotone in time")
        prev = tm

    # full-screen layout, odd stride: must equal the 480x480 render shifted by 160 px
    full = render(800, 480, 3, "t800", [900, 1500, 2600])
    for t in (900, 1500, 2600):
        a = full[t][:, 160:640]
        b = imgs[t] if t in imgs else None
        if b is not None and np.abs(a - b).max() != 0:
            ok = False
            print("FAIL: 800x480 render (t=%d) differs from the centred 480x480 render" % t)
        bg = full[t][:, :160]
        if not (bg == bg[0, 0]).all():
            ok = False
            print("FAIL: background not uniform")
    Image.fromarray(full[2600].astype("uint8")).save(os.path.join(IMG, "splash_800x480_final.png"))

    # contact sheet
    th, pad = 240, 6
    cols, rows = 4, 2
    sheet = Image.new("RGB", (cols * (th + pad) + pad, rows * (th + pad + 14) + pad), (30, 30, 30))
    dr = ImageDraw.Draw(sheet)
    for i, t in enumerate(TIMES):
        im = Image.fromarray(imgs[t].astype("uint8")).resize((th, th), Image.LANCZOS)
        x, y = pad + (i % cols) * (th + pad), pad + (i // cols) * (th + pad + 14)
        sheet.paste(im, (x, y + 14))
        dr.text((x + 2, y), "t = %d ms" % t, fill=(220, 220, 220))
    sheet.save(os.path.join(IMG, "splash_contact.png"))

    # ARM compile check
    obj = os.path.join(WORK, "splash_arm.o")
    r = subprocess.run(["arm-linux-gnueabi-gcc", "-march=armv5te", "-marm", "-mfloat-abi=soft", "-Os", "-Wall",
                        "-Wextra", "-ffreestanding", "-fno-builtin", "-nostdlib", "-I", TGT, "-c",
                        os.path.join(TGT, "splash.c"), "-o", obj], capture_output=True, text=True)
    if r.returncode or r.stderr.strip():
        ok = False
        print("ARM compile problems:\n" + r.stderr)
    und = run("arm-linux-gnueabi-nm", "-u", obj).stdout.split()
    bad = [u for u in und if re.search(r"memcpy|memset|memmove|__aeabi_f|__aeabi_d|__aeabi_.*div", u)]
    print("ARM undefined symbols: %s" % (und or "none"))
    if bad:
        ok = False
        print("FAIL: forbidden symbols", bad)
    print(run("arm-linux-gnueabi-size", obj).stdout.strip())
    print("RESULT:", "OK" if ok else "FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
