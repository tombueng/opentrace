#!/usr/bin/env python3
"""Grab the framebuffer (/dev/fb0) of the running ownd device as PNG: python3 tools/fbgrab.py name"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

import hantek
import ownd_client as oc

ROOT = Path(__file__).resolve().parent.parent


def grab(d, name):
    oc.shell(d, "cat /dev/fb0 > /tmp/fb.raw")
    raw = bytes(oc.read_file(d, "/tmp/fb.raw"))
    a = np.frombuffer(raw[:768000], "<u2").reshape(480, 800).astype(np.uint16)
    r, g, b = (a >> 11) & 31, (a >> 5) & 63, a & 31
    rgb = np.stack([(r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)], -1).astype(np.uint8)
    path = ROOT / "docs" / "story" / "img" / f"{name}.png"
    Image.fromarray(rgb).save(path)
    return path


if __name__ == "__main__":
    print(grab(hantek.HantekDSO(), sys.argv[1] if len(sys.argv) > 1 else "fb_grab"))
