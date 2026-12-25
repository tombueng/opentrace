"""Guidance of otd (target/otd/guide.c, tips.c, tour.c; docs/insight_overlay.md section 10): the Suggested section of the knob menu, pointers
("press here ->"), the hint arbiter, the tips of the new functions, the tour that keeps measurements."""
import struct
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from test_otd_host import binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_keys2 import CODES, press  # noqa: F401
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)
from test_otd_insight import enable, dump, ready  # noqa: F401

PG_ACQ, PG_DISP, PG_SYS, PG_PULSE, PG_CH1, PG_CAR, PG_BUS = 2, 3, 4, 5, 18, 22, 23
SG = dict(clip=0, small=1, burst=2, glitch=3, bus=4, noise=5)
TIP = dict(tour=0, annotate=1, separated=2, noisy=3, clipped=4, small=5, burst=6, glitch=7, tourdone=8, zoom=9, menu=10, bus=11, sound=12, scheme=13, pins=14, welcome=15)


def v0_hold(c):
    c.request(0x43, 0x67, CODES["FN-MZERO"].to_bytes(2, "little"))
    time.sleep(0.9)
    c.request(0x43, 0x67, (CODES["FN-MZERO"] + 1).to_bytes(2, "little"))


def guide(c):
    r = c.request(0x43, 0x6e, b"\x07")
    assert r[0] == 0
    u8 = lambda v: -1 if v == 255 else v  # noqa: E731
    d = dict(suggest=r[1], n=r[2], winner=r[3], target_live=r[4], tpg=u8(r[5]), te=u8(r[6]), nsv=r[7], sub=struct.unpack("<II", r[9:17]),
             focus=(u8(r[17]), u8(r[18]), u8(r[19])), ncar=r[20], tkind=u8(r[21]), tch=r[22], sug=[])
    o = 23
    for _ in range(d["n"]):
        pg, e, rule, ch = struct.unpack("<bbbb", r[o:o + 4])
        d["sug"].append(dict(pg=pg, e=e, rule=rule, ch=ch, why=r[o + 4:o + 60].split(b"\0")[0].decode()))
        o += 60
    return d


def suggests(c, rule, timeout=14):
    return wait_for(lambda: (g := guide(c)) and any(s["rule"] == SG[rule] for s in g["sug"]) and g, timeout=timeout)


def region(c):
    return np.asarray(c.screenshot())[34:478, 668:800].copy()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("OTD_INSIGHT", "1")                                   # the device defaults: annotations, tips and suggestions on
    monkeypatch.setenv("OTD_HINT_MS", "250")


# (a) Suggested
def test_clipped_signal_suggests_volts_div_and_the_knob_menu_starts_there(spawn, on):
    c, _ = spawn(args=("-t", "14", "-1", "square:100000:130"))
    g = suggests(c, "clip")
    assert g, "a clipped square wave must produce a suggestion"
    s = [x for x in g["sug"] if x["rule"] == SG["clip"]][0]
    assert (s["pg"], s["e"], s["ch"]) == (PG_CH1, 5, 0) and "clipped" in s["why"], s
    assert guide(c)["focus"] == (-1, -1, -1), "closed menu: no focus"
    press(c, "FN-MZERO")                                                     # click with the menu closed
    assert c.status()["menu_page"] == PG_CAR
    g = guide(c)
    assert g["focus"][2] == 100 and g["focus"][:2] == (PG_CH1, 5), "the focus starts on the first suggestion: %s" % (g,)
    assert g["ncar"] >= 20, "Suggested comes on top of the whole list"
    press(c, "FN-MZERO")                                                     # select: V/DIV enters value mode, a turn changes it
    c.ui_key(K["FN-MRIGHT"])
    time.sleep(0.5)
    assert c.status()["menu_page"] == PG_CAR


def test_small_signal_suggests_volts_div_down(spawn, on):
    c, _ = spawn(args=("-t", "14", "-1", "sine:10000:6"))
    g = suggests(c, "small")
    assert g, "a tiny sine must produce a suggestion"
    s = [x for x in g["sug"] if x["rule"] == SG["small"]][0]
    assert (s["pg"], s["e"]) == (PG_CH1, 5) and "small" in s["why"]


def test_no_suggestions_when_off_or_nothing_to_say(spawn, on):
    c, _ = spawn(args=("-t", "14", "-1", "square:100000:130"))
    assert suggests(c, "clip")
    assert c.request(0x43, 0x6e, bytes([8, 0])) == b"\x00"
    assert guide(c)["suggest"] == 0
    press(c, "FN-MZERO")
    g = guide(c)
    assert g["focus"][2] != 100, "no Suggested section when SUGGEST is off: %s" % (g,)
    c2, _ = spawn(args=("-t", "14", "-1", "sine"))
    time.sleep(6)
    assert guide(c2)["n"] == 0, "a clean sine is not worth a suggestion"


def test_suggest_entry_on_the_display_page_and_setting(spawn, on):
    c, d = spawn(args=("-t", "14", "-1", "sine"))
    assert guide(c)["suggest"] == 1
    c.ui_key(K["MENU-DISPLAY"])
    assert wait_for(lambda: c.status()["menu_page"] == PG_DISP, timeout=8)
    press(c, "FN-6"); press(c, "FN-6")                                      # the third column: entries 10 .. 14
    press(c, "FN-2")                                                        # entry 11: SUGGEST
    assert wait_for(lambda: guide(c)["suggest"] == 0, timeout=10)
    c.request(0x43, 0x7e)
    time.sleep(1.0)
    assert "suggest=0" in (d / "settings.cfg").read_text()


def test_bus_candidate_is_a_suggestion_and_the_offer_wins_over_tips(spawn, on):
    import analysis_synth as syn
    r = syn.can_record([(0x2B0, list(range(8))), (0x123, [0xDE, 0xAD])], 500000, 400)
    rec = np.asarray(r[0] if isinstance(r, tuple) else r, dtype=np.int8)
    c, _ = spawn(files={"r1.raw": rec.tobytes(), "settings.cfg": "bvm=1\n"}, args=("-t", "14", "-1", "file:r1.raw:400", "-2", "dc"))
    g = suggests(c, "bus", timeout=25)
    assert g, "a recognised bus is suggested (BUS VIEW, entry NOW)"
    s = [x for x in g["sug"] if x["rule"] == SG["bus"]][0]
    assert (s["pg"], s["e"]) == (PG_BUS, 1)
    assert wait_for(lambda: guide(c)["winner"] == 4, timeout=10), "the offer card is the winner of the arbiter"
    c.request(0x43, 0x6e, bytes([9, TIP["scheme"]]))
    time.sleep(3)
    assert not dump(c)["badges"] & 2, "no tip while the offer waits for a click"


# (b) pointers, tips
def test_tip_points_at_its_entry_and_f0_opens_the_page(spawn, on):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    c.request(0x43, 0x6e, bytes([2]))                                        # forget the seen tips
    c.request(0x43, 0x6e, bytes([9, TIP["scheme"]]))
    g = wait_for(lambda: (gg := guide(c)) and gg["target_live"] and gg, timeout=30)
    assert g and (g["tpg"], g["te"]) == (PG_SYS, 12), g
    assert wait_for(lambda: any("F0 ->" in p["text"] for p in dump(c)["prims"]), timeout=4), "the badge says where to press"
    press(c, "FN-0")                                                         # F0 opens the page of the pointer
    assert c.status()["menu_page"] == PG_SYS
    frames = []
    for _ in range(8):
        frames.append(np.asarray(c.screenshot())[210:295, 400:530].tobytes())  # the tile of entry 12: third row of the third column
        time.sleep(0.25)
    assert len(set(frames)) >= 2, "the tile blinks (its border and the key name: F3, the key of its row)"
    press(c, "FN-3")                                                         # entry 12 = third row of the third column (5 + 5 + 5 + 3 entries) = F3: the colour scheme
    assert wait_for(lambda: guide(c)["target_live"] == 0, timeout=3), "pressing the entry ends the pointer"


@pytest.mark.parametrize("tip,pg,e", [("annotate", PG_DISP, 8), ("sound", PG_SYS, 11)])
def test_fixed_targets(spawn, on, tip, pg, e):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    c.request(0x43, 0x6e, bytes([2]))
    c.request(0x43, 0x6e, bytes([9, TIP[tip]]))
    g = wait_for(lambda: (gg := guide(c)) and gg["target_live"] and gg, timeout=30)
    assert g and (g["tpg"], g["te"]) == (pg, e), g


def test_welcome_once_and_remembered(spawn, on):
    c, d = spawn(args=("-t", "14", "-1", "sine"))
    assert wait_for(lambda: dump(c)["tips_seen"] & (1 << TIP["welcome"]), timeout=15), "the welcome text on the first start"
    c.request(0x43, 0x7e)
    time.sleep(1.0)
    assert "tips=" in (d / "settings.cfg").read_text()
    c2, _ = spawn(args=("-t", "14", "-1", "sine"), d=d)
    assert dump(c2)["tips_seen"] & (1 << TIP["welcome"]), "seen state comes back from settings.cfg"
    time.sleep(6)
    assert not any("Welcome" in p["text"] for p in dump(c2)["prims"]), "never again"


def test_first_use_of_the_knob_menu_queues_the_pin_tip_and_marks_the_menu_tip_seen(spawn, on):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    c.request(0x43, 0x6e, bytes([2]))
    press(c, "FN-MZERO")
    assert dump(c)["tips_seen"] & (1 << TIP["menu"]), "the user found the knob menu: that tip is not needed"
    c.ui_key(K["FN-MZERO"])
    assert wait_for(lambda: dump(c)["tips_seen"] & (1 << TIP["pins"]), timeout=30), "the pin tip follows when the menu is closed"


def test_bus_view_blocks_tips_and_tour(spawn, on):
    import analysis_synth as syn
    r = syn.can_record([(0x2B0, list(range(8))), (0x123, [0xDE, 0xAD])], 500000, 400)
    rec = np.asarray(r[0] if isinstance(r, tuple) else r, dtype=np.int8)
    c, _ = spawn(files={"r1.raw": rec.tobytes()}, args=("-t", "14", "-1", "file:r1.raw:400", "-2", "dc"))
    time.sleep(10)                                                           # the bus becomes sure and opens (mode Auto)
    c.request(0x43, 0x6e, bytes([2]))
    c.request(0x43, 0x6e, bytes([9, TIP["menu"]]))
    time.sleep(4)
    assert not dump(c)["badges"] & 2, "no tip over the bus view"
    assert c.request(0x43, 0x6e, bytes([5])) == b"\x02", "no tour over the bus view"


# (c) the tour keeps measurements
def tour_to(c, kind_name, tries=10):
    names = ["period", "frequency", "pk-pk", "high level", "low level", "rise time", "fall time", "overshoot", "duty", "high pulse", "low pulse"]
    want = names.index(kind_name)
    for _ in range(tries):
        if guide(c)["tkind"] == want:
            return True
        c.ui_key(K["FN-MRIGHT"])
        time.sleep(0.6)
    return False


def test_tour_v0_steps_keeps_and_clears(spawn, on):
    c, d = spawn(args=("-t", "14", "-1", "square:100000:50"))
    assert ready(c, "period") or ready(c, "rise time")
    assert c.request(0x43, 0x6e, bytes([5])) == b"\x00"
    assert wait_for(lambda: dump(c)["tour"], timeout=3)
    k0 = guide(c)["tkind"]
    c.ui_key(K["FN-MRIGHT"])
    assert wait_for(lambda: dump(c)["tour"] == 1 and dump(c)["tour_step"] != 0, timeout=3), "V0 right steps to the next feature (the tour goes on)"
    c.ui_key(K["FN-MLEFT"])
    assert wait_for(lambda: dump(c)["tour_step"] == 0, timeout=3)
    time.sleep(4)
    assert dump(c)["tour"] == 1 and dump(c)["tour_step"] == 0, "after a V0 turn the tour waits for the user"
    assert tour_to(c, "rise time"), "the square wave has a rise time step"
    c.ui_key(K["FN-MZERO"])                                                  # click: keep it
    g = wait_for(lambda: (gg := guide(c)) and gg["sub"] != (0, 0) and gg, timeout=3)
    assert g and g["nsv"] == 1, g
    assert c.ui_key(K["HZ-TBADD"]) == 0                                      # any other key ends the tour
    d1 = wait_for(lambda: (dd := dump(c)) and not dd["tour"] and dd, timeout=3)
    assert d1 and d1["view"] == (2022 - 1600, 3200)
    c.request(0x43, 0x7e)
    assert wait_for(lambda: (d / "settings.cfg").exists() and "sub0=" in (d / "settings.cfg").read_text(), timeout=6)
    cfg = (d / "settings.cfg").read_text()
    assert "sub0=" in cfg and "sub0=0\n" not in cfg, cfg
    assert any(("m1%d=7" % i) in cfg for i in range(3)), "rise time (7) is on one of the CH1 cards: " + cfg


def test_tour_hold_forgets_what_was_kept(spawn, on):
    c, _ = spawn(args=("-t", "14", "-1", "square:100000:50"))
    assert ready(c, "period") or ready(c, "rise time")
    c.request(0x43, 0x6e, bytes([5]))
    assert wait_for(lambda: dump(c)["tour"], timeout=3)
    assert tour_to(c, "rise time")
    c.ui_key(K["FN-MZERO"])
    assert wait_for(lambda: guide(c)["sub"] != (0, 0), timeout=3)
    v0_hold(c)
    assert wait_for(lambda: guide(c)["sub"] == (0, 0) and guide(c)["nsv"] == 0, timeout=3), "hold clears the kept measurements"
    assert dump(c)["tour"] == 1, "the tour goes on"


def test_kept_rise_time_is_drawn_in_auto(spawn, on):
    c, _ = spawn(args=("-t", "14", "-1", "square:100000:50"))
    assert ready(c, "period") or ready(c, "rise time")
    texts0 = " | ".join(p["text"] for p in dump(c)["prims"])
    c.request(0x43, 0x6e, bytes([5]))
    assert wait_for(lambda: dump(c)["tour"], timeout=3)
    assert tour_to(c, "rise time")
    c.ui_key(K["FN-MZERO"])
    c.ui_key(K["HZ-TBADD"])                                                  # a changed time base: the calm display starts its phase of 3 s again
    assert wait_for(lambda: (t1 := " | ".join(p["text"] for p in dump(c)["prims"])) != texts0 and len(t1) > len(texts0), timeout=12), (texts0, " | ".join(p["text"] for p in dump(c)["prims"]))


# (d) the texts
def test_stale_texts_are_gone():
    import re
    from test_otd_host import OTD_DIR
    allsrc = {f: (OTD_DIR / f).read_text() for f in ("extras.c", "menu.c", "menu_help.inc", "tips.c")}
    for f, t in allsrc.items():
        assert "F1..F7" not in t and "F1 .. F7 press" not in t, f
        assert "10 s without a key" not in t, f
        assert "F0..F7 are rows 1-8" not in t, f
    assert "60 s without a key" in allsrc["extras.c"]
    assert "F1..F5" in allsrc["menu_help.inc"] and "F6" in allsrc["menu_help.inc"]
    assert "pulse or overtime trigger locks its start" in allsrc["tips.c"]
    k = re.search(r'help_knobs\[\] = \{(.*?)0\};', allsrc["extras.c"], re.S).group(1)
    for word in ("knob menu", "bus view", "tour", "pin"):
        assert word in k, word
