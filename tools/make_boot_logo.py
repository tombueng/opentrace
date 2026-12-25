#!/usr/bin/env python3
"""Renders the boot logo (the final frame of the start-up animation, 800 x 480) as raw RGB565 little endian: ui_build/boot_logo.rgb565 (768000 bytes).

    python3 tools/make_boot_logo.py

Used by `tools/install.py --install-logo` (written to the "LOGO" NAND partition, which the bootloader shows before the kernel starts) and by
the kernel boot picture. Needs gcc (x86) for the vector renderer target/splash.c."""
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "ui_build" / "boot_logo.rgb565"


def main():
    work = ROOT / "ui_build" / "boot_logo_work"
    work.mkdir(parents=True, exist_ok=True)
    host = work / "splash_host"
    subprocess.run(["gcc", "-O2", "-Wall", "-o", str(host), str(ROOT / "target" / "splash_host.c"), str(ROOT / "target" / "splash.c"), "-I", str(ROOT / "target"), "-lm"], check=True)
    subprocess.run([str(host), "800", "480", "0", str(work / "frame"), "4000"], check=True)
    d = (work / "frame_t4000.ppm").read_bytes()
    parts = d.split(b"\n", 3)
    assert parts[0] == b"P6" and parts[1] == b"800 480"
    rgb = parts[3]
    out = bytearray(800 * 480 * 2)
    for i in range(800 * 480):
        r, g, b = rgb[3 * i], rgb[3 * i + 1], rgb[3 * i + 2]
        struct.pack_into("<H", out, 2 * i, ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3))
    OUT.write_bytes(bytes(out))
    print(f"written {OUT} ({len(out)} bytes)")


if __name__ == "__main__":
    sys.exit(main())
