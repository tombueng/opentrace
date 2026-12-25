"""otd record history, scrubbing, search and dead time (host simulation, same C code as on the device):
the ring fills in run mode, the history view shows a stored record (keys and 0x75), searches find events of sources with known
events ('glitch': narrow pulse and runt, 'pwmramp': pulse widths 0.5..49.5 us), dead-time fields of STATUS, robustness of 0x75."""
import struct
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from opentrace import Scope
from opentrace.transport import SimTransport, Transport, TransportError
from test_otd_host import NSAMP, Client, binary, pytestmark, start  # noqa: F401  (fixtures)
from test_otd_ui import AMBER, ORANGE, count, save_png, wait_for

PERIOD_NS = 400                                  # timebase 14
CAP = 512


def hist(c, op, *args, fmt=""):
    return c.request(0x43, 0x75, bytes([op]) + struct.pack("<" + fmt, *args))


def info(c):
    r = hist(c, 0)
    keys = ("count", "capacity", "newest", "total", "view")
    d = dict(zip(keys, struct.unpack_from("<HHIIH", r, 1)))
    d["flags"], d["stride"], d["sstate"], d["stype"], d["hits"], d["skipped"], d["copy_us"] = struct.unpack_from("<BBBBHII", r, 15)
    return d


def samples(c, pos, ch):
    out = b""
    while len(out) < NSAMP:
        n = min(2032, NSAMP - len(out))
        r = hist(c, 3, pos, ch, len(out), n, fmt="HBHH")
        assert r[0] == 0
        out += r[8:]
    return np.frombuffer(out, dtype=np.int8)


def live_ch(c):
    """what `rec` holds right now: the 0x64 stream sends it unchanged (2 x 4064 samples)"""
    r = c.request(0x43, 0x64, struct.pack("<HH", 1, 2 * NSAMP))
    return np.frombuffer(r, dtype=np.int8)[:NSAMP], np.frombuffer(r, dtype=np.int8)[NSAMP:]


def run_search(c, typ, thr, ch=0, incl=0):
    r = hist(c, 4, 0, typ, ch, thr & 0xFFFFFFFF, incl, fmt="BBBIB")
    assert r[0] == 0, r.hex()
    for _ in range(200):
        r = hist(c, 4, 1, 64, fmt="BH")
        if r[1] != 1:
            break
        time.sleep(0.02)
    assert r[1] == 2
    done, total, hits, bpos, bscore = struct.unpack_from("<HHHHI", r, 2)
    out, first = [], 0
    while first < hits:
        r = hist(c, 4, 2, first, 200, fmt="BHH")
        n = struct.unpack_from("<H", r, 5)[0]
        out += list(struct.unpack_from(f"<{n}H", r, 7))
        first += n
    assert len(out) == hits and out == sorted(out)
    return out, bpos, bscore


def fill(c, n=CAP, timeout=15):
    assert wait_for(lambda: info(c)["count"] >= n, timeout=timeout), "history did not fill"


def hist_page(c):
    """the History page (MENU-CURSOR twice): there the horizontal position knob walks through the stored records; on the main view it moves the display window"""
    c.ui_key(K["MENU-CURSOR"]); c.ui_key(K["MENU-CURSOR"])
    assert c.status()["menu_page"] == 6


def stop_and_clear_run(c, spec, n=CAP):
    """new source, empty history, run until it holds n records, then stop"""
    assert c.config(mode=0) == 0
    assert c.set_src(0, spec) == 0
    time.sleep(0.2)
    hist(c, 5, 2, fmt="B")
    fill(c, n)
    assert c.config(mode=1) == 0
    assert c.status()["mode"] == 1


def high_runs(x, level=0):
    """(start, width) of the complete high runs of a record"""
    b = (x > level).astype(np.int8)
    d = np.diff(b)
    rise, fall = np.nonzero(d == 1)[0] + 1, np.nonzero(d == -1)[0] + 1
    runs = []
    for r in rise:
        f = fall[fall > r]
        if len(f):
            runs.append((int(r), int(f[0] - r)))
    return runs, b


def test_history_fills_and_status(start):
    c = start("-t", "14", "-1", "glitch")
    fill(c, 100)
    i = info(c)
    assert i["capacity"] == CAP and i["view"] == 0 and i["flags"] & 1 and i["stride"] >= 1
    st = c.request(0x43, 0x71)
    assert len(st) == 318
    cnt, cap, view, total, newest = struct.unpack_from("<HHHII", st, 110)
    assert cap == CAP and view == 0 and total >= cnt >= 100 and newest > 0
    fill(c)
    i = info(c)
    assert i["count"] == CAP and i["total"] >= CAP
    t1 = info(c)["total"]
    assert wait_for(lambda: info(c)["total"] > t1 + 20), "the ring keeps taking records in run mode (oldest are overwritten)"
    assert info(c)["count"] == CAP
    h = hist(c, 2, CAP, fmt="H")
    assert h[0] == 0 and len(h) == 61
    pos, idx, seq, t_ms, age = struct.unpack_from("<HIIII", h, 1)
    assert pos == CAP and age == 0 and seq > 0
    tb, slope = h[30], h[31]
    assert tb == 14
    assert struct.unpack_from("<I", h, 44)[0] == PERIOD_NS
    h1 = hist(c, 2, 1, fmt="H")
    assert struct.unpack_from("<I", h1, 15)[0] > 0 and struct.unpack_from("<I", h1, 15)[0] >= age


def test_browse_keys_change_the_shown_record(start):
    c = start("-t", "14", "-1", "pwmramp")
    fill(c)
    live = c.screenshot()
    assert c.ui_key(K["HZ-PADD"]) == 0
    assert info(c)["view"] == 0, "live: the knob moves the display window, it does not browse"
    assert c.ui_key(K["CT-RS"]) == 0
    assert wait_for(lambda: c.status()["mode"] == 1)
    n = info(c)["count"]
    assert c.ui_key(K["HZ-PSUB"]) == 0 and info(c)["view"] == 0, "on the main view the knob moves the display window, not the records"
    hist_page(c)
    assert c.ui_key(K["HZ-PSUB"]) == 0
    assert info(c)["view"] == n - 1
    time.sleep(0.5)
    a = c.screenshot()
    v = info(c)["view"]
    s0, s1 = samples(c, v, 0), samples(c, v, 1)
    l0, l1 = live_ch(c)
    assert (l0 == s0).all() and (l1 == s1).all(), "the shown record is the stored one"
    st = c.status()
    assert st["frames"] > 0 and st["mode"] == 1
    # top bar, hint and the traces change against the live picture
    assert (a[8:28, 404:592] != live[8:28, 404:592]).sum() > 200, "browse bar"
    assert (a[378:402, 20:200] != live[378:402, 20:200]).sum() > 100, "hint HISTORY n/N"
    save_png(a, "history_browse")
    assert c.ui_key(K["TG-PSUB"]) == 0
    assert info(c)["view"] == n - 11
    assert c.ui_key(K["TG-PADD"]) == 0 and info(c)["view"] == n - 1
    assert c.ui_key(K["HZ-PADD"]) == 0 and info(c)["view"] == n
    assert c.ui_key(K["HZ-PADD"]) == 0 and info(c)["view"] == n                    # stays at the newest
    for _ in range(60):
        c.ui_key(K["TG-PSUB"])
    assert info(c)["view"] == 1
    c.ui_key(K["HZ-PSUB"])
    assert info(c)["view"] == 1
    time.sleep(0.4)
    b = c.screenshot()
    trace = (slice(40, 430), slice(14, 654))
    assert (a[trace] != b[trace]).sum() > 500, "another record, another picture"
    # different positions show different data (the ramp changes the pulse width record by record)
    assert not (samples(c, 1, 0) == samples(c, 40, 0)).all()
    # pause of storing while shown, and the way back
    t = info(c)["total"]
    time.sleep(0.4)
    assert info(c)["total"] == t
    assert c.ui_key(K["CT-RS"]) == 0
    assert wait_for(lambda: c.status()["mode"] == 0 and info(c)["view"] == 0)
    assert wait_for(lambda: info(c)["total"] > t + 5), "storing goes on after Run"
    assert c.status()["state"] == 0
    live2 = live_ch(c)
    assert live2[0].shape == (NSAMP,)


def test_goto_over_the_link_and_back(start):
    c = start("-t", "14", "-1", "pwmramp")
    fill(c, 50)
    r = hist(c, 1, 10, fmt="H")
    assert r[0] == 0 and struct.unpack_from("<HH", r, 1)[0] == 10
    assert c.status()["mode"] == 1, "goto stops the acquisition"
    assert info(c)["view"] == 10
    assert (live_ch(c)[0] == samples(c, 10, 0)).all()
    assert hist(c, 1, 0xFFFF, fmt="H")[0] == 0 and info(c)["view"] == info(c)["count"]
    assert hist(c, 1, 0, fmt="H")[0] == 0 and info(c)["view"] == 0
    assert c.status()["mode"] == 1
    # a CONFIG with run mode leaves the view
    hist(c, 1, 5, fmt="H")
    assert c.config(mode=0) == 0
    assert info(c)["view"] == 0
    # ACQUIRE replaces the shown record
    c.config(mode=1)
    hist(c, 1, 5, fmt="H")
    ok, c1, c2 = c.acquire()
    assert ok["ok"] and info(c)["view"] == 0


def test_menu_pages_and_dead_time_on_the_info_page(start):
    c = start("-t", "14", "-1", "pwmramp")
    fill(c, 30)
    assert c.ui_key(K["MENU-CURSOR"]) == 0 and c.status()["menu_page"] == 9        # Cursor
    assert c.ui_key(K["MENU-CURSOR"]) == 0 and c.status()["menu_page"] == 6        # History
    c.ui_key(K["CT-RS"])
    assert wait_for(lambda: c.status()["mode"] == 1)
    c.ui_key(K["FN-0"])                                                             # BROWSE on
    assert info(c)["view"] == info(c)["count"] > 0
    c.ui_key(K["FN-1"])
    assert info(c)["view"] == info(c)["count"] - 1
    c.ui_key(K["FN-4"])
    assert info(c)["view"] == info(c)["count"]
    c.ui_key(K["FN-0"])                                                             # BROWSE off: live record again
    assert info(c)["view"] == 0 and c.status()["mode"] == 1
    assert c.ui_key(K["MENU-CURSOR"]) == 0 and c.status()["menu_page"] == 7        # Search
    assert c.ui_key(K["MENU-CURSOR"]) == 0 and c.status()["menu_page"] == 8        # SW trigger
    assert c.ui_key(K["MENU-CURSOR"]) == 0 and c.status()["menu_page"] == -1
    c.ui_key(K["MENU-UTILITY"])
    assert c.status()["menu_page"] == 4
    time.sleep(0.4)
    s = c.screenshot()
    assert (s[34:478, 668:800] != 0).any()
    c.ui_key(K["FN-5"])                                                             # DEAD TIME: the notice names the numbers
    c.ui_key(K["FN-6"])
    c.ui_key(K["FN-MZERO"])


def test_dead_time_fields(start):
    c = start("-t", "14", "-1", "square")
    st = wait_for(lambda: (s := c.request(0x43, 0x71)) and struct.unpack_from("<I", s, 142)[0] and s)
    assert st
    assert wait_for(lambda: c.status()["wfm_s"] > 0)
    p = c.request(0x43, 0x71)
    rd, clr, iv, pre, blind, rate, permille, last, rmin, rmax = struct.unpack_from("<IIIIIIHIII", p, 134)
    assert 0 < rd < 20000 and clr < 5000
    assert pre == 2022 * PERIOD_NS // 1000                        # 808 us: the refill of the pre-trigger data
    assert abs(blind - (rd + clr + pre)) <= 1
    assert iv >= rd and iv < 1_000_000
    assert abs(rate - 100_000_000 // iv) <= 1
    assert rate / 100 == pytest.approx(c.status()["wfm_s"], rel=0.5), "rate from the interval ~ wfm/s"
    assert 0 < permille <= 1000 and abs(permille - min(1000, blind * 1000 // iv)) <= 100
    assert rmin <= last <= rmax and rmin <= rd + 1000
    cnt, cap, view, total, newest = struct.unpack_from("<HHHII", p, 110)
    assert total > 0
    # slower timebase: the pre-trigger refill grows with the sample period
    assert c.config(tb=17) == 0
    time.sleep(1.0)
    p2 = c.request(0x43, 0x71)
    pre2 = struct.unpack_from("<I", p2, 146)[0]
    assert pre2 == 2022 * c.status()["period_ns"] // 1000 and pre2 > pre


def test_search_glitch_and_runt_match_an_independent_analysis(start):
    c = start("-t", "14", "-1", "glitch")
    stop_and_clear_run(c, "glitch")
    n = info(c)["count"]
    assert n == CAP
    hits, bpos, bscore = run_search(c, 2, 50_000)
    recs = [samples(c, p, 0) for p in range(1, n + 1)]
    must, may = set(), set()
    for p, x in enumerate(recs, 1):
        runs, b = high_runs(x)
        edges = np.nonzero(np.diff(b))[0]
        for r, w in runs:
            prev_len = r - (edges[edges < r - 1][-1] + 1) if (edges < r - 1).any() else r
            nxt = [e for e in edges if e > r + w - 1]
            next_len = (nxt[0] - (r + w - 1)) if nxt else NSAMP - (r + w)
            if w * PERIOD_NS <= 50_000 - 2 * PERIOD_NS:
                may.add(p)
                if min(prev_len, next_len) >= 4 * w + 8:
                    must.add(p)
    assert must and len(must) < n // 2, "the source has glitches in a minority of the records"
    assert must <= set(hits), "every record with a clear narrow pulse is a hit"
    assert len(hits) < n // 2
    assert all(p in may for p in hits), "no hit without a narrow pulse"
    # hits are marked in the browse bar and the header carries the flag
    h = hist(c, 2, hits[0], fmt="H")
    assert h[56] == 1 and struct.unpack_from("<I", h, 57)[0] > 0
    miss = next(p for p in range(1, n + 1) if p not in hits)
    assert hist(c, 2, miss, fmt="H")[56] == 0
    assert info(c)["hits"] == len(hits) and info(c)["sstate"] == 2
    hist(c, 1, hits[0], fmt="H")
    time.sleep(0.4)
    shot = c.screenshot()
    assert count(shot, AMBER, slice(21, 27), (404, 592)) > 5, "hit marks in the bar"
    assert count(shot, AMBER, slice(380, 400), (20, 30)) > 3, "MATCH flag of the hint"
    save_png(shot, "history_search")
    # runts: a pulse of half height that never reaches the high level
    hr, _, _ = run_search(c, 3, 70)
    assert hr and len(hr) < n // 2
    runt_must = set()
    for p, x in enumerate(recs, 1):
        lo, hi = int(np.percentile(x, 2)), int(np.percentile(x, 98))
        if hi - lo < 100:
            continue
        above = (x > lo + 0.25 * (hi - lo)).astype(np.int8)
        d = np.diff(above)
        for r in np.nonzero(d == 1)[0] + 1:
            f = np.nonzero(d[r:] == -1)[0]
            if len(f) and f[0] + 1 >= 2 and x[r:r + f[0] + 1].max() < lo + 0.6 * (hi - lo):
                runt_must.add(p)
    assert runt_must and runt_must <= set(hr), "every clear runt is found"
    assert not set(hr) & set(hits), "a runt is not a glitch (it never crosses the middle)"
    # Next / Prev through the link and the keys
    assert hist(c, 1, 0, fmt="H")[0] == 0
    r = hist(c, 4, 3, 1, fmt="BB")
    assert r[0] == 0 and struct.unpack_from("<H", r, 1)[0] == hr[-1], "previous from live = the newest hit"
    r = hist(c, 4, 3, 1, fmt="BB")
    assert struct.unpack_from("<H", r, 1)[0] == hr[-2] and info(c)["view"] == hr[-2]
    r = hist(c, 4, 3, 0, fmt="BB")
    assert struct.unpack_from("<H", r, 1)[0] == hr[-1]
    assert hist(c, 4, 3, 0, fmt="BB")[0] == 4, "no hit after the newest"


def test_search_pulse_width_pwmramp_and_menu(start):
    c = start("-t", "14", "-1", "pwmramp")
    stop_and_clear_run(c, "pwmramp", 300)
    n = info(c)["count"]
    recs = [samples(c, p, 0) for p in range(1, n + 1)]
    widest = []
    narrowest = []
    for x in recs:
        runs, _ = high_runs(x)
        widest.append(max([w for _, w in runs], default=0) * PERIOD_NS)
        narrowest.append(min([w for _, w in runs], default=0) * PERIOD_NS)
    thr = 30_000
    hits, bpos, bscore = run_search(c, 0, thr)
    assert 0 < len(hits) < n
    for p, w in enumerate(widest, 1):
        if w > thr + 2 * PERIOD_NS:
            assert p in hits, (p, w)
        if w < thr - 2 * PERIOD_NS:
            assert p not in hits, (p, w)
    assert bpos in hits and bscore == max(struct.unpack_from("<I", hist(c, 2, p, fmt="H"), 57)[0] for p in hits)
    hn, _, _ = run_search(c, 1, 3_000)
    for p, w in enumerate(narrowest, 1):
        if 0 < w < 3_000 - 2 * PERIOD_NS:
            assert p in hn, (p, w)
        if w > 3_000 + 2 * PERIOD_NS or w == 0:
            assert p not in hn, (p, w)
    # the same through the menu: Search page, THRESH - (50 us -> 20 us), RUN SEARCH
    c.ui_key(K["MENU-CURSOR"]); c.ui_key(K["MENU-CURSOR"]); c.ui_key(K["MENU-CURSOR"])
    assert c.status()["menu_page"] == 7
    c.ui_key(K["FN-1"])
    assert c.ui_key(K["FN-5"]) == 0
    assert wait_for(lambda: info(c)["sstate"] == 2 and info(c)["stype"] == 0)
    m = info(c)["hits"]
    assert m > 0
    c.ui_key(K["FN-4"])                                                             # PREV from the live record: the newest hit
    h = info(c)["view"]
    assert h and c.status()["menu_page"] == 7
    c.ui_key(K["FN-3"])                                                             # NEXT: nothing behind the newest hit
    assert info(c)["view"] == h
    c.ui_key(K["FN-4"])                                                             # PREV: the hit before
    assert 0 < info(c)["view"] < h
    c.ui_key(K["FN-6"])                                                             # channel CH2
    c.ui_key(K["FN-0"])                                                             # type Narrower
    c.ui_key(K["FN-MZERO"])


def test_search_edges_level_differs(start):
    c = start("-t", "14", "-1", "square:20000")
    stop_and_clear_run(c, "square:20000", 200)
    n = info(c)["count"]
    recs = [samples(c, p, 0) for p in range(1, n + 1)]
    edges = [int(np.count_nonzero(np.diff((x > 0).astype(np.int8)))) for x in recs]
    assert max(edges) > 40
    thr = int(np.median(edges))
    hits, _, _ = run_search(c, 4, thr)
    assert 0 <= len(hits) < n
    for p, e in enumerate(edges, 1):
        assert (p in hits) == (e > thr), (p, e, thr)
    lv = run_search(c, 5, 50)[0]
    assert len(lv) == n, "the square wave reaches +60 in every record"
    assert run_search(c, 5, 100)[0] == []
    assert len(run_search(c, 5, -50)[0]) == n and run_search(c, 5, -100)[0] == []
    assert run_search(c, 6, 40)[0] == [], "a stable square wave differs from its predecessor by at most one sample shift"
    # the other source: records with the narrow pulse differ from their neighbours
    stop_and_clear_run(c, "glitch", 300)
    hits, bpos, bscore = run_search(c, 6, 100)
    assert hits and bscore >= 100 and 1 not in hits
    # bad parameters are refused and leave the search alone
    for typ, ch, thr in ((99, 0, 5), (0, 2, 5000), (0, 0, 1), (4, 0, 0), (5, 0, 200), (3, 0, 5)):
        assert hist(c, 4, 0, typ, ch, thr, 0, fmt="BBBIB")[0] == 1
    # the shown record can be searched as well
    hist(c, 1, 1, fmt="H")
    r = hist(c, 4, 0, 5, 0, 50, 1, fmt="BBBIB")
    assert r[0] == 0 and r[2] == 1 and struct.unpack_from("<I", r, 3)[0] >= 50


def test_history_robustness(start):
    c = start("-t", "14", "-1", "sine")
    assert hist(c, 5, 0, fmt="B")[0] == 0                                           # storing off
    hist(c, 5, 2, fmt="B")
    assert info(c)["count"] == 0
    assert hist(c, 1, 5, fmt="H")[0] == 2 and hist(c, 2, 1, fmt="H")[0] == 2
    assert hist(c, 3, 1, 0, 0, 10, fmt="HBHH")[0] == 2
    assert hist(c, 1, 0xFFFF, fmt="H")[0] == 2
    hist(c, 5, 1, fmt="B")
    fill(c, 20)
    bad = [b"", b"\xff", b"\x01", b"\x01\x00", bytes([1, 0xF0, 0xFF]), bytes([1, 0xFE, 0xFF]), bytes([2, 0, 0]), bytes([2, 0xFF, 0xFF]),
           bytes([2, 0xFE, 0x7F]), bytes([3, 1, 0, 2, 0, 0, 10, 0]), bytes([3, 1, 0, 0, 0xF0, 0x0F, 10, 0]),
           bytes([3, 1, 0, 0, 0, 0, 0xF0, 0x0F]), bytes([3, 1, 0, 0, 0xE0, 0x0F, 0x40, 0]), bytes([3, 0, 0, 0, 0, 0, 5, 0]),
           bytes([3, 2]), bytes([4]), bytes([4, 9]), bytes([4, 0]), bytes([4, 0, 1, 0]), bytes([4, 1, 0xFF, 0xFF]), bytes([4, 2, 0xFF, 0xFF, 0xFF, 0xFF]),
           bytes([4, 2, 0, 0, 0xFF, 0xFF]), bytes([4, 3]), bytes([4, 3, 7]), bytes([5]), bytes([5, 9]), bytes([6]), bytes([0xFF] * 40), bytes(range(60))]
    for pl in bad:
        r = c.request(0x43, 0x75, pl)
        assert len(r) >= 1
    assert info(c)["view"] in range(0, info(c)["count"] + 1)
    c.echo(b"alive")
    assert c.status()["tb"] == 14
    # still consistent
    hist(c, 5, 2, fmt="B")
    fill(c, 10)
    assert hist(c, 2, 0, fmt="H")[0] == 1 and hist(c, 2, 0xFFFF, fmt="H")[0] == 1
    assert hist(c, 3, 1, 0, 4000, 65, fmt="HBHH")[0] == 1
    assert hist(c, 3, 1, 2, 0, 10, fmt="HBHH")[0] == 1                              # channel 2
    r = hist(c, 3, 1, 1, 4000, 64, fmt="HBHH")
    assert r[0] == 0 and len(r) == 8 + 64
    r = hist(c, 4, 2, 0, 5000, fmt="BHH")
    assert len(r) >= 7


class SocketTransport(Transport):
    """the Scope API against the host build of the device service"""
    name = "socket"

    def __init__(self, cli):
        self.cli = cli

    def write_regs(self, items):
        raise TransportError("not needed")

    def read_regs(self, first, count):
        raise TransportError("not needed")

    def acquire(self, delay_us=0, timeout_ms=3000):
        raise TransportError("not needed")

    def shell(self, command):
        raise TransportError("not needed")

    def history_request(self, payload):
        return self.cli.request(0x43, 0x75, bytes(payload))


def test_python_api(start):
    sim = Scope(SimTransport("sine"))
    for call in (sim.history_info, lambda: sim.history_get(1), lambda: sim.history_search("glitch", 1000)):
        with pytest.raises(TransportError, match="not supported by simulator"):
            call()
    c = start("-t", "14", "-1", "glitch")
    stop_and_clear_run(c, "glitch", 300)
    sc = Scope(SocketTransport(c))
    i = sc.history_info()
    n = i["count"]
    assert n >= 300 and i["capacity"] == CAP and i["view"] == 0 and i["storing"] and not i["browsing"]
    rec = sc.history_get(-1)
    assert rec.n == NSAMP and rec.timebase == 14 and rec.period_ns == PERIOD_NS and rec.index == n
    assert (rec.ch1 == samples(c, n, 0)).all() and (rec.ch2 == samples(c, n, 1)).all()
    assert rec.info["age_ms"] == 0 and rec.info["tb"] == 14
    old = sc.history_get(1)
    assert old.info["age_ms"] > 0 and old.timestamp_s < rec.timestamp_s
    res = sc.history_search("glitch", 50_000)
    assert res["hits"] == run_search(c, 2, 50_000)[0] and res["records"] == n and res["best"] in res["hits"]
    assert sc.history_next(previous=True) == res["hits"][-1]
    assert sc.history_goto(1) == 1 and sc.history_info()["browsing"]
    with pytest.raises(IndexError):
        sc.history_goto(9999)
    assert sc.history_goto(0) == 0 and not sc.history_info()["browsing"]
    with pytest.raises(ValueError):
        sc.history_search("glitch", 3)


# pin on event (N6) and filtered history (N10): 0x75 op 8

def pins(c, sub, *args, fmt=""):
    return hist(c, 8, sub, *args, fmt="B" + fmt)


def pinfo(c):
    r = pins(c, 0)
    assert r[0] == 0 and len(r) == 11
    d = dict(zip(("pins", "quota", "pool", "auto", "filter"), r[1:6]))
    d["evicted"], d["shown"] = struct.unpack_from("<IB", r, 6)
    return d


def plist(c):
    r = pins(c, 7, 0, 64, fmt="HH")
    assert r[0] == 0
    npin, first, n = struct.unpack_from("<HHH", r, 1)
    assert first == 0 and n == npin and len(r) == 7 + 2 * n
    return list(struct.unpack_from(f"<{n}H", r, 7))


def header_idx(c, pos):
    r = hist(c, 2, pos, fmt="H")
    assert r[0] == 0
    return struct.unpack_from("<I", r, 3)[0]


def run_until(c, extra):
    """run mode again until `extra` more records were stored, then stop"""
    t0 = info(c)["total"]
    assert c.ui_key(K["CT-RS"]) == 0
    assert wait_for(lambda: info(c)["total"] >= t0 + extra, timeout=60)
    assert c.config(mode=1) == 0
    assert c.status()["mode"] == 1


def test_pin_survives_the_ring_overflow(start):
    c = start("-t", "14", "-1", "pwmramp")
    stop_and_clear_run(c, "pwmramp", 40)
    assert pinfo(c)["quota"] == 32 and pinfo(c)["pins"] == 0 and pinfo(c)["auto"] == 3
    n = info(c)["count"]
    pos = 5
    idx = header_idx(c, pos)
    s0 = samples(c, pos, 0).copy()
    assert pins(c, 1, pos, fmt="H")[0] == 0
    assert pinfo(c)["pins"] == 1 and pinfo(c)["pool"] == 0
    assert pins(c, 8, pos, fmt="H")[1:] == struct.pack("<HBB", pos, 4, 0), "pinned by hand, still in the ring"
    run_until(c, CAP + 60)
    d, i = pinfo(c), info(c)
    assert d["pins"] == 1 and d["pool"] == 1, "the pinned record left the ring and lives in the pin pool"
    assert i["count"] == CAP + 1 and i["total"] > CAP + n
    assert plist(c) == [1], "pinned records that left the ring come first (oldest)"
    assert header_idx(c, 1) == idx
    assert (samples(c, 1, 0) == s0).all(), "the samples are unchanged"
    assert pins(c, 8, 1, fmt="H")[1:] == struct.pack("<HBB", 1, 4, 1)
    assert hist(c, 1, 1, fmt="H")[0] == 0 and info(c)["view"] == 1
    assert (live_ch(c)[0] == s0).all(), "the display shows the pooled record"
    # unpin the shown pool record: the view follows (the next record)
    r = pins(c, 2, 0, fmt="H")
    assert r[0] == 0 and r[1] == 0 and struct.unpack_from("<HH", r, 2) == (1, CAP)
    assert pinfo(c)["pool"] == 0 and plist(c) == []
    assert pins(c, 2, 1, fmt="H")[0] == 4, "not pinned"


def test_pin_quota_evicts_the_oldest(start):
    c = start("-t", "14", "-1", "pwmramp")
    stop_and_clear_run(c, "pwmramp", 50)
    ids = [header_idx(c, p) for p in range(1, 41)]
    for p in range(1, 34):
        assert pins(c, 1, p, fmt="H")[0] == 0
    d = pinfo(c)
    assert d["pins"] == 32 and d["evicted"] == 1, "the 33rd pin evicts the oldest one"
    kept = [header_idx(c, p) for p in plist(c)]
    assert len(kept) == 32 and ids[0] not in kept and ids[32] in kept and ids[1] in kept
    assert pins(c, 3)[0] == 0 and pinfo(c)["pins"] == 0
    assert pins(c, 1, 0xFFFF, fmt="H")[0] == 0 and plist(c) == [info(c)["count"]]
    assert pins(c, 1, 0, fmt="H")[0] == 0, "0 = the shown record (live: the newest)"
    assert pins(c, 1, 9999, fmt="H")[0] == 1
    # clear drops the pins, too
    hist(c, 5, 2, fmt="B")
    assert pinfo(c)["pins"] == 0 and info(c)["count"] == 0
    assert pins(c, 1, 0, fmt="H")[0] == 2


def test_auto_pin_of_software_trigger_hits(start):
    c = start("-t", "14", "-1", "glitch")
    stop_and_clear_run(c, "glitch", 30)
    assert pins(c, 1, 3, fmt="H")[0] == 0                                           # one pin by hand
    manual = header_idx(c, 3)
    assert pins(c, 4, 0, fmt="B")[1:] == b"\x00", "auto pin off"
    assert c.ui_key(K["CT-RS"]) == 0
    r = c.request(0x43, 0x75, struct.pack("<BBBBI", 6, 2, 2, 0, 50000))             # count glitches: every record is a hit
    assert r[0] == 0
    assert wait_for(lambda: info(c)["hits"] >= 20)
    assert pinfo(c)["pins"] == 1, "nothing is pinned while the automatic pin is off"
    assert pins(c, 4, 3, fmt="B")[1:] == b"\x03"
    t0 = info(c)["total"]
    sw_hits = lambda: struct.unpack_from("<I", hist(c, 7, 0, fmt="B"), 17)[0]       # hits of the software trigger (not every record is tested)
    assert wait_for(lambda: info(c)["total"] > t0 + CAP + 40 and sw_hits() > 80, timeout=90)
    assert c.config(mode=1) == 0
    d = pinfo(c)
    assert d["pins"] == 32 and d["evicted"] > 0 and d["pool"] > 0, ("the hits are pinned and the quota holds", d, plist(c), info(c))
    assert manual in [header_idx(c, p) for p in plist(c)], "the pin by hand outlives the automatic ones"
    assert info(c)["count"] >= CAP
    for p in plist(c):
        assert pins(c, 8, p, fmt="H")[3] & 5, "reason: hit or by hand"
    c.request(0x43, 0x75, struct.pack("<BB", 6, 0))


def test_filter_navigation(start):
    c = start("-t", "14", "-1", "pwmramp")
    stop_and_clear_run(c, "pwmramp", 40)
    n = info(c)["count"]
    for p in (5, 9, 20):
        assert pins(c, 1, p, fmt="H")[0] == 0
    assert pins(c, 5, 9, fmt="B")[0] == 1 and pinfo(c)["filter"] == 0, "bad mode"
    assert pins(c, 5, 1, fmt="B")[1:] == b"\x01"
    hist_page(c)
    assert c.ui_key(K["HZ-PSUB"]) == 0 and info(c)["view"] == 20, "from the live record to the newest pin"
    assert c.ui_key(K["HZ-PSUB"]) == 0 and info(c)["view"] == 9
    assert c.ui_key(K["HZ-PSUB"]) == 0 and info(c)["view"] == 5
    assert c.ui_key(K["HZ-PSUB"]) == 0 and info(c)["view"] == 5, "no older pin: stays"
    assert c.ui_key(K["HZ-PADD"]) == 0 and info(c)["view"] == 9
    assert c.ui_key(K["TG-PADD"]) == 0 and info(c)["view"] == 20, "10 steps stop at the last match"
    assert c.ui_key(K["HZ-PADD"]) == 0 and info(c)["view"] == 20
    r = pins(c, 6, 1, fmt="B")
    assert r[0] == 0 and struct.unpack_from("<H", r, 1)[0] == 9
    r = pins(c, 6, 0, fmt="B")
    assert r[0] == 0 and struct.unpack_from("<H", r, 1)[0] == 20
    assert pins(c, 6, 0, fmt="B")[0] == 4, "nothing newer"
    assert pinfo(c)["shown"] == 4
    # no hits and no fails yet: those filters have no records, the shown record stays
    assert pins(c, 5, 3, fmt="B")[1:] == b"\x03"
    assert pins(c, 6, 1, fmt="B")[0] == 4 and info(c)["view"] == 20
    assert pins(c, 5, 2, fmt="B")[0] == 0
    out, _, _ = run_search(c, 4, 1)                                                 # edges > 1: every record is a hit
    assert len(out) == n and pins(c, 6, 1, fmt="B")[0] == 0 and info(c)["view"] == 19
    # the filter off: all records again
    assert pins(c, 5, 0, fmt="B")[1:] == b"\x00"
    assert c.ui_key(K["HZ-PSUB"]) == 0 and info(c)["view"] == 18
    assert pins(c, 6, 1, fmt="B")[0] == 0 and info(c)["view"] == 17


def test_pin_and_filter_keys_and_display(start):
    c = start("-t", "14", "-1", "pwmramp")
    stop_and_clear_run(c, "pwmramp", 30)
    c.ui_key(K["MENU-CURSOR"]); c.ui_key(K["MENU-CURSOR"])
    assert c.status()["menu_page"] == 6
    c.ui_key(K["FN-0"])                                                             # BROWSE on: the newest record
    assert info(c)["view"] == info(c)["count"]
    c.ui_key(K["HZ-PSUB"])
    v = info(c)["view"]
    assert pinfo(c)["shown"] == 0
    time.sleep(0.3)
    shot0 = np.asarray(c.screenshot()).copy()
    c.ui_key(K["FN-MZERO"])                                                         # menu closed: V0 pins / filters the browsed records (with a menu open it walks the entries)
    assert c.ui_key(K["FN-MLEFT"]) == 0                                             # pin the shown record
    assert pinfo(c)["pins"] == 1 and pinfo(c)["shown"] == 4 and plist(c) == [v]
    time.sleep(0.3)
    assert (shot0 != np.asarray(c.screenshot())).any(), "the pin symbol is drawn"
    c.ui_key(K["HZ-PSUB"]); c.ui_key(K["HZ-PSUB"])
    assert c.ui_key(K["FN-MRIGHT"]) == 0 and pinfo(c)["filter"] == 1
    assert c.ui_key(K["HZ-PADD"]) == 0 and info(c)["view"] == v, "NEWER jumps to the pinned record"
    assert c.ui_key(K["FN-MRIGHT"]) == 0 and pinfo(c)["filter"] == 2
    assert c.ui_key(K["FN-MRIGHT"]) == 0 and c.ui_key(K["FN-MRIGHT"]) == 0 and pinfo(c)["filter"] == 0
    assert c.ui_key(K["FN-MLEFT"]) == 0 and pinfo(c)["pins"] == 0, "pressed again: unpinned"
    c.ui_key(K["FN-0"])                                                             # the menu is closed: the first key opens it again
    assert c.ui_key(K["FN-0"]) == 0 and info(c)["view"] == 0


def test_pin_ops_robustness(start):
    c = start("-t", "14", "-1", "sine")
    assert hist(c, 8)[0] == 3
    assert pins(c, 0)[0] == 0 and len(pins(c, 0)) == 11
    for pl in (bytes([8, 1]), bytes([8, 1, 1]), bytes([8, 2, 0]), bytes([8, 6]), bytes([8, 7, 0, 0, 1]), bytes([8, 8, 1]), bytes([8, 9]), bytes([8, 255, 1, 2, 3]),
               bytes([8, 0] + [0xFF] * 60), bytes([8, 1, 0xFF, 0xFF]), bytes([8, 1, 0xFE, 0xFF]), bytes([8, 5, 255]), bytes([8, 4, 255]), bytes([8, 6, 1]), bytes([8, 3, 1, 2, 3, 4]),
               bytes([8, 7, 0, 0, 0xFF, 0xFF]), bytes([8, 8, 0, 0]), bytes([8, 8, 0xFF, 0xFF])):
        r = c.request(0x43, 0x75, pl)
        assert len(r) >= 1, pl.hex()
    assert pinfo(c)["auto"] == 3 and pinfo(c)["filter"] == 0, "bad flag and mode bytes are refused"
    fill(c, 20)
    assert pins(c, 8, 0, fmt="H")[0] == 1
    c.echo(b"alive")
    assert c.status()["tb"] == 14
