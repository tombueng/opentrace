"""End-to-end, menus: open every page of the soft-key menus with the keys, read the tiles from the picture and compare the labels with the manual
(docs/manual/05-menus.md). Every tile must be legible (every ink pixel explained by glyphs) and none may run out of its tile."""
import time

import pytest

from e2e import displayjudge as dj
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401
from hantek import KEY_INDEX as K

# (menu key, presses, page title, labels the manual lists; a label matches when the tile text starts with it)
PAGES = [
    ("HZ-MENU", 1, "Horizontal", ["TIME/DIV -", "TIME/DIV +", "SAMPLE RATE", "WINDOW", "POSITION -", "POSITION +", "ZOOM", "CENTER"]),
    ("TG-MENU", 1, "Trigger", ["EDGE", "LEVEL -", "LEVEL +", "MODE", "SENSITIVITY", "LEVEL 0", "LEVEL 50", "HOLDOFF -", "HOLDOFF +"]),
    ("TG-MENU", 2, "Trigger type", ["TYPE", "POLARITY", "WHEN", "TIME -", "TIME +"]),
    ("MENU-ACQUIRE", 1, "Acquire", ["RUN / STOP", "SINGLE", "PERSISTENCE", "AVERAGING", "DETECT", "HISTORY", "SETUP A", "SETUP B", "SWAP A/B", "COMPARE"]),
    ("MENU-DISPLAY", 1, "Display", ["CARDS", "HISTOGRAM", "SPECTRUM", "BRIGHTNESS -", "BRIGHTNESS +", "DETECT", "AUTO HINT", "RIGHT CARDS", "ANNOTATE",
                                    "TOUR BADGE", "TIPS", "SUGGEST", "UI ZOOM", "BUS SOUND", "V0 SPEED", "TOUR TEXT", "TOUR SPEED"]),
    ("MENU-UTILITY", 1, "System", ["SLEEP", "VERSION", "INFO", "F KEYS", "KEYS", "DEAD TIME", "REC RATE", "KEY LEDS", "MENU ROWS", "SOUND", "KEY CLICK", "GEIGER",
                                   "COLOUR SCHEME", "BACKGROUND", "JINGLE", "DIRECT PWM", "PAIRED CLIENTS", "REVOKE ALL"]),
    ("MENU-MEASURE", 1, "Measure", ["CH1 CARD 1", "CH1 CARD 2", "CH1 CARD 3", "CH2 CARD 1", "CH2 CARD 2", "CH2 CARD 3", "DEFAULT", "TOAST CH"]),
    ("MENU-MEASURE", 2, "Log", ["LOG", "CLEAR", "ROWS", "SIZE", "FILE WRITES"]),
    ("MENU-CURSOR", 1, "Cursor", ["CURSORS", "SELECT", "MOVE -", "MOVE +", "STEP", "T2 - T1", "V1 - V2"]),
    ("MENU-CURSOR", 2, "History", ["BROWSE", "OLDER", "NEWER", "BACK 10", "FORWARD 10", "STORE", "CLEAR"]),
    ("MENU-CURSOR", 3, "Search", ["TYPE", "THRESH -", "THRESH +", "NEXT", "PREV", "RUN SEARCH", "CHANNEL"]),
    ("MENU-CURSOR", 4, "SW trigger", ["LIVE", "CHECKED", "MATCHES", "HIT LIST", "CLEAR", "CHECK"]),
    ("MENU-SR", 1, "Reference", ["SLOT", "STORE", "SHOW", "CLEAR", "ALL", "TIME BASE", "FILE"]),
    ("MENU-SR", 2, "Mask", ["MASK", "REFERENCE", "TOLERANCE V", "TOLERANCE T", "ON FAIL", "CHANNELS", "OUTLIERS"]),
    ("VT-MATH-MENU", 1, "Math", ["MATH M", "OPERATION", "SCALE", "CARDS", "M CARD 1", "M CARD 2", "M CARD 3"]),
    ("VT-MATH-MENU", 2, "Filter", ["CH1 FILTER", "CH1 CUTOFF", "CH2 FILTER", "CH2 CUTOFF", "DETECT ON M", "RAW DATA"]),
    ("VT-MATH-MENU", 3, "Spectrum", ["SPECTRUM", "PEAK TABLE", "WINDOW", "SOURCE", "FFT TIME"]),
    ("VT-MATH-MENU", 4, "Trend", ["TREND", "CHANNEL", "MEASURE", "RESTART", "VALUES", "MEAN"]),
    ("VT-CH1-MENU", 1, "CH1", ["COUPLING", "BW LIMIT", "PROBE", "INVERT", "CHANNEL", "V/DIV", "POSITION"]),
    ("VT-CH2-MENU", 1, "CH2", ["COUPLING", "BW LIMIT", "PROBE", "INVERT", "CHANNEL", "V/DIV", "POSITION"]),
]


def key(c, name):
    assert c.ui_key(K[name]) == 0


@pytest.mark.parametrize("menu,presses,title,labels", PAGES, ids=[f"{p[2]}" for p in PAGES])
def test_menu_page_shows_what_the_manual_lists(rig, menu, presses, title, labels):
    r = rig()
    r.settle(1.0)
    for _ in range(presses):
        key(r.c, menu)
        time.sleep(0.35)
    time.sleep(0.4)
    s = r.shot("menu_" + title.replace(" ", "_"))
    tiles = dj.read_menu(s.rgb)
    got = [t.label for t in tiles]
    missing = [l for l in labels if not any(g.upper().startswith(l.upper()) for g in got)]
    assert not missing, (title, "not shown:", missing, "got:", got)
    illegible = [(t.label, [round(x.coverage, 2) for x in t.reads]) for t in tiles if not t.legible]
    assert not illegible, illegible
    assert not [t.label for t in tiles if t.clipped], [t.label for t in tiles if t.clipped]
    crowded = [(t.label, t.tag_gap) for t in tiles if t.tag_gap is not None and t.tag_gap < 3]
    assert not crowded, ("label touches the F tag of its row", crowded)
