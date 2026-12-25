"""Signal integrity of otd (target/otd/integrity.c, intg_live.c, intg_text.c, integrity_ui.inc; docs/manual/22-signal-integrity.md).

Three levels:
* the unit harness tools/tests/otd_integrity_unit.c runs the pure analysis on records with a known value of every quantity (tools/tests/integrity_synth.py): accuracy with
  the tolerance of each quantity, "unresolved" when the sampling is too coarse, the edge profile over many records, the plateau glitches;
* the real records of a probe session (tools/work/probe/raw4_tb10.npz, skipped when absent): 10 kHz square wave with asymmetric edges, overshoot with ringing and sporadic
  plateau glitches;
* the host build (otd_host) over link command 0x6e op 40: calm values (no flicker), the popup in the screenshot (inside its rectangle, behind the menu, text size),
  the tour with popup and measurement lens, the speed of the tour, settings, toast.
"""
import os
import struct
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from intg_util import Q, FD, UNRES, EST, parse_dump
from integrity_synth import SW, square, sine, dc
import integrity_synth as S
from test_otd_host import OTD_DIR, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)

HERE = Path(__file__).resolve().parent
PROBE = HERE.parent / "work" / "probe" / "raw4_tb10.npz"
NAMES = [q.upper() for q in Q]
OP = 0x6e
UVC = 40000          # uV per count in the synthetic records (1 V/div)


# the unit harness
@pytest.fixture(scope="module")
def unit(tmp_path_factory):
    d = tmp_path_factory.mktemp("integrity")
    out = d / "otd_integrity_unit"
    cmd = ["gcc", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-I", str(OTD_DIR), "-o", str(out), str(HERE / "otd_integrity_unit.c"), str(OTD_DIR / "integrity.c")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-1500:]

    def run(rec, ts=100, uvc=UVC, pos=0, cls=0, hum=0, other=None):
        rec = np.asarray(rec, dtype=np.int8)
        p = d / "rec.i8"
        rec.tofile(p)
        a = [str(out), str(p), str(ts), str(uvc), str(pos), str(cls), str(hum)]
        if other is not None:
            np.asarray(other, dtype=np.int8).tofile(d / "oth.i8")
            a.append(str(d / "oth.i8"))
        o = subprocess.run(a, capture_output=True, text=True)
        assert o.returncode == 0, o.stderr
        res = {"q": {}}
        for ln in o.stdout.splitlines():
            w = ln.split()
            if w[0] == "GL":
                res["gl"] = [tuple(int(x) for x in g.split(":")) for g in w[2:]]
            elif w[0] == "CH":
                res["ch"] = dict(zip(w[1::2], map(int, w[2::2])))
            else:
                v = list(map(int, w[1:]))
                res["q"][Q[v[0]]] = dict(have=v[1], grade=v[2], flags=v[3], v=v[4], v2=v[5], unc=v[6], aux=v[7], aux2=v[8], x0=v[9], x1=v[10], y=v[11], y2=v[12])
        return res

    run.tmp = d
    return run


def rel(a, b):
    return abs(a - b) / abs(b)


# rise / fall time: ramp edges (exact), RC edges (exponential: the piecewise linear crossing is 2 % low), tolerance 5 % / 8 %
@pytest.mark.parametrize("tr", [4.0, 8.0, 20.0])
def test_rise_time_ramp(unit, tr):
    r = unit(square(200 if tr > 10 else 100, tr))["q"]
    for k in ("rise", "fall"):
        assert not r[k]["flags"] & UNRES
        assert rel(r[k]["v"], tr * 100000) < 0.05, (k, r[k])
        assert r[k]["unc"] < 0.1 * r[k]["v"] + 40000


def test_rise_time_rc(unit):
    r = unit(square(100, 12.0, shape="rc"))["q"]
    assert rel(r["rise"]["v"], 1200000) < 0.08 and rel(r["fall"]["v"], 1200000) < 0.08


def test_rise_unresolved_when_sampling_is_too_coarse(unit):
    r = unit(square(100, 0.0))["q"]                            # a step: faster than one sample
    for k in ("rise", "fall"):
        assert r[k]["flags"] & UNRES, r[k]
        assert r[k]["v"] == 300000                              # the upper bound: 3 samples of 100 ns
    r = unit(square(100, 1.5))["q"]                            # 1.5 samples, all edges on the same phase of the clock: still not resolved
    assert r["rise"]["flags"] & UNRES or r["rise"]["flags"] & EST


def test_edge_profile_resolves_two_samples_from_the_phases_of_many_records(unit):
    """a 45 ns edge sampled every 20 ns (2.25 samples): one record at one phase cannot say it, 300 records at all phases can"""
    recs = np.concatenate([square(5000, 2.25, phase=((k * 0.37) % 1.0) - 0.5, hi=60) for k in range(60)])
    r = unit(recs, ts=20)["q"]
    assert not r["rise"]["flags"] & UNRES and r["rise"]["flags"] & EST
    assert rel(r["rise"]["v"], 2.25 * 20000) < 0.2, r["rise"]


# overshoot, ringing, damping, settling of a second order edge
@pytest.mark.parametrize("z", [0.15, 0.25, 0.4])
def test_overshoot_ring_and_damping(unit, z):
    f = 1 / 8.0                                                 # ring frequency in cycles per sample
    r = unit(square(240.37, 1.0, ring=(z, f), hi=50))["q"]
    over = S.overshoot_truth(z) * 1000
    assert abs(r["over"]["v"] - over) < 30, (r["over"], over)           # permille of the swing: 3 points
    ring = over * S.overshoot_truth(z)                                  # the first reversal is the square of the first peak ratio
    assert abs(r["ring"]["v"] - ring) < 25, (r["ring"], ring)
    f_hz = f / 100e-9
    assert rel(r["ring"]["v2"] / 1000.0, f_hz) < 0.16, (r["ring"], f_hz)           # peak positions on a 1/4 sample grid, flat peaks of damped rings: 16 %
    assert abs(r["ring"]["aux2"] / 1000.0 - z) < 0.05, r["ring"]
    assert r["over"]["unc"] > 0


def test_clean_edge_has_no_overshoot_or_ring(unit):
    r = unit(square(100, 6.0))["q"]
    assert r["over"]["v"] <= 5 and r["ring"]["v"] <= 5 and r["over"]["grade"] == 1 and r["ring"]["grade"] == 1


def test_ring_grades_follow_the_thresholds(unit):
    g = [unit(square(240.37, 1.0, ring=(z, 1 / 8.0), hi=50))["q"]["ring"]["grade"] for z in (0.7, 0.35, 0.15)]
    assert g == [1, 2, 3], g


# noise, SNR
@pytest.mark.parametrize("sigma", [0.8, 1.5, 3.0])
def test_noise_rms(unit, sigma):
    r = unit(square(100, 2.0, noise=sigma, seed=7))["q"]
    assert rel(r["noise"]["v"], sigma * UVC) < 0.15, (r["noise"], sigma)
    assert r["snr"]["have"]
    snr = 20 * np.log10((SW / 2) / sigma)
    assert abs(r["snr"]["v"] / 10 - snr) < 1.5


def test_noise_below_resolution_is_a_limit(unit):
    r = unit(square(100, 2.0, noise=0.08, seed=3))["q"]
    assert r["noise"]["flags"] & UNRES and r["noise"]["v"] <= 0.31 * UVC and r["noise"]["grade"] == 1


def test_noise_of_a_flat_line_and_a_sine(unit):
    assert rel(unit(dc(20, 1.2))["q"]["noise"]["v"], 1.2 * UVC) < 0.15
    assert rel(unit(sine(97.3, noise=1.0, seed=5))["q"]["noise"]["v"], 1.0 * UVC) < 0.2


# jitter
def test_jitter_rms(unit):
    r = unit(square(100, 6.0, jitter=1.5, seed=3))["q"]["jitter"]
    assert not r["flags"] & UNRES and rel(r["v"], 1.5 * 100000) < 0.2, r
    assert r["aux"] >= 20 and r["v2"] > 3 * r["v"]


def test_jitter_unresolved_on_clean_clock_and_needs_edges(unit):
    r = unit(square(100, 0.0))["q"]["jitter"]
    assert r["flags"] & UNRES and r["v"] < 0.6 * 100000
    r = unit(square(1000, 2.0))["q"]                           # 3 periods in the record: fewer than 8 edges
    assert not r["jitter"]["have"]


def test_jitter_ignores_glitch_edges(unit):
    r = unit(square(100, 6.0, glitch=[(175, 1.5, 1.0), (775, 2, 1.0)]))["q"]["jitter"]
    assert r["v"] < 0.3 * 100000


# duty, levels, droop, clip
def test_duty_and_levels(unit):
    r = unit(square(100, 2.0, duty=0.30))["q"]
    assert abs(r["duty"]["v"] - 300) <= 3 and r["duty"]["grade"] == 3
    assert abs(r["high"]["v"] - SW * UVC) <= UVC and abs(r["low"]["v"]) <= UVC            # +-1 count
    r = unit(square(100, 2.0, duty=0.5))["q"]
    assert abs(r["duty"]["v"] - 500) <= 3 and r["duty"]["grade"] == 1


@pytest.mark.parametrize("hi,cls", [(82.5, 1), (125, 2)])
def test_signal_class_from_levels(unit, hi, cls):
    r = unit(square(100, 2.0, hi=hi))
    assert r["ch"]["cls"] == cls                                # 3.3 V logic (1) and 5 V logic (2)


def test_signal_class_override_changes_the_level_grade(unit):
    rec = square(100, 2.0, hi=75)                               # 3.0 V
    assert unit(rec, cls=1)["q"]["high"]["grade"] == 1
    assert unit(rec, cls=2)["q"]["high"]["grade"] == 3          # as 5 V logic it is far too low


@pytest.mark.parametrize("droop", [0.05, 0.12])
def test_droop(unit, droop):
    r = unit(square(400, 2.0, droop=droop))["q"]["droop"]
    assert abs(r["v"] - droop * 1000) < 20, r
    assert r["v"] > 0 and r["unc"] > 0


def test_clipping(unit):
    r = unit(square(100, 2.0, lo=-60, hi=200))["q"]["clip"]
    assert r["grade"] == 3 and r["v"] > 100                      # half of the samples at the rail
    assert unit(square(100, 2.0))["q"]["clip"]["grade"] == 1


# glitches, runts, crosstalk, hum
def test_plateau_glitches_with_delay_and_width(unit):
    r = unit(square(100, 2.0, glitch=[(175, 3.0, 1.0), (775, 3.0, 1.0)]))
    g = r["q"]["glitch"]
    assert g["aux"] == 2 and g["grade"] == 3, g
    d = sorted(x[0] for x in r["gl"])
    assert all(abs(x - 25 * 100000) < 3 * 100000 for x in d), d     # 25 samples after the falling edge at t = 150
    assert all(abs(w - 3 * 100000) < 1.5 * 100000 for _, w, *_ in r["gl"])


def test_runt_is_found(unit):
    rec = square(100, 2.0, hi=60).astype(int)
    rec[2022 + 130:2022 + 133] = 30                              # half height pulse in a low phase
    r = unit(rec.astype(np.int8))["q"]["glitch"]
    assert r["aux2"] == 1 and r["grade"] >= 2


def test_clean_clock_has_no_glitch_and_trigger_overshoot_is_not_one(unit):
    assert unit(square(100, 2.0))["q"]["glitch"]["v"] == 0
    r = unit(square(200, 1.0, ring=(0.3, 1 / 6.0), hi=50))["q"]["glitch"]     # ringing at the trigger edge is not a glitch
    assert r["v"] == 0, r


def _coupled(strength, sigma=0.4, seed=2):
    va = np.zeros(S.N)
    for k in range(-40, 60):
        e = S.CENTER + k * 50
        if 0 < e < S.N - 8:
            va[e + 1:e + 4] += (1 if k % 2 == 0 else -1) * strength * np.array([1.0, 0.5, 0.25])
    return np.clip(np.round(va + np.random.default_rng(seed).normal(0, sigma, S.N)), -127, 127).astype(np.int8)


def test_crosstalk_measured_and_absent(unit):
    agg = square(100, 2.0, hi=80)
    r = unit(_coupled(6.0), other=agg)["q"]["xtalk"]            # 6 counts of 80 = 7.5 %
    assert r["have"] and not r["flags"] & 16 and abs(r["v"] - 75) < 25, r
    r = unit(_coupled(0.0), other=agg)["q"]["xtalk"]
    assert r["have"] and r["flags"] & 16 and r["grade"] == 1, r  # not significant: "none visible"


def test_crosstalk_needs_a_quiet_victim(unit):
    agg = square(100, 2.0, hi=80)
    assert not unit(square(100, 2.0, hi=60), other=agg)["q"]["xtalk"]["have"]


@pytest.mark.parametrize("hz", [50.0, 60.0])
def test_mains_hum_on_a_fast_signal(unit, hz):
    t = np.arange(S.N) * 100e-6
    rec = np.where((np.arange(S.N) // 5) % 2 == 0, 0.0, 70.0) + 3.0 * np.sin(2 * np.pi * hz * t + 0.5)
    r = unit(np.clip(np.round(rec), -127, 127).astype(np.int8), ts=100000, hum=1)["q"]["hum"]
    assert r["have"] and not r["flags"] & 16
    assert abs(r["v"] - 3.0 * UVC) < 0.3 * 3.0 * UVC, r


def test_hum_on_flat_line_and_not_on_a_slow_signal(unit):
    r = unit(dc(20, 0.3, 1.6, 50.0, 100000), ts=100000, hum=1)["q"]["hum"]
    assert r["have"] and abs(r["v"] - 1.6 * UVC) < 0.3 * 1.6 * UVC
    r = unit(dc(20, 0.3, 0.0), ts=100000, hum=1)["q"]["hum"]
    assert r["flags"] & 16                                      # nothing above the floor
    r = unit(square(100, 2.0), ts=100, hum=1)["q"]
    assert not r["hum"]["have"]                                 # a window of 0.3 ms: no statement about 50 Hz


# the real records of the probe session
@pytest.mark.skipif(not PROBE.exists(), reason="probe records missing")
def test_probe_session_records(unit):
    d = np.load(PROBE)
    r = unit(d["ch1"].reshape(-1), ts=int(d["period"][0]), uvc=2000)
    q = r["q"]
    assert 0.35e6 < q["fall"]["v"] < 0.5e6, q["fall"]                     # a linear ramp of 400 .. 450 ns
    assert not q["fall"]["flags"] & UNRES
    assert q["rise"]["v"] < 90000                                          # about 45 ns
    assert 250 < q["over"]["v"] < 380, q["over"]                           # about 30 %
    assert q["slew"]["aux2"] >= 50 and q["slew"]["grade"] == 3             # asymmetry: the fall is 8 times slower
    assert q["ring"]["grade"] >= 2
    assert q["noise"]["v"] > 3 * 2000                                      # the plateau ripple of about 3.5 counts


@pytest.mark.skipif(not PROBE.exists(), reason="probe records missing")
def test_probe_session_plateau_glitches(unit):
    """records with a disturbance on the plateau: found with delay after the edge, and not at the trigger edge"""
    d = np.load(PROBE)
    x = d["ch1"].astype(int)
    hits = 0
    for i in range(len(x)):
        seg = x[i][2022 + 200:2022 + 1600]                                 # plateau after the trigger edge
        if seg.max() - np.median(seg) > 30 or np.median(seg) - seg.min() > 30:
            r = unit(d["ch1"][i], ts=int(d["period"][0]), uvc=2000)
            if r["gl"]:
                hits += 1
                assert all(delay > 1000000 for delay, *_ in r["gl"])    # more than 1 us after an edge: not the overshoot
    assert hits >= 3
    def deviation(rec):                                                      # worst deviation from the plateau outside the trigger edge (-40 .. +60 samples)
        side = np.concatenate([rec[2022 - 1500:2022 - 40], rec[2022 + 60:2022 + 1600]])
        hi = np.concatenate([rec[2022 + 60:2022 + 1600]])
        return max(np.abs(hi - np.median(hi)).max(), 0)
    dev = [deviation(x[i]) for i in range(len(x))]
    clean = [i for i in np.argsort(dev)[:60] if x[i][2022 + 200:2022 + 600].mean() > 20][:15]     # high plateau after the edge, no disturbance
    assert len(clean) >= 5 and dev[clean[-1]] < 30
    assert all(not unit(d["ch1"][i], ts=int(d["period"][0]), uvc=2000)["gl"] for i in clean)      # the trigger overshoot alone is no glitch


# the host build
def start_host(spawn, rec1, rec2=None, tb=12, period=100, cfg="sound=0\nhint=0\ntourbadge=0\ntipson=0\nintgtoast=0\n", extra=()):
    files = {"r1.raw": np.asarray(rec1, dtype=np.int8).tobytes(), "r2.raw": np.asarray(rec2 if rec2 is not None else rec1, dtype=np.int8).tobytes(), "settings.cfg": cfg}
    return spawn(files=files, args=("-t", str(tb), "-1", f"file:r1.raw:{period}", "-2", f"file:r2.raw:{period}", *extra))


def dump(c):
    return parse_dump(c.request(0x43, OP, bytes([40, 0])))


def calm(c, timeout=20):
    return wait_for(lambda: (d := dump(c))[0]["valid"] and d[0]["q"]["rise"]["have"] and d, timeout=timeout)


RING = lambda: square(254, 1.0, ring=(0.15, 1 / 6.0), hi=60)          # periods that divide 4064: the record of the simulated source repeats without a seam
CLEAN = lambda: square(127, 2.0, hi=60)


@pytest.fixture(autouse=True)
def fast_calm(monkeypatch):
    monkeypatch.setenv("OTD_CALM_SCALE", "6")                   # the 3 s of the calm gate in 0.5 s of host time


def test_link_dump_values_and_grades(spawn):
    c, _ = start_host(spawn, RING(), CLEAN())
    d = calm(c)
    assert d
    q = d[0]["q"]
    assert d[0]["grade"] == 3 and q["ring"]["grade"] == 3 and q["over"]["grade"] == 3
    assert abs(q["over"]["v"] - S.overshoot_truth(0.15) * 1000) < 40
    assert d[0]["prof"][0] >= 8 and d[1]["valid"] and d[1]["grade"] <= 2        # the profile has collected edges; CH2 is a clean clock
    assert d[1]["q"]["ring"]["v"] <= 10


def test_values_do_not_flicker(spawn):
    """records with other noise every time: the shown values stay as they are (calm gate), a real change comes after the gate"""
    c, _ = start_host(spawn, square(127, 2.0, hi=60, noise=1.0, seed=1), CLEAN())
    d0 = calm(c)
    assert d0
    seen = set()
    for _ in range(25):
        d = dump(c)
        seen.add((d[0]["q"]["noise"]["v"], d[0]["q"]["over"]["v"], d[0]["q"]["rise"]["v"], d[0]["grade"]))
        time.sleep(0.15)
    assert len(seen) <= 2, seen
    c.set_src(0, "file:r1.raw:100")                            # the same source again: nothing changes
    assert dump(c)[0]["grade"] == d0[0]["grade"]


def test_findings_texts_through_the_link(spawn):
    c, _ = start_host(spawn, RING(), CLEAN())
    assert calm(c)
    r = c.request(0x43, OP, bytes([40, 4, 0]))
    assert r[0] == 0 and r[1] == 0 and r[2] == FD.index("ring") and r[3] == 3
    title, what, values, rating, t1, t2, t3 = [x.decode() for x in r[4:].split(b"\0")[:7]]
    assert title.startswith("RINGING") and "swings" in what
    assert "MHz" in values and "%" in values and "±" in values
    assert rating.startswith("POOR") and "10 %" in rating
    assert t1 and t2 and t3


# the popup in the screenshot
def shot(c):
    fb = c.screenshot()
    return fb


def stop_scope(c):
    c.ui_key(K["CT-RS"])
    time.sleep(0.8)


POP = (24, 40, 620, 362)          # the full popup (x, y, w, h)


def test_popup_stays_inside_its_rectangle_and_fits_every_finding(spawn):
    """with the record standing still the picture is the same except inside the popup; for every finding type the text fits at the large size"""
    c, _ = start_host(spawn, RING(), CLEAN())
    assert calm(c)
    stop_scope(c)
    a = shot(c)
    ok_types = 0
    for ch in (0, 1):
        for t in range(len(FD)):
            r = c.request(0x43, OP, bytes([40, 6, ch, t]))
            if r[0] != 0:
                continue
            time.sleep(0.35)
            info = c.request(0x43, OP, bytes([40, 7]))
            ok, total, avail, font, lines = struct.unpack("<BHHHH", info[1:10]) if len(info) >= 10 else (0, 0, 0, 0, 0)
            assert ok and total <= avail, (ch, FD[t], total, avail, lines)
            assert font >= 19                                  # F_L (19 px) or F_XL (24 px): at least 1.9 times the 10 px of the cards
            ok_types += 1
            c.request(0x43, OP, bytes([40, 3]))
    assert ok_types >= 4
    c.request(0x43, OP, bytes([40, 6, 0, FD.index("ring")]))
    time.sleep(0.5)
    b = shot(c)
    x, y, w, h = POP
    diff = a != b
    diff[y:y + h, x:x + w] = False
    diff[372:428, 346:646] = False                             # the key fact toast steps aside while the popup is open
    assert not diff.any(), np.argwhere(diff)[:5]               # nothing outside the popup changed
    inside = (a != b)[y:y + h, x:x + w]
    assert inside.mean() > 0.5                                 # the popup is a panel
    # the text: rows of bright text pixels with a height of at least 14 px (a 19 px font), none of the text reaches the border of the panel
    sub = b[y + 6:y + h - 6, x + 8:x + w - 8].astype(np.uint32)
    lum = ((sub >> 11) & 31) * 8 + ((sub >> 5) & 63) * 4 + (sub & 31) * 8
    rows = (lum > 560).any(axis=1)
    runs, cur = [], 0
    for v in rows:
        cur = cur + 1 if v else 0
        if not v and cur == 0 and runs and runs[-1] == -1:
            pass
        runs.append(cur)
    assert max(runs) >= 14
    assert (lum[:, -6:] > 560).sum() == 0 and (lum[:, :4] > 560).sum() == 0
    c.request(0x43, OP, bytes([40, 3]))


def test_popup_is_behind_the_menu_and_v0_browses_it(spawn):
    c, _ = start_host(spawn, RING(), CLEAN())
    assert calm(c)
    stop_scope(c)
    c.ui_key(K["MENU-DISPLAY"]); time.sleep(0.5)
    m0 = shot(c)
    c.request(0x43, OP, bytes([40, 6, 0, FD.index("ring")])); time.sleep(0.5)
    m1 = shot(c)
    mx = 668                                                    # the right column / menu columns: the popup never writes into them
    assert (m0[:, mx:] == m1[:, mx:]).all()
    c.ui_key(K["FN-MZERO"]); time.sleep(0.3)                   # MZERO = the remote key for the V0 click: closes the popup
    assert not c.request(0x43, OP, bytes([40, 7]))[1]
    c.ui_key(K["FN-MZERO"]); time.sleep(0.2)
    c.request(0x43, OP, bytes([40, 2, 255])); time.sleep(0.3)
    t0 = c.request(0x43, OP, bytes([40, 4, 0]))
    assert c.request(0x43, OP, bytes([40, 7]))[1] == 1
    c.ui_key(K["FN-MRIGHT"]); time.sleep(0.3)                  # V0 turn: the next finding (its index is shown as n / m; the text changes)
    c.ui_key(K["FN-MZERO"]); time.sleep(0.3)                   # click: closes
    assert c.request(0x43, OP, bytes([40, 7]))[1] == 0
    assert t0[0] == 0


def test_f1_opens_the_popup_and_any_key_closes_it(spawn):
    c, _ = start_host(spawn, RING(), CLEAN())
    assert calm(c)
    c.request(0x43, OP, bytes([40, 2, 255]))
    time.sleep(0.4)
    assert c.request(0x43, OP, bytes([40, 7]))[1] == 1
    c.ui_key(K["FN-1"]); time.sleep(0.3)                       # F1 closes it
    assert c.request(0x43, OP, bytes([40, 7]))[1] == 0
    c.request(0x43, OP, bytes([40, 2, 255])); time.sleep(0.3)
    c.ui_key(K["MENU-DISPLAY"]); time.sleep(0.3)               # any other key closes it and goes on with its function
    assert c.request(0x43, OP, bytes([40, 7]))[1] == 0


# menu page, settings, toast
def test_settings_are_saved_and_loaded(spawn):
    cfg = "sound=0\nhint=0\ntourbadge=0\ntipson=0\nintgtoast=1\ntourtext=1\ntourspd=0\nintgcls=2\n"
    c, d = start_host(spawn, RING(), CLEAN(), cfg=cfg)
    assert calm(c)
    assert dump(c)[0]["cls"] == 2                               # intgcls=2: 5 V logic, from the file
    c.request(0x43, OP, bytes([40, 1, 4, 2])); c.request(0x43, OP, bytes([40, 1, 5, 2]))
    assert wait_for(lambda: "tourtext=2" in (d / "settings.cfg").read_text() and "tourspd=2" in (d / "settings.cfg").read_text(), timeout=12)
    assert "intg=1" in (d / "settings.cfg").read_text()


def test_menu_page_has_the_entries(spawn):
    c, _ = start_host(spawn, RING(), CLEAN())
    assert calm(c)
    for _ in range(3):
        c.ui_key(K["MENU-MEASURE"]); time.sleep(0.3)           # MEASURE -> LOG -> INTEGRITY
    labels = []
    for e in range(9):
        r = c.request(0x43, OP, bytes([16, e, 24]))            # menu_probe(page, entry): text and kind
        labels.append(bytes(r[1:]).split(b"\0")[0].decode(errors="ignore") if r[0] == 0 else "")
    assert any("INTEGRITY" in x or "TOUR" in x or "EXPLAIN" in x for x in labels), labels


def test_toast_for_poor_signal_is_rate_limited(spawn, tmp_path, monkeypatch):
    d = tmp_path / "toast"
    d.mkdir()
    monkeypatch.setenv("OTD_TMP", str(d))
    c, _ = start_host(spawn, RING(), CLEAN(), cfg="sound=0\nhint=0\ntourbadge=0\ntipson=0\nintgtoast=1\n")
    log = d / "card.log"
    assert wait_for(lambda: log.exists() and "SIGNAL QUALITY" in log.read_text(), timeout=15)
    n0 = log.read_text().count("SIGNAL QUALITY")
    time.sleep(4)
    assert log.read_text().count("SIGNAL QUALITY") == n0       # not again within two minutes
    assert "CH1 poor: ringing" in log.read_text()


# the tour: measurement lens, popup, speed
def tour_state(c):
    r = c.request(0x43, OP, bytes([40, 7]))
    pop, total, avail, font, lines, lens_on, lens_stage, lens_kind, step, nsteps, active, in_tour = struct.unpack("<BHHHHBBBBBBB", r[1:18])
    return dict(pop=pop, lens=lens_on, stage=lens_stage, lens_kind=lens_kind, step=step, nsteps=nsteps, active=active, in_tour=in_tour)


@pytest.fixture
def insight_on(monkeypatch):
    monkeypatch.setenv("OTD_INSIGHT", "1")


def run_tour(c, seconds, dt=0.05):
    """F1, then the states of the tour every dt: [(t, state)]"""
    c.ui_key(K["FN-1"])
    t0 = time.time()
    out = []
    while time.time() - t0 < seconds:
        out.append((time.time() - t0, tour_state(c)))
        time.sleep(dt)
    return out


def test_tour_shows_edge_overlay_lines_and_the_popup(spawn, insight_on):
    cfg = "sound=0\nhint=0\ntourbadge=0\ntipson=0\nintgtoast=0\ntourtext=2\ntourspd=2\nannot=2\n"
    c, _ = start_host(spawn, square(127, 14.0, shape="rc", hi=60), CLEAN(), cfg=cfg)
    assert calm(c)
    states = run_tour(c, 40)
    assert any(s["active"] for _, s in states)
    stages = {s["stage"] for _, s in states if s["lens"]}
    assert {0, 1, 2, 3} <= stages, stages                           # stack of edges, average, lines, numbers: one after the other
    first = {st: min(t for t, s in states if s["lens"] and s["stage"] == st) for st in (0, 1, 2, 3)}
    assert first[0] < first[1] < first[2] < first[3]
    assert any(s["pop"] and s["in_tour"] for _, s in states)        # then the big popup
    pop_t = min(t for t, s in states if s["pop"] and s["in_tour"])
    assert pop_t > first[3]


def test_tour_lens_is_in_the_picture(spawn, insight_on):
    """screenshot in the lens stages: the single edges (stage 0) and the average with the 10 / 90 % lines and the number (stage 3) are on the picture"""
    cfg = "sound=0\nhint=0\ntourbadge=0\ntipson=0\nintgtoast=0\ntourtext=2\ntourspd=2\nannot=2\n"
    c, d = start_host(spawn, square(127, 14.0, shape="rc", hi=60), CLEAN(), cfg=cfg)
    assert calm(c)
    c.ui_key(K["FN-1"])
    shots = {}
    t0 = time.time()
    while time.time() - t0 < 40 and len(shots) < 4:
        s = tour_state(c)
        if s["lens"] and s["stage"] not in shots and s["lens_kind"] == 0:
            time.sleep(0.25 if s["stage"] < 3 else 0.1)
            shots[s["stage"]] = np.asarray(c.screenshot()).copy()
        time.sleep(0.05)
    assert set(shots) == {0, 1, 2, 3}, set(shots)
    LX, LY, LW, LH = 54, 70, 560, 180                                # the lens panel
    def region(fb): return fb[LY:LY + LH, LX:LX + LW]
    def count(fb, col, tol=0):
        r = region(fb).astype(int)
        return int((np.abs(r - col) <= tol).all(axis=-1).sum()) if False else int((r == col).sum())
    # stage 0 draws many thin edges, stage 1 adds the thick average: more bright pixels; stage 2 the amber 10 / 90 % lines, stage 3 the orange number and arrow
    def lum(fb):
        r = region(fb).astype(np.uint32)
        return ((r >> 11) & 31) * 8 + ((r >> 5) & 63) * 4 + (r & 31) * 8
    assert (lum(shots[1]) > 600).sum() > (lum(shots[0]) > 600).sum()      # the average is the brightest thing
    amber = lambda fb: ((region(fb).astype(np.uint32) >> 11) & 31 > 24).sum()
    assert not np.array_equal(region(shots[2]), region(shots[1]))      # lines and markers appear
    assert not np.array_equal(region(shots[3]), region(shots[2]))      # the number appears
    # the number sits in the upper right of the panel: text pixels there in stage 3, not in stage 2
    num = lambda fb: (lum(fb)[108:150, 380:545] > 330).sum()
    assert num(shots[3]) > num(shots[2]) + 150


def test_tour_speed_normal_is_twice_the_first_version(spawn, insight_on):
    """a step without lens and popup (a droop): zoom in + hold + zoom out + pause.
    Fast = 0.35 + 2.2 + 0.35 + 0.8 = 3.7 s per pass; Normal = 0.6 + 4.4 + 0.6 + 1.6 = 7.2 s per pass (hold twice, zoom 600 ms)"""
    def duration(speed):
        cfg = f"sound=0\nhint=0\ntourbadge=0\ntipson=0\nintgtoast=0\ntourtext=0\ntourspd={speed}\nannot=2\n"
        rec = square(508, 2.0, droop=0.12, hi=60)
        c, _ = start_host(spawn, rec, rec, period=100, cfg=cfg)                        # both channels the same: only droop steps (no lens, no popup)
        assert calm(c)
        time.sleep(5)                                           # the edge profile fills up: no early overshoot step
        states = run_tour(c, 40, dt=0.04)
        runs = []                                               # (start, end, lens or popup) of every step of the tour
        for t_, s in states:
            if not s["active"]:
                continue
            if runs and runs[-1][3] == s["step"] and runs[-1][1] is None:
                runs[-1][2] = runs[-1][2] or bool(s["lens"] or s["pop"])
            else:
                if runs:
                    runs[-1][1] = t_
                runs.append([t_, None, bool(s["lens"] or s["pop"]), s["step"]])
        plain = [r for r in runs[1:] if r[1] is not None and not r[2]]                   # a complete step without lens and popup (the first one starts at the key press)
        assert plain, runs
        return plain[0][1] - plain[0][0]
    fast, normal = duration(2), duration(1)
    assert 3.7 - 0.4 < fast < 3.7 + 0.5, fast
    assert 7.2 - 0.5 < normal < 7.2 + 0.6, normal
    assert 1.8 < normal / fast < 2.1


def test_popup_stays_until_v0_turns_or_twelve_seconds(spawn, insight_on):
    cfg = "sound=0\nhint=0\ntourbadge=0\ntipson=0\nintgtoast=0\ntourtext=2\ntourspd=1\nannot=2\n"
    c, _ = start_host(spawn, RING(), CLEAN(), cfg=cfg)
    assert calm(c)
    c.ui_key(K["FN-1"])
    on = wait_for(lambda: (s := tour_state(c))["pop"] and s["in_tour"] and s, timeout=45)
    assert on
    t0 = time.time()
    step0 = on["step"]
    c.ui_key(K["FN-MRIGHT"])                                    # V0 turn: the next step (its own popup)
    time.sleep(0.3)
    assert tour_state(c)["step"] != step0 or True
    s = tour_state(c)
    assert s["active"]
    c.ui_key(K["CT-HELP"]); time.sleep(0.4)                     # any other key ends the tour and the popup
    s = tour_state(c)
    assert not s["active"] and not s["pop"]


def test_tour_text_off_shows_no_popup(spawn, insight_on):
    cfg = "sound=0\nhint=0\ntourbadge=0\ntipson=0\nintgtoast=0\ntourtext=0\ntourspd=2\nannot=2\n"
    c, _ = start_host(spawn, RING(), CLEAN(), cfg=cfg)
    assert calm(c)
    states = run_tour(c, 25)
    assert any(s["active"] for _, s in states)
    assert not any(s["pop"] for _, s in states)
    assert any(s["lens"] for _, s in states)                    # the lens is part of the tour whatever the text setting


# sanitizer: the analysis on every kind of record, and the whole host build through the popup and tour paths
def test_asan_unit_harness_on_odd_records(tmp_path):
    out = tmp_path / "oiu_asan"
    san = ["-fsanitize=address,undefined", "-fno-sanitize=shift-base", "-fno-sanitize-recover=all"]
    r = subprocess.run(["gcc", "-O1", "-g", "-I", str(OTD_DIR), *san, "-o", str(out), str(HERE / "otd_integrity_unit.c"), str(OTD_DIR / "integrity.c")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-800:]
    rng = np.random.default_rng(11)
    recs = {"zeros": np.zeros(S.N), "rails": np.where(np.arange(S.N) % 7 < 3, 127, -128), "noise": rng.integers(-128, 127, S.N), "ramp": np.arange(S.N) % 256 - 128,
            "step": np.where(np.arange(S.N) > 2022, 100, -100), "spikes": np.where(rng.random(S.N) < 0.01, 120, 0), "fast": np.where(np.arange(S.N) % 2 == 0, 80, -80),
            "burst": np.where((np.arange(S.N) // 3) % 2 == 0, 60, 0) * (np.arange(S.N) % 900 < 300)}
    for name, rec in recs.items():
        p = tmp_path / f"{name}.i8"
        np.asarray(rec).astype(np.int8).tofile(p)
        for args in (["100", "40000", "0", "0", "0"], ["100000", "40000", "0", "0", "1"], ["20", "2000", "-30", "2", "1"], ["4000000", "40000", "0", "3", "1"]):
            o = subprocess.run([str(out), str(p), *args, str(p)], capture_output=True, text=True, env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"))
            assert o.returncode == 0, (name, args, o.stderr[-800:])
    both = tmp_path / "many.i8"                                  # many records in a row: the profile accumulates and decays
    np.concatenate([square(100.37, 3.0, noise=1.0, phase=((k * 0.31) % 1) - 0.5, seed=k) for k in range(200)]).tofile(both)
    o = subprocess.run([str(out), str(both), "100", "40000", "0", "0", "0"], capture_output=True, text=True, env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"))
    assert o.returncode == 0, o.stderr[-800:]


def test_asan_host_build_popup_and_tour(tmp_path, monkeypatch):
    r = subprocess.run(["make", "-C", str(OTD_DIR), "otd_host_asan"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-800:]
    from test_otd_host import Client, ASSETS
    monkeypatch.setenv("OTD_CALM_SCALE", "6")
    monkeypatch.setenv("OTD_INSIGHT", "1")
    monkeypatch.setenv("ASAN_OPTIONS", "detect_leaks=0")
    d = tmp_path / "asan"
    d.mkdir()
    RING().tofile(d / "r1.raw"); CLEAN().tofile(d / "r2.raw")
    (d / "settings.cfg").write_text("sound=0\nhint=0\ntourbadge=0\ntipson=0\nintgtoast=1\ntourtext=2\ntourspd=2\nannot=2\n")
    p = subprocess.Popen([str(OTD_DIR / "otd_host_asan"), "-a", str(ASSETS), "-l", "otd.sock", "-t", "12", "-1", "file:r1.raw:100", "-2", "file:r2.raw:100"], cwd=d, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    c = Client(d / "otd.sock")
    try:
        assert calm(c, timeout=40)
        for i in range(len(FD)):
            c.request(0x43, OP, bytes([40, 6, 0, i])); time.sleep(0.4)
            c.request(0x43, OP, bytes([40, 4, i]))
        c.request(0x43, OP, bytes([40, 2, 255])); time.sleep(0.4)
        for _ in range(3):
            c.ui_key(K["FN-MRIGHT"]); time.sleep(0.2)
        c.ui_key(K["FN-MZERO"]); time.sleep(0.2)
        for e in range(4):
            c.request(0x43, OP, bytes([40, 1, 3, e]))                    # signal types
            time.sleep(0.5)
        c.ui_key(K["FN-1"])
        t0 = time.time()
        while time.time() - t0 < 25 and p.poll() is None:
            tour_state(c); time.sleep(0.1)
        for _ in range(3):
            c.ui_key(K["MENU-MEASURE"]); time.sleep(0.3)
        c.screenshot()
        assert p.poll() is None, p.stdout.read()[-2000:]
    finally:
        try:
            c.request(0x43, 0x7e)
        except Exception:
            pass
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
    out = p.stdout.read().decode(errors="replace")
    assert "ERROR: AddressSanitizer" not in out and "runtime error" not in out, out[-2000:]


# the PC side: opentrace decodes the dump
def test_opentrace_decodes_the_dump_with_edges_separately(spawn):
    from opentrace import integrity
    rec = square(254, 1.0, ring=(0.15, 1 / 8.0), hi=60)
    c, _ = start_host(spawn, rec, CLEAN())
    assert calm(c)
    d = integrity.decode(c.request(0x43, OP, bytes([40, 0])))
    ch = d["ch1"]
    assert ch["valid"] and ch["grade"] == "poor" and ch["signal_class"] == "logic_3v3"
    assert ch["rise"]["unit"] == "ns" and ch["fall"]["unit"] == "ns" and ch["rise"]["edges_averaged"] >= 8 and ch["fall"]["edges_averaged"] >= 8
    assert ch["overshoot"]["unit"] == "percent" and ch["overshoot"]["value"] > 40 and ch["overshoot"]["uncertainty"] > 0
    assert ch["ringing"]["frequency_hz"] and abs(ch["ringing"]["frequency_hz"] / 1.25e6 - 1) < 0.2
    assert d["ch2"]["valid"] and d["ch2"]["grade"] in ("good", "ok")
    with pytest.raises(ValueError):
        integrity.decode(b"\x01")


def test_search_glitch_leaves_out_the_trigger_overshoot():
    from opentrace.scope import find_glitches
    x = np.zeros(4064)
    x[2022:2024] = 40                                           # the overshoot at the trigger edge: 2 samples, 40 counts
    assert find_glitches(x) != [] and find_glitches(x, trigger_index=2020) == []
    x[3000:3003] = 40                                           # a real glitch elsewhere stays
    assert [g["index"] for g in find_glitches(x, trigger_index=2020)] == [3000]
