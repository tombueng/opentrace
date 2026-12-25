#!/usr/bin/env python3
"""Measures the front panel input path of otd (docs/ui/input_latency.md): latency from the arrival of a key code to its effect, backlog, polls per second,
reversal of a quickly turned position knob and the menu key.

    python3 tools/input_latency.py host   [--legacy] [--menu N] [--rev A,B]
    python3 tools/input_latency.py device [--legacy] [--menu N] [--rev A,B]

host: starts target/otd/otd_host with -K 5,5 (analog writer on the simulated stage) in tools/work/inputlat_host. device: talks to the running otd over USB; the
position knob is turned only by simulated quadrature codes (link 0x6e op 22, the same path as register 0x0e) and the net result is turned back at the end.
--legacy switches on the previous input path (link 0x6e op 23) for before/after comparison. Nothing here writes to the analog stage by any other
way than the normal knob path (vert.c -> afe_set_pos, behind the gate).
"""
import os as _os
_os.environ.setdefault("OTD_AUTH_DISABLE", "1")      # host build only: the shell / file / quit commands of the link need no pairing token here (docs/host_api.md section 11)
import argparse
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tools" / "tests"))

RIGHT = {0: [41, 45, 40, 44], 1: [120, 124, 121, 125]}
F0_PRESS, F0_RELEASE = 34, 35
KS = ("polls codes burst_max qmax qdrop gap_max_us gap_h0 gap_h1 gap_h2 gap_h3 gap_h4 gap_h5 gap_h6 gap_h7 lat_n lat_sum_us lat_max_us lat_h0 lat_h1 lat_h2 lat_h3 lat_h4 lat_h5 lat_h6 "
      "show_n show_sum_us show_max_us knob_codes steps_in steps_out flushes keys inj caphit batch_max_us drains_draw pass_max_us").split()


class Host:
    def __init__(self):
        from test_otd_host import ASSETS, Client
        d = ROOT / "tools" / "work" / "inputlat_host"
        d.mkdir(parents=True, exist_ok=True)
        for f in d.glob("*"):
            if f.is_file():
                f.unlink()
        sys.path.insert(0, str(ROOT / "tools" / "tests"))
        from test_otd_vertical import cal_file
        (d / "chk1kb").write_bytes(cal_file())
        self.p = subprocess.Popen([str(ROOT / "target" / "otd" / "otd_host"), "-a", str(ASSETS), "-l", "otd.sock", "-t", "14", "-K", "5,5"], cwd=d,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, env={**os.environ, **({"OTD_SLOW_TICK_US": os.environ.get("INLAT_SLOW", "30000")})})
        self.c = Client(d / "otd.sock")
        time.sleep(1.0)

    def req(self, cmd, payload=b""):
        return self.c.request(0x43, cmd, payload)

    def close(self):
        try:
            self.c.request(0x43, 0x7e)
        except Exception:
            pass
        self.p.wait(10)


class Device:
    def __init__(self):
        import hantek
        import ownd_client as oc
        hantek.KICK = True
        self.oc = oc
        self.d = hantek.HantekDSO()
        self.d._flush()

    def req(self, cmd, payload=b""):
        return self.oc._request(self.d, cmd, payload)

    def close(self):
        pass


class Rig:
    def __init__(self, link):
        self.l = link
        self.knob = {}

    def stats(self, reset=False):
        r = self.l.req(0x6e, bytes([21, 1 if reset else 0]))
        n = r[1]
        v = struct.unpack_from("<%dI" % n, r, 2)
        d = dict(zip(KS, v))
        d["legacy"] = r[2 + 4 * n]
        return d

    def legacy(self, on):
        self.l.req(0x6e, bytes([23, 1 if on else 0]))

    def inject(self, codes):
        b = b"".join(struct.pack("<H", c) for c in codes)
        return self.l.req(0x6e, bytes([22]) + b)

    def sta(self):
        p = self.l.req(0x71)
        pos = [struct.unpack("<h", p[272 + 12 * i + 6:272 + 12 * i + 8])[0] for i in range(2)]
        return struct.unpack("<b", p[81:82])[0], pos

    def knob_codes(self, ch, n):
        """n quadrature codes (n < 0: left); the rest position is kept between calls"""
        seq = RIGHT[ch]
        out = []
        k = self.knob.get(ch, 0)
        for _ in range(abs(n)):
            k = (k + (1 if n > 0 else -1)) % 4
            out.append(seq[k])
        self.knob[ch] = k
        return out


def pctl(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(len(v) * p))] if v else 0


def scenario_reversal(rig, ch, a, b, rate, chunk=32):
    """a codes to the right, then b codes to the left, chunks of 4 codes (one detent) at 'rate' codes per second. Measures the position seen over the link."""
    rig.inject(rig.knob_codes(ch, 1))                               # the first code of a knob only sets the rest position
    time.sleep(0.3)
    _, p0 = rig.sta()
    start = p0[ch]
    trace = []
    t0 = time.time()
    t_rev = None
    seq = [(1, a), (-1, b)]
    sent = 0
    for sgn, cnt in seq:
        if sgn < 0 and t_rev is None:
            t_rev = time.time() - t0
        left = cnt
        while left > 0:
            k = min(chunk, left)
            rig.inject(rig.knob_codes(ch, sgn * k))
            left -= k
            sent += sgn * k
            _, p = rig.sta()
            trace.append((time.time() - t0, p[ch], sent))
            time.sleep(max(0.0, k / rate - 0.004))
    t_end = time.time() - t0
    last = (None, None)
    while time.time() - t0 < t_end + 3.0:                           # settle: until the position has not changed for 0.4 s
        _, p = rig.sta()
        tt = time.time() - t0
        trace.append((tt, p[ch], sent))
        if p[ch] != last[1]:
            last = (tt, p[ch])
        elif tt - last[0] > 0.4:
            break
        time.sleep(0.01)
    peak = max(p for _, p, _ in trace)
    t_peak = next(t for t, p, _ in trace if p == peak)
    at_rev = max([p for t, p, _ in trace if t <= t_rev] or [start])
    final = trace[-1][1]
    t_final = last[0]
    return {"start": start, "expected_final": start + a - b, "final": final, "peak": peak, "expected_peak": start + a,
            "steps_after_reversal_in_old_direction": peak - at_rev, "reversal_delay_ms": round((t_peak - t_rev) * 1000),
            "settle_after_last_code_ms": round((t_final - t_end) * 1000), "t_rev_s": round(t_rev, 3)}


def restore(rig, ch, start):
    """turn the knob back to where it was found (the knob forgets its rest position after 1 s without codes: its first code only sets it)"""
    for _ in range(6):
        time.sleep(0.6)
        _, p = rig.sta()
        d = p[ch] - start
        if d == 0:
            return
        rig.inject(rig.knob_codes(ch, 1 if d < 0 else -1))                 # a code that may be swallowed as the rest position
        time.sleep(0.05)
        _, p = rig.sta()
        d = p[ch] - start
        left = abs(d)
        while left > 0:
            k = min(8, left)
            rig.inject(rig.knob_codes(ch, -k if d > 0 else k))
            left -= k
            time.sleep(0.05)


def scenario_menu(rig, n, load=False):
    """n times menu on / off with a press and a release code each; waits for the menu page to change (polling the status) and counts what is lost"""
    lat, lost = [], 0
    page, _ = rig.sta()
    for i in range(n):
        codes = [F0_PRESS, F0_RELEASE]
        if load:
            codes = rig.knob_codes(0, 12) + codes + rig.knob_codes(0, -12)
        t = time.time()
        rig.inject(codes)
        want_open = page < 0
        dt = None
        while time.time() - t < 1.0:
            pg, _ = rig.sta()
            if (pg >= 0) == want_open:
                dt = time.time() - t
                page = pg
                break
        if dt is None:
            lost += 1
            page, _ = rig.sta()
        else:
            lat.append(dt * 1000)
        time.sleep(0.03)
    return {"n": n, "lost": lost, "lat_ms_median": round(pctl(lat, 0.5), 1), "lat_ms_p95": round(pctl(lat, 0.95), 1), "lat_ms_max": round(max(lat or [0]), 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("where", choices=["host", "device"])
    ap.add_argument("--legacy", action="store_true")
    ap.add_argument("--menu", type=int, default=100)
    ap.add_argument("--rev", default="160,96")
    ap.add_argument("--rate", type=float, default=500.0, help="codes per second of the simulated turn")
    ap.add_argument("--ch", type=int, default=0)
    a = ap.parse_args()
    link = Host() if a.where == "host" else Device()
    rig = Rig(link)
    try:
        rig.legacy(a.legacy)
        time.sleep(0.5)
        ra, rb = (int(x) for x in a.rev.split(","))
        st0 = rig.stats(reset=True)
        t0 = time.time()
        time.sleep(2.0)
        st = rig.stats()
        print("idle polls per second:", round(st["polls"] / (time.time() - t0)), "gap max us:", st["gap_max_us"], "pass max us:", st["pass_max_us"], flush=True)
        _, p = rig.sta()
        start = p[a.ch]
        for rate in (a.rate,):
            rig.stats(reset=True)
            r = scenario_reversal(rig, a.ch, ra, rb, rate)
            s = rig.stats()
            print("reversal", a.where, "legacy" if a.legacy else "new", f"rate {rate:.0f} codes/s:", r)
            print("   stats:", {k: s[k] for k in ("polls", "codes", "burst_max", "qmax", "qdrop", "caphit", "gap_max_us", "lat_max_us", "show_max_us", "steps_in", "steps_out", "flushes", "batch_max_us", "pass_max_us")})
            print("   lat hist (<1,<5,<10,<20,<50,<100,>=100 ms):", [s[f"lat_h{i}"] for i in range(7)], "avg us", s["lat_sum_us"] // max(s["lat_n"], 1),
                  " show avg us", s["show_sum_us"] // max(s["show_n"], 1), "gap hist (<2,<5,<10,<20,<50,<100,<200,>=200 ms):", [s[f"gap_h{i}"] for i in range(8)])
        restore(rig, a.ch, start)
        rig.stats(reset=True)
        m = scenario_menu(rig, a.menu)
        s = rig.stats()
        print("menu on/off, idle:", m, "show avg ms", round(s["show_sum_us"] / max(s["show_n"], 1) / 1000, 1), "show max ms", round(s["show_max_us"] / 1000, 1))
        rig.stats(reset=True)
        m = scenario_menu(rig, max(20, a.menu // 4), load=True)
        s = rig.stats()
        print("menu on/off, with knob codes around it:", m, "lat max ms", round(s["lat_max_us"] / 1000, 1))
        restore(rig, a.ch, start)
        _, p = rig.sta()
        print("position at the end:", p[a.ch], "(start", start, ")")
    finally:
        rig.legacy(False)
        link.close()


if __name__ == "__main__":
    main()
