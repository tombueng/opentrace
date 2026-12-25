#!/usr/bin/env python3
"""Functional test of otd on the device: STATUS, CONFIG, sleep mode.   python3 tools/otd_check.py [--sleep]"""
import struct
import sys
import time

import hantek
import ownd_client as oc


def status(d):
    r = oc._request(d, 0x71, b"")
    st = {"state": r[0], "flags": r[1], "tb": r[2], "slope": r[3], "level": struct.unpack_from("<h", r, 4)[0],
          "sens": struct.unpack_from("<H", r, 6)[0], "auto": r[8], "mode": r[9],
          "sleep_after_s": struct.unpack_from("<I", r, 10)[0], "idle_s": struct.unpack_from("<I", r, 14)[0],
          "backlight": r[18], "wfm": struct.unpack_from("<I", r, 19)[0], "records": struct.unpack_from("<I", r, 23)[0],
          "period_ns": struct.unpack_from("<I", r, 27)[0], "dac": struct.unpack_from("<H", r, 33)[0]}
    st["asleep"] = bool(st["flags"] & 2)
    st["triggered"] = bool(st["flags"] & 1)
    st["ch"] = []
    for k in range(2):
        f, pp, rms, shape = struct.unpack_from("<QhHB", r, 35 + 13 * k)
        st["ch"].append({"f_hz": f / 1000, "pp": pp, "rms": rms / 100, "shape": shape})
    return st


def config(d, tb=0xFF, slope=0xFF, level=0x7FFF, sens=0xFFFF, auto=0xFF, mode=0xFF, sleep=None):
    p = struct.pack("<BBhHBB", tb, slope, level, sens, auto, mode)
    if sleep is not None:
        p += struct.pack("<I", sleep)
    r = oc._request(d, 0x70, p)
    if r[:1] != b"\x00":
        raise IOError(f"CONFIG rejected: {r.hex()}")


def main():
    hantek.KICK = True
    d = hantek.HantekDSO()
    d._flush()
    s = status(d)
    print("STATUS:", {k: v for k, v in s.items() if k != "ch"}, s["ch"])
    config(d, tb=17, slope=1, level=-40)
    time.sleep(0.5)
    s = status(d)
    print("after CONFIG tb17 falling:", s["tb"], s["slope"], s["level"], "period", s["period_ns"], "ns, records", s["records"])
    config(d, tb=14, slope=0, level=-40)
    time.sleep(0.5)
    s = status(d)
    print("back to tb14 rising:", s["tb"], s["slope"], s["level"], "period", s["period_ns"], "ns, wfm/s", s["wfm"])
    if "--sleep" in sys.argv:
        config(d, sleep=8)
        print("Sleep after 8 s idle ... (STATUS does not count as activity)")
        time.sleep(11)
        s = status(d)
        print("asleep:", s["asleep"], "backlight", s["backlight"], "idle", s["idle_s"], "s")
        config(d)                       # a CONFIG without changes counts as activity and wakes the scope
        time.sleep(0.5)
        s = status(d)
        print("after command: asleep", s["asleep"], "backlight", s["backlight"])
        config(d, sleep=3600)
        print("Sleep timeout back to 3600 s")


if __name__ == "__main__":
    main()
