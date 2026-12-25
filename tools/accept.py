#!/usr/bin/env python3
"""Acceptance test of the measurement chain of the scope without the Hantek program (otd + the gated analog writer), through the link.

    python3 tools/accept.py [--quick]

Needs: both probes on a stable signal (the ESP32 generator, about 10 kHz square, 224 mV at the scope input with x10 probes), the analog writer gate (the script opens
and closes /own/ui/analog.enable itself, shows the warning card), the scope running otd. It switches ranges, coupling and positions (relay changes: about 20 of the 40 per start).
Checks, each with a tolerance, a verdict and the numbers:
  G  gain consistency: AC coupling (no clipping), the peak-to-peak voltage of the same signal on the ranges 4..7 (the 1:25 divider is crossed between 6 and 7), CH1 and CH2   (+-5 %, +-10 % across the divider: counts are few)
  Z  zero: GND coupling, mean in counts on the ranges 3..9 of both channels (+-2 counts)
  P  position: AC coupling, position +-40 counts on the ranges 4..6: the mean follows the position (+-1.5 calibrated counts = raw * zoom / 1024; in GND coupling the position is software only)
  C  coupling: DC mean against AC mean of the signal (AC removes the offset, +-2 counts)
  T  timebase: frequency of the signal on the timebases 12..18 agrees (+-0.1 %) and with the generator's nominal 10 kHz (+-0.2 %)
  X  trigger: stable and triggered at levels around the middle, rising and falling
  N  noise: standard deviation in counts with GND coupling per range (reported; limit 1.5 counts)
Writes docs/acceptance_<date>.md. Nothing is written to the scope other than through the safe paths (afe ops, CONFIG)."""
import json
import sys
import time
from pathlib import Path

import numpy as np

import afe
import hantek
import otd_check
import ownd_client as oc
import tbtrig

hantek.KICK = True
ROOT = Path(__file__).resolve().parent.parent
VB_MV = [2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000]       # mV per division at the scope input
results = []


def rec(code, name, ok, detail):
    results.append({"check": code, "name": name, "ok": bool(ok), "detail": detail})
    print(f"  [{'PASS' if ok else 'FAIL'}] {code} {name}: {detail}", flush=True)


def acquire(d, n=4):
    out = [[], []]
    for _ in range(n):
        info, c1, c2 = tbtrig.acquire(d)
        if c1 is None:
            continue
        out[0].append(c1.astype(float))
        out[1].append(c2.astype(float))
    return [np.concatenate(o) if o else np.zeros(1) for o in out], [o for o in out]


def stats(d, ch, n=4):
    both, per = acquire(d, n)
    x = both[ch]
    lo, hi = np.percentile(x, [1, 99])
    return {"pp": hi - lo, "mean": float(np.mean(x)), "sd": float(np.std(x)), "lo": lo, "hi": hi, "recs": per[ch]}


def freq(d, ch, period_ns):
    """Frequency of the signal from the rising crossings of the middle level, interpolated; median over the records."""
    _, per = acquire(d, 3)
    fs = []
    for x in per[ch]:
        lo, hi = np.percentile(x, [5, 95])
        if hi - lo < 6:
            continue
        mid = (lo + hi) / 2
        above = x > mid
        idx = np.nonzero(~above[:-1] & above[1:])[0]
        if len(idx) < 3:
            continue
        t = idx + (mid - x[idx]) / np.maximum(x[idx + 1] - x[idx], 1e-9)
        fs.append((len(idx) - 1) / ((t[-1] - t[0]) * period_ns * 1e-9))
    return float(np.median(fs)) if fs else None


def read_zoom(d):
    """zoomFactorM1k[2][11] (1/1024) from the calibration file of the scope: calibrated counts = raw counts * zoom / 1024."""
    import struct
    raw = bytes(oc.read_file(d, "/param/sav/chk1kb_091023"))
    z = struct.unpack_from("<22i", raw, 0x899C)
    return [list(z[:11]), list(z[11:])]


def op(d, *p):
    time.sleep(0.15)
    r = afe.op(d, *p)
    if r[0] != 0:
        raise SystemExit(f"STOP: afe op {p} refused: {afe.result(r)}")
    time.sleep(0.45)


def main():
    quick = "--quick" in sys.argv
    d = hantek.HantekDSO()
    d._flush()
    print(afe.WARN)
    oc.shell(d, "touch /own/ui/analog.enable")
    time.sleep(0.8)
    st = afe.state(d)
    if not st["armed"]:
        sys.exit("the analog stage is locked: start the scope with -K (novendor boot) first")
    zoom = read_zoom(d)
    print("zoomFactorM1k CH1", zoom[0], "CH2", zoom[1])
    print("start state:", st)
    if st["relay_changes"] > 16:                       # the writer allows 40 relay changes in any 10 minutes
        print("note: relay changes already used:", st["relay_changes"])
    try:
        # T: timebase (signal present, range 5)
        print("T timebase", flush=True)
        fr = {}
        for tb in (12, 13, 14, 15, 16, 17, 18) if not quick else (13, 15, 17):
            otd_check.config(d, tb=tb)
            time.sleep(1.2)
            s = otd_check.status(d)
            f = freq(d, 0, s["period_ns"])
            fr[tb] = f
        vals = [v for v in fr.values() if v]
        if vals:
            med = float(np.median(vals))
            spread = (max(vals) - min(vals)) / med
            rec("T", "frequency agrees across timebases", spread <= 0.001, f"{', '.join(f'tb{k}={v / 1000:.4f} kHz' for k, v in fr.items() if v)}; spread {spread * 100:.3f} % (limit 0.1 %)")
            rec("T", "frequency against the generator's nominal 10 kHz", abs(med / 10000 - 1) <= 0.002, f"median {med:.1f} Hz ({(med / 10000 - 1) * 100:+.3f} %, limit +-0.2 %)")
        else:
            rec("T", "frequency", False, "no timebase gave a measurable period")
        otd_check.config(d, tb=14)
        # X: trigger stability
        print("X trigger", flush=True)
        s0 = stats(d, 0)
        mid = int(round((s0["lo"] + s0["hi"]) / 2))
        amp = int(s0["pp"])
        for slope in (0, 1):
            ok_levels, pos_sd = [], []
            for off in (-amp // 3, 0, amp // 3):
                otd_check.config(d, tb=14, slope=slope, level=mid + off, auto=0)
                time.sleep(0.9)
                trig = 0
                pos = []
                for _ in range(8):
                    info, c1v, _c2 = tbtrig.acquire(d)
                    if c1v is None:
                        continue
                    if info["status"] & 0x40:
                        trig += 1
                        x = c1v.astype(float)
                        lo_, hi_ = np.percentile(x, [5, 95])
                        m = (lo_ + hi_) / 2
                        sgn = x[:-1] < m if slope == 0 else x[:-1] > m
                        cross = np.nonzero(sgn & ((x[1:] >= m) if slope == 0 else (x[1:] <= m)))[0]
                        near = cross[np.argmin(np.abs(cross - 2022))] if len(cross) else None
                        if near is not None:
                            pos.append(near)
                ok_levels.append(trig)
                if len(pos) > 2:
                    pos_sd.append(float(np.std(pos)))
            rec("X", f"{'falling' if slope else 'rising'} edge triggers at three levels", all(t >= 6 for t in ok_levels), f"triggered records out of 8 at levels -/0/+: {ok_levels}; crossing position sd {', '.join(f'{v:.2f}' for v in pos_sd)} samples")
        otd_check.config(d, tb=14, slope=0, level=0, auto=1)
        # C, G, P: AC coupling (the signal has a DC offset of about +39 counts: DC would clip it on the range 4)
        print("C coupling, G gain consistency, P position (AC)", flush=True)
        dc = [stats(d, ch)["mean"] for ch in (0, 1)]
        for ch in (0, 1):
            op(d, 6, ch, 1)                                                # DC -> AC
        ac = [stats(d, ch)["mean"] for ch in (0, 1)]
        for ch in (0, 1):
            rec("C", f"CH{ch + 1} AC removes the DC offset", abs(ac[ch]) <= 2.0 and abs(dc[ch] - ac[ch]) > 3.0, f"DC mean {dc[ch]:+.1f} counts, AC mean {ac[ch]:+.1f} counts")
        pp = {}
        for ch in (0, 1):
            for vb in (4, 5, 6, 7):
                op(d, 5, ch, vb, 0)
                time.sleep(0.4)
                s_ = stats(d, ch, 6)
                pp[(ch, vb)] = s_["pp"] * zoom[ch][vb] / 1024 * VB_MV[vb] / 25.0       # calibrated counts
        for ch in (0, 1):
            ref = pp[(ch, 5)]
            for vb in (4, 6, 7):
                tol = 0.10 if vb == 7 else 0.05
                err = pp[(ch, vb)] / ref - 1
                rec("G", f"CH{ch + 1} range {vb} vs range 5", abs(err) <= tol, f"{pp[(ch, vb)]:.1f} mV vs {ref:.1f} mV ({err * 100:+.1f} %, limit +-{tol * 100:.0f} %)")
        c1, c2 = pp[(0, 5)], pp[(1, 5)]
        rec("G", "CH1 vs CH2 on range 5", abs(c1 / c2 - 1) <= 0.06, f"{c1:.1f} mV vs {c2:.1f} mV ({(c1 / c2 - 1) * 100:+.1f} %)")
        if not quick:
            for ch in (0, 1):
                for vb in (4, 5, 6):
                    op(d, 5, ch, vb, 0)
                    base_m = stats(d, ch)["mean"]
                    for p in (40, -40):
                        op(d, 8, ch, p & 0xFF, (p >> 8) & 0xFF)
                        m_raw = stats(d, ch)["mean"] - base_m
                        m = m_raw * zoom[ch][vb] / 1024                                  # calibrated counts
                        rec("P", f"CH{ch + 1} range {vb} position {p:+d}", abs(m - p) <= 1.5, f"mean moved {m_raw:+.1f} raw = {m:+.1f} calibrated counts (zoom {zoom[ch][vb]}/1024)")
                    op(d, 8, ch, 0, 0)
        for ch in (0, 1):
            op(d, 5, ch, 5, 0)
            op(d, 8, ch, 0, 0)
        # Z, P, N: GND coupling
        print("Z zero / P position / N noise (GND)", flush=True)
        for ch in (0, 1):
            op(d, 6, ch, 2)                                                # AC -> GND
            for vb in (3, 4, 5, 6, 7, 8, 9):
                op(d, 5, ch, vb, 0 if vb != 3 else 0)
                s = stats(d, ch)
                rec("Z", f"CH{ch + 1} range {vb} ({VB_MV[vb]} mV/div) zero", abs(s["mean"]) <= 2.0, f"mean {s['mean']:+.2f} counts")
                rec("N", f"CH{ch + 1} range {vb} noise", s["sd"] <= 1.5, f"sd {s['sd']:.2f} counts")
            op(d, 5, ch, 5, 0)
            op(d, 6, ch, 1)
            op(d, 6, ch, 0)                                                # AC then DC again
    finally:
        try:
            oc.shell(d, "rm -f /own/ui/analog.enable /own/ui/raw.enable")
        except Exception as e:
            print("could not close the gate:", e)
    fails = [r for r in results if not r["ok"]]
    stamp = time.strftime("%Y%m%d")
    lines = [f"# Acceptance of the measurement chain, {time.strftime('%Y-%m-%d %H:%M')}", "", f"{len(results) - len(fails)} of {len(results)} checks passed.", "",
             "| Check | Name | Result | Detail |", "|---|---|---|---|"]
    lines += [f"| {r['check']} | {r['name']} | {'PASS' if r['ok'] else '**FAIL**'} | {r['detail']} |" for r in results]
    (ROOT / "docs" / f"acceptance_{stamp}.md").write_text("\n".join(lines) + "\n")
    (ROOT / "docs" / f"acceptance_{stamp}.json").write_text(json.dumps(results, indent=1))
    print(f"\n{len(results) - len(fails)} of {len(results)} checks passed; docs/acceptance_{stamp}.md written")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
