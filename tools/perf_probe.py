#!/usr/bin/env python3
"""Performance probe for the running otd (read-mostly): wfm/s, insight/overlay cost, CPU share.
    python3 tools/perf_probe.py [--annotate 0|1|2] [--secs 8]
Annotate is switched through link 0x6e op 1 (not stored); the previous mode is restored."""
import re
import struct
import sys
import time

import hantek
import ownd_client as oc
from otd_check import status

hantek.KICK = True


def cpu(d):
    pid = min(oc.shell(d, "pidof otd").split(), key=int)
    s = oc.shell(d, f"cat /proc/{pid}/stat")
    f = s[s.rindex(")") + 2:].split()
    up = float(oc.shell(d, "cat /proc/uptime").split()[0])
    return int(f[11]) + int(f[12]), up


def dump(d):
    r = oc._request(d, 0x6e, b"\x00")
    names = "cost_us cost_max cost_avg ov_cost ov_cost_max plans gen overlap tips_seen".split()
    v = dict(zip(names, struct.unpack("<IIIIIIIiI", r[12:48])))
    v["mode"] = r[3]
    return v


PF = "link polls acq post layers sweep tick meas insight ann ovupd idle loop t_pre t_top t_right t_mid t_copy t_sweep t_real rd clr sw_rows sw_words sw_px sw_er sw_ov pl_occ pl_items pl_place pl_lines itemchk".split()


def perf(d, reset=0):
    r = oc._request(d, 0x6e, bytes([11, reset]))
    n = r[1]
    out = {}
    for i in range(n):
        us, cnt, mx = struct.unpack_from("<QII", r, 2 + 16 * i)
        out[PF[i]] = (us, cnt, mx)
    return out


def fmt_perf(p, secs):
    return "  ".join(f"{k}:{v[0] / 1000 / secs:.0f}ms/s n={v[1] / secs:.0f}/s avg={v[0] / max(v[1], 1):.0f}us max={v[2]}" for k, v in p.items() if v[1])


def measure(d, secs):
    perf(d, 1)
    c0, u0 = cpu(d)
    s0 = status(d)
    w = []
    t0 = time.time()
    while time.time() - t0 < secs:
        time.sleep(1.0)
        w.append(status(d)["wfm"])
    s1 = status(d)
    c1, u1 = cpu(d)
    dm = dump(d)
    pf = perf(d, 0)
    print("  perf:", fmt_perf(pf, u1 - u0))
    rec = s1["records"] - s0["records"]
    return {"wfm_samples": w, "records_per_s": rec / (u1 - u0), "cpu_pct": 100.0 * (c1 - c0) / 100.0 / (u1 - u0), **dm}


def main():
    secs = int(sys.argv[sys.argv.index("--secs") + 1]) if "--secs" in sys.argv else 8
    d = hantek.HantekDSO()
    d._flush()
    old = dump(d)["mode"]
    modes = [int(sys.argv[sys.argv.index("--annotate") + 1])] if "--annotate" in sys.argv else [old]
    s = status(d)
    print("tb", s["tb"], "mode", s["mode"], "annotate was", old)
    for m in modes:
        oc._request(d, 0x6e, bytes([1, m]))
        time.sleep(2)
        print("annotate", m, measure(d, secs))
    oc._request(d, 0x6e, bytes([1, old]))


if __name__ == "__main__":
    main()
