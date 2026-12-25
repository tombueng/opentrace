"""otd software trigger 'stop on match / count' (history.c, 0x75 op 6 / 7, menu page SW trigger; host simulation, same C code as on the device):
source 'glitch' has a glitch in the 6th and a runt in the 12th period of every record, 'sine' has neither."""
import struct
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from opentrace import Scope
from opentrace.transport import SimTransport, TransportError
from test_otd_history import CAP, NSAMP, SocketTransport, fill, hist, info, live_ch, samples  # noqa: F401
from test_otd_host import binary, pytestmark, start  # noqa: F401  (fixtures)
from test_otd_ui import AMBER, count, wait_for

GLITCH, RUNT, EDGES, LEVEL = 2, 3, 4, 5


def live(c, mode, typ=GLITCH, ch=0, thr=50000, every=None):
    pl = struct.pack("<BBBBI", 6, mode, typ, ch, thr & 0xFFFFFFFF)
    if every is not None:
        pl += bytes([every])
    return c.request(0x43, 0x75, pl)


def linfo(c):
    r = hist(c, 7, 0, fmt="B")
    assert r[0] == 0 and len(r) == 41
    d = dict(zip(("mode", "state", "type", "chan", "nth", "min_n", "listed", "cap"), r[1:9]))
    d["thr"], d["checked"], d["hits"], d["skipped"], d["ms"], d["rate"], d["score"], d["cost"] = struct.unpack_from("<8I", r, 9)
    return d


def card_amber(c):
    return count(c.screenshot(), AMBER, slice(380, 420), (340, 360)) > 20


def test_stop_on_match_stops_and_shows_the_hit(start):
    c = start("-t", "14", "-1", "glitch")
    fill(c, 20)
    r = live(c, 1, GLITCH, 0, 50000)
    assert r[0] == 0 and r[1] == 1 and r[2] in (0, 1, 2)
    assert wait_for(lambda: c.status()["mode"] == 1), "the device stops at the first match"
    d = linfo(c)
    assert d["mode"] == 1 and d["state"] == 2 and d["hits"] == 1 and d["checked"] >= 1 and d["listed"] == 1
    st = c.request(0x43, 0x71)
    assert len(st) == 318
    assert st[172:176] == bytes([1, 2, 1, 1])
    assert struct.unpack_from("<II", st, 176) == (d["checked"], 1)
    time.sleep(0.5)
    n = info(c)
    assert n["view"] == 0 and n["hits"] >= 1, "the hit is flagged in the history"
    # the stopped live record is the stored hit: the newest record of the ring
    r = hist(c, 2, n["count"], fmt="H")
    assert r[0] == 0 and r[-5] == 1, "history header: hit flag"
    assert (samples(c, n["count"], 0) == live_ch(c)[0]).all(), "the display shows the hit record"
    assert wait_for(lambda: card_amber(c)), "amber card MATCH"
    # the browse keys reach the hit and older records (on the History page: on the main view the knob moves the display window)
    c.ui_key(K["MENU-CURSOR"]); c.ui_key(K["MENU-CURSOR"])
    assert c.ui_key(K["HZ-PSUB"]) == 0
    assert info(c)["view"] == n["count"] - 1
    assert c.ui_key(K["HZ-PADD"]) == 0 and info(c)["view"] == n["count"]
    assert hist(c, 1, 0, fmt="H")[0] == 0
    # RUN watches again: counters restart, the next record matches again
    t1 = info(c)["total"]
    assert c.ui_key(K["CT-RS"]) == 0
    assert wait_for(lambda: info(c)["total"] > t1 + 3 and linfo(c)["state"] == 2 and c.status()["mode"] == 1, timeout=30)
    assert linfo(c)["hits"] == 1, "RUN restarted the counters"
    # off
    assert live(c, 0)[0:2] == b"\x00\x00"
    assert linfo(c)["state"] == 0


def test_other_conditions_match_on_the_glitch_source(start):
    c = start("-t", "14", "-1", "glitch")
    fill(c, 20)
    assert live(c, 1, RUNT, 0, 70)[0] == 0
    assert wait_for(lambda: linfo(c)["state"] == 2), "the runt in the 12th period"
    assert c.ui_key(K["CT-RS"]) == 0
    assert live(c, 1, EDGES, 0, 4000)[0] == 0                                      # never more than 4000 edges
    time.sleep(0.8)
    assert linfo(c)["state"] == 1 and c.status()["mode"] == 0 and linfo(c)["checked"] > 3


def test_count_mode_counts_and_the_hit_list_grows(start):
    c = start("-t", "14", "-1", "glitch")
    fill(c, 20)
    assert live(c, 2, GLITCH, 0, 50000)[0] == 0
    assert wait_for(lambda: linfo(c)["hits"] >= 6, timeout=30), "count mode goes on"
    n1 = linfo(c)["listed"]
    assert wait_for(lambda: linfo(c)["listed"] > n1, timeout=30), "the hit list grows"
    d = linfo(c)
    assert d["mode"] == 2 and d["state"] == 1 and c.status()["mode"] == 0
    assert d["listed"] == min(d["hits"], 32) and d["cap"] == 32 and d["hits"] <= d["checked"]
    assert d["rate"] > 0
    assert wait_for(lambda: c.status()["wfm_s"] > 0), "the frame loop keeps running"
    t0 = c.status()["frames"]
    time.sleep(0.5)
    assert c.status()["frames"] > t0
    # the hit list holds complete records that are not touched by the running history
    h1 = hist(c, 7, 1, 1, fmt="BH")
    assert h1[0] == 0 and struct.unpack_from("<H", h1, 1)[0] == 1 and h1[-5] == 1
    s = np.frombuffer(b"".join(hist(c, 7, 2, 1, 0, o, 2032, fmt="BHBHH")[8:] for o in (0, 2032)), dtype=np.int8)
    assert len(s) == NSAMP and s.max() - s.min() > 40
    assert hist(c, 7, 1, 33, fmt="BH")[0] == 1 and hist(c, 7, 1, 0, fmt="BH")[0] == 1
    st = c.request(0x43, 0x71)
    assert st[172] == 2 and st[173] == 1 and 1 <= st[175] <= 32
    # clear: counters restart
    h0 = linfo(c)["hits"]
    assert hist(c, 7, 3, fmt="B")[0] == 0
    assert linfo(c)["hits"] < h0 and linfo(c)["checked"] < 1000


def test_no_match_keeps_running(start):
    c = start("-t", "14", "-1", "sine")
    fill(c, 20)
    assert live(c, 1, GLITCH, 0, 50000)[0] == 0
    time.sleep(1.5)
    d = linfo(c)
    assert d["state"] == 1 and d["hits"] == 0 and d["checked"] > 5
    assert c.status()["mode"] == 0 and c.status()["wfm_s"] > 0


def test_every_nth_record_is_declared(start):
    c = start("-t", "14", "-1", "sine")
    fill(c, 20)
    r = live(c, 2, GLITCH, 0, 50000, every=4)
    assert r[0] == 0 and r[3] == 4
    time.sleep(1.5)
    d = linfo(c)
    assert d["nth"] >= 4 and d["min_n"] == 4 and d["skipped"] >= 2 * d["checked"] and d["checked"] > 5
    assert abs(d["skipped"] / d["checked"] - 3) < 0.6
    st = c.request(0x43, 0x71)
    assert st[174] >= 4
    time.sleep(0.5)
    assert wait_for(lambda: card_amber(c)) is True    # count mode: amber card with 'checks every 4th record'


def test_menu_page_cycles_live(start):
    c = start("-t", "14", "-1", "glitch")
    fill(c, 20)
    for want in (9, 6, 7, 8):
        assert c.ui_key(K["MENU-CURSOR"]) == 0 and c.status()["menu_page"] == want
    assert c.ui_key(K["FN-0"]) == 0                                                 # off -> stop on match with the Search page condition (Wider 50 us)
    assert c.ui_key(K["FN-0"]) == 0                                                 # -> count
    assert wait_for(lambda: linfo(c)["mode"] == 2)
    assert c.ui_key(K["FN-0"]) == 0                                                 # -> off
    assert linfo(c)["mode"] == 0
    assert c.ui_key(K["FN-6"]) == 0 and linfo(c)["min_n"] == 2
    assert c.ui_key(K["FN-5"]) == 0
    assert c.ui_key(K["MENU-CURSOR"]) == 0 and c.status()["menu_page"] == -1


def test_bad_parameters_change_nothing(start):
    c = start("-t", "14", "-1", "sine")
    fill(c, 5)
    assert live(c, 2, GLITCH, 0, 50000)[0] == 0
    before = linfo(c)
    for pl in (bytes([6]), bytes([6, 1]), bytes([6, 1, 2, 0]),
               struct.pack("<BBBBI", 6, 3, 2, 0, 50000), struct.pack("<BBBBI", 6, 1, 7, 0, 50000),
               struct.pack("<BBBBI", 6, 1, 2, 2, 50000), struct.pack("<BBBBI", 6, 1, 2, 0, 5),
               struct.pack("<BBBBI", 6, 1, 3, 0, 100), struct.pack("<BBBBI", 6, 1, 5, 0, 200),
               struct.pack("<BBBBIB", 6, 1, 2, 0, 50000, 65), struct.pack("<BBBBI", 6, 255, 2, 0, 50000)):
        r = c.request(0x43, 0x75, pl)
        assert r[0] in (1, 3), (pl.hex(), r.hex())
    after = linfo(c)
    assert (after["mode"], after["type"], after["thr"], after["state"]) == (before["mode"], before["type"], before["thr"], before["state"])
    assert after["hits"] == 0 and after["checked"] >= before["checked"]
    for pl in (bytes([7]), bytes([7, 9]), bytes([7, 1, 1]), bytes([7, 2, 1, 0, 0]), struct.pack("<BBHBHH", 7, 2, 1, 5, 0, 10),
               struct.pack("<BBHBHH", 7, 2, 1, 0, 4000, 65)):
        assert c.request(0x43, 0x75, pl)[0] in (1, 2, 3)


def test_python_api(start):
    sim = Scope(SimTransport("sine"))
    with pytest.raises(TransportError, match="not supported by simulator"):
        sim.history_live("stop", "glitch", 50000)
    c = start("-t", "14", "-1", "glitch")
    fill(c, 20)
    sc = Scope(SocketTransport(c))
    r = sc.history_live("count", "glitch", 50000, channel=1)
    assert r["mode"] == 2 and r["state"] == "watching" and r["every"] >= 1
    assert wait_for(lambda: sc.history_live_info()["listed"] >= 3)
    i = sc.history_live_info()
    assert i["mode"] == "count" and i["hits"] >= 3 and i["rate_per_s"] > 0 and i["capacity"] == 32 and i["channel"] == 1
    rec = sc.history_live_get(1)
    assert rec.n == NSAMP and rec.timebase == 14 and rec.info["hit"] == 1
    with pytest.raises(IndexError):
        sc.history_live_get(99)
    sc.history_live_clear()
    with pytest.raises(ValueError):
        sc.history_live("stop", "glitch", 3)
    with pytest.raises(ValueError):
        sc.history_live("bogus-mode", "glitch", 50000)
    assert sc.history_live("off")["state"] == "off"
