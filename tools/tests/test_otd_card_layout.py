"""The carousel (section strip, half-turn leaps, geometry from regions and the UI
zoom, pixel test), the F menu (balanced columns, larger text, UI zoom), the sounds for bus sure and glitches, guidance texts, named setup snapshots."""
import struct
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from test_otd_host import binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_keys2 import CODES, press  # noqa: F401
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)

PG_CAR = 22
CAR_X, CAR_Y, CAR_W, CAR_H = 392, 34, 408, 444
SECX = 800 - 5                                                  # strip of section marks: x 795..798


def tail(c):
    """(focus index, list length) of the carousel: the tail of the guide dump (link 0x6e op 7)"""
    r = c.request(0x43, 0x6e, b"\x07")
    n = r[2]
    o = 23 + 60 * n
    return struct.unpack("<HH", r[o:o + 4])


def open_car(spawn, zoom=100, steps=3, settings=""):
    c, d = spawn(files={"settings.cfg": f"uizoom={zoom}\n{settings}"}, args=("-t", "14", "-1", "sine"))
    time.sleep(0.5)
    press(c, "FN-MZERO")
    assert c.status()["menu_page"] == PG_CAR
    for _ in range(steps):
        c.ui_key(K["FN-MRIGHT"]); time.sleep(0.3)               # slow turns: one entry per two detents
    time.sleep(0.8)
    return c, d


def lum(v):
    v = int(v)
    return ((v >> 11) & 31) * 8 * 3 + ((v >> 5) & 63) * 4 * 6 + (v & 31) * 8


# 1. carousel
@pytest.mark.parametrize("zoom", [100, 150])
def test_carousel_pixels_follow_the_geometry(spawn, zoom):
    c, _ = open_car(spawn, zoom)
    fb = np.asarray(c.screenshot()).astype(np.int64)
    fh = 150 * zoom // 100
    top = CAR_Y + CAR_H // 2 - fh // 2
    x = CAR_X + 40
    gap = fb[top - 2, x]
    assert fb[top + 3, x] != gap and fb[top - 2, x] == gap and fb[top + fh + 1, x] == gap, "the focused card has the height fh, 3 px gaps around it"
    assert fb[top + fh // 2, x] != gap
    accent = fb[top + 20, CAR_X + 7]
    assert fb[top, x] == accent, "the top line of the focused card has the colour of its section bar"

    def run_above(y):                                           # rows of the card right above y (until the gap colour)
        n = 0
        while fb[y - 1 - n, x] != gap:
            n += 1
        return n
    h1 = run_above(top - 3)
    assert h1 == 50 * zoom // 100, f"first neighbour: {h1}"
    # the cards above get smaller (50, 38, 28 px at 100 %) and their labels dimmer (text, text2, text3)
    def label_lum(y0, y1):
        return max(lum(v) for v in fb[y0:y1, CAR_X + 20:CAR_X + 140].ravel())
    y, hs, ls = top - 3, [], []
    for _ in range(3):
        h = run_above(y) if y > CAR_Y + 4 and fb[y - 1, x] != gap else 0
        if h == 0:
            break
        ls.append(label_lum(y - h, y)); hs.append(h)
        y -= h + 3
    assert hs == [v * zoom // 100 for v in (50, 38, 28)][:len(hs)] and len(hs) >= 1, hs
    assert all(a > b for a, b in zip(ls, ls[1:])), ls


def test_section_strip_marks_every_section_and_highlights_the_current_one(spawn):
    c, _ = open_car(spawn)
    fb = np.asarray(c.screenshot()).astype(np.int64)
    col = fb[CAR_Y + 4:CAR_Y + CAR_H - 4, SECX + 1]
    colours = {int(v) for v in col}
    assert len(colours) >= 8, "one colour per section, brighter for the current one"
    bright = [i for i in range(1, len(col)) if col[i] != col[i - 1]]
    assert len(bright) >= 12, "segments are separated"
    tick = [y for y in range(CAR_Y, CAR_Y + CAR_H) if fb[y, SECX - 2] != fb[y, SECX - 3] or fb[y, SECX - 2] == fb[CAR_Y + 10, SECX - 2]]
    assert tick
    f0, n = tail(c)
    # a quick turn jumps to the next section: the highlighted segment moves down
    def bright_rows(img):
        c2 = img[CAR_Y + 4:CAR_Y + CAR_H - 4, SECX + 1]
        mx = max(lum(v) for v in c2)
        return [i for i, v in enumerate(c2) if lum(v) == mx]
    r0 = bright_rows(fb)
    for _ in range(3):
        c.ui_key(K["FN-MRIGHT"])
    time.sleep(0.8)
    f1, n1 = tail(c)
    assert f1 > f0 and n1 == n
    fb2 = np.asarray(c.screenshot()).astype(np.int64)
    assert bright_rows(fb2)[0] > r0[0], "the highlighted segment moved with the focus"


def test_half_turn_leaps_over_a_24th_of_the_list(spawn):
    c, _ = open_car(spawn, steps=0)
    time.sleep(0.4)
    idx = []
    for _ in range(12):                                         # a fast half turn: 8 detents in far less than 300 ms
        c.ui_key(K["FN-MRIGHT"])
        idx.append(tail(c)[0])
    n = tail(c)[1]
    assert n > 100
    deltas = [b - a for a, b in zip(idx, idx[1:])]
    assert max(deltas[6:]) >= n // 24, (deltas, n)
    assert idx[-1] > idx[0]
    time.sleep(0.5)                                             # and back: the direction change starts a new gesture
    c.ui_key(K["FN-MLEFT"])
    assert tail(c)[0] < idx[-1]


# 2. F menu
def tiles(fb, c, nrows=5, w=130, y0=34, h=444):
    """per column of the menu: which rows hold a solid tile (the panel colour) and which a faint empty slot"""
    rowh = h // nrows
    x = 668 - c * (w + 4) + w // 2
    return [int(fb[y0 + r * rowh + 3, x]) for r in range(nrows)]


def test_menu_columns_are_balanced(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    c.ui_key(K["MENU-UTILITY"])                                 # 18 entries on 5 rows: 5 + 5 + 5 + 3 (the pairing entries 16 and 17 are on this page; 16 entries were 4 + 4 + 4 + 4, not 5 + 5 + 5 + 1)
    time.sleep(0.8)
    fb = np.asarray(c.screenshot()).astype(np.int64)
    solid = [tiles(fb, col) for col in range(4)]
    for col, n in enumerate((5, 5, 5, 3)):
        assert len({solid[col][r] for r in range(n)}) == 1, solid[col]          # n equal tiles
        for r in range(n, 5):
            assert solid[col][r] != solid[col][0], f"column {col}: slot {r} is empty"
    # F5 of the first column is the entry KEYS (a read only line): nothing is changed
    press(c, "FN-5")
    time.sleep(0.3)
    assert c.status()["menu_page"] == 4


def test_menu_entries_of_a_balanced_column_follow_the_f_keys(spawn):
    c, d = spawn(files={"settings.cfg": "sound=2\nclick=1\ngeiger=1\n"}, args=("-t", "14", "-1", "sine"))
    c.ui_key(K["MENU-UTILITY"])
    press(c, "FN-6")                                            # MODE: second column = entries 5..9 (DEAD TIME, REC RATE, KEY LEDS, MENU ROWS, SOUND)
    time.sleep(0.3)
    press(c, "FN-3")                                            # F3 = row 3 = entry 7 KEY LEDS
    time.sleep(0.5)
    assert "ledlevel=0" in (d / "settings.cfg").read_text() or "led" in (d / "settings.cfg").read_text()


def test_ui_zoom_widens_the_tiles_and_text_and_is_a_setting(spawn):
    c, d = spawn(files={"settings.cfg": "uizoom=150\n"}, args=("-t", "14", "-1", "sine"))
    c.ui_key(K["MENU-UTILITY"])
    time.sleep(1.0)
    fb = np.asarray(c.screenshot()).astype(np.int64)
    tw = 130 * 150 // 100 & ~1
    x0 = 798 - tw
    panel = fb[3 + 34, x0 + tw // 2]
    gap = fb[3 + 34, x0 - 2]
    assert panel != gap and fb[3 + 34, x0 + tw - 2] == panel, "column 0 spans 798 - tile width .. 798"
    for col in range(1, 4):                                     # the other columns: one tile width + gap further left
        x = x0 - col * (tw + 4)
        assert fb[3 + 34, x + tw // 2] == panel and fb[3 + 34, x - 2] == gap, col
    # the label text is larger than at 100 %: more lit pixels in the label band of the first tile
    c1, _ = spawn(args=("-t", "14", "-1", "sine"))
    c1.ui_key(K["MENU-UTILITY"]); time.sleep(1.0)
    fb1 = np.asarray(c1.screenshot()).astype(np.int64)

    def lit(img, x, w):
        band = img[40:62, x:x + w]
        return (np.array([[lum(v) for v in row] for row in band]) > 1000).sum()
    assert lit(fb, x0 + 8, 130) > lit(fb1, 668 + 8, 110) * 1.3
    c2, d2 = spawn(args=("-t", "14", "-1", "sine"))
    c2.ui_key(K["MENU-DISPLAY"])                                # UI ZOOM is entry 12 of the Display page: walk there and click
    for _ in range(13):
        c2.ui_key(K["FN-MRIGHT"])
    press(c2, "FN-MZERO")
    cfg = d2 / "settings.cfg"
    assert wait_for(lambda: cfg.exists() and "uizoom=125" in cfg.read_text(), 4), "UI ZOOM saved as 125"


# 3. bus view: bubbles, curve of old items
def bus_uart(spawn, monkeypatch, settings="bvy=1\n", text="Hello, bus!"):
    import analysis_synth as syn
    from test_otd_busview import state
    a = syn.uart_record(text, 115200, 2000)
    monkeypatch.setenv("OTD_HINT_MS", "250")
    c, d = spawn(files={"r1.raw": np.asarray(a, dtype=np.int8).tobytes(), "settings.cfg": settings}, args=("-t", "16", "-1", "file:r1.raw:2000", "-2", "dc"))
    assert wait_for(lambda: state(d).get("state") == "active", timeout=25)
    return c, d, state


def test_old_items_keep_a_coarse_min_max_curve(spawn, monkeypatch):
    c, d, state = bus_uart(spawn, monkeypatch)
    assert wait_for(lambda: int(state(d).get("srec", 0)) >= 9 and int(state(d).get("sn", 0)) > 20, timeout=30), state(d)
    c.ui_key(K["FN-MLEFT"])
    seen = 0
    for _ in range(int(state(d)["sn"]) + 5):
        c.ui_key(K["FN-MLEFT"])
        if int(state(d).get("env", 0)) > 0:
            seen = 1
            break
    assert seen, "stepping back over the records of the stream reaches an item whose raw record is gone: its envelope is shown"
    time.sleep(0.5)
    fb = np.asarray(c.screenshot()).astype(np.int64)
    strip = fb[300:420, 20:640]
    assert len({int(v) for v in strip.ravel()}) > 6, "the envelope strip is drawn"


def test_start_stop_and_error_bubbles_are_placed_by_the_overlay_placement(spawn, monkeypatch):
    import struct
    from test_otd_busview import SIM, sim, state
    gen, tb, period, _ = SIM["i2c"]
    a, b = gen()
    c, d = sim(spawn, monkeypatch, "i2c", tb, a, b, period)
    assert wait_for(lambda: state(d).get("state") == "active", timeout=25)

    def bubbles():
        r = c.request(0x43, 0x6e, bytes([10]))
        return r[-2]
    assert wait_for(lambda: bubbles() >= 1, timeout=10), "S / P are too narrow for their text: bubbles with a leader"
    assert bubbles() <= 8
    time.sleep(0.8)
    g0 = int(state(d)["gen"])
    fb1 = np.asarray(c.screenshot()).astype(np.int64)[40:430, 20:650]
    time.sleep(1.5)
    assert int(state(d)["gen"]) == g0, "the view redraws without a change"
    assert (np.asarray(c.screenshot()).astype(np.int64)[40:430, 20:650] == fb1).all(), "a placed bubble does not flicker"


# 4. sounds
from test_otd_insight import unit  # noqa: E402,F401  (the C harness of insight.c, overlay.c, tour.c, tips.c)


def test_a_record_with_a_glitch_gives_a_geiger_tick_a_regular_one_does_not(unit):
    g = unit("glitch:60:-40:40:2000:2")
    assert g["TICKS"][0] >= 1, "insight_on_record calls snd_tick for a live record with a glitch feature"
    assert unit("sq:60:50:2:-40:40")["TICKS"][0] == 0, "regular pulses: no tick"


def test_bus_sure_plays_its_tone_once_and_the_setting_silences_it(spawn, monkeypatch):
    import analysis_synth as syn
    from test_otd_busview import SIM, sim, state
    from test_otd_sound import log, cfg
    gen, tb, period, _ = SIM["i2c"]
    a, b = gen()
    c, d = sim(spawn, monkeypatch, "i2c", tb, a, b, period)
    assert wait_for(lambda: state(d).get("state") == "active", timeout=25)
    assert wait_for(lambda: log(d, "seq_bus_sure", "ok"), 3), "the tone when the bus view locks on"
    time.sleep(1.5)
    assert len(log(d, "seq_bus_sure")) == 1, "once per lock, not per record"
    c2, d2 = sim(spawn, monkeypatch, "i2c", tb, a, b, period, extra=())
    c3, d3 = spawn(files={"settings.cfg": "bussound=0\n", "r1.raw": np.asarray(a, dtype=np.int8).tobytes(), "r2.raw": np.asarray(b, dtype=np.int8).tobytes()},
                   args=("-t", str(tb), "-1", f"file:r1.raw:{period}", "-2", f"file:r2.raw:{period}"))
    assert wait_for(lambda: state(d3).get("state") == "active", timeout=25)
    time.sleep(1.0)
    assert not log(d3, "seq_bus_sure"), "BUS SOUND off: silent"


def test_bus_sound_entry_is_in_the_display_page_and_saved(spawn):
    c, d = spawn(args=("-t", "14", "-1", "sine"))
    c.ui_key(K["MENU-DISPLAY"])
    for _ in range(14):                                          # entry 13 = BUS SOUND
        c.ui_key(K["FN-MRIGHT"])
    press(c, "FN-MZERO")
    cfgf = d / "settings.cfg"
    assert wait_for(lambda: cfgf.exists() and "bussound=0" in cfgf.read_text(), 4), "On -> Off saved"


# 6. setup snapshots
def snaps(c):
    r = c.request(0x43, 0x6e, bytes([13, 3, 0]))
    assert r[0] == 0 and r[1] == 0
    cur = r[2]
    names = [r[4 + 21 * i:4 + 21 * i + 20].split(b"\0")[0].decode() for i in range(2)]
    return cur, [bool(r[3 + 21 * i]) for i in range(2)], names


def snap_cmd(c, cmd, slot=0):
    r = c.request(0x43, 0x6e, bytes([13, cmd, slot]))
    assert r[0] == 0
    return r[1]


def test_setup_snapshots_save_load_swap_and_suggest(spawn, monkeypatch):
    from test_otd_guidance import guide, on  # noqa: F401
    monkeypatch.setenv("OTD_INSIGHT", "1")
    c, d = spawn(args=("-t", "14", "-1", "sine"))
    cur, used, names = snaps(c)
    assert cur == 255 and used == [False, False]
    time.sleep(2.5)                                                        # the card values settle: the name comes from the signal
    assert snap_cmd(c, 0, 0) == 0
    cur, used, names = snaps(c)
    assert used == [True, False] and cur == 0 and names[0], names
    assert "kHz" in names[0] or "/div" in names[0], names
    tb0 = c.status()["tb"]
    assert c.config(tb=tb0 + 2) == 0                                       # another time base: the saved setup differs now
    g = wait_for(lambda: (gg := guide(c)) and any(s["rule"] == 6 for s in gg["sug"]) and gg, timeout=12)
    assert g, "a saved setup that differs appears in the Suggested section"
    s = [x for x in g["sug"] if x["rule"] == 6][0]
    assert (s["pg"], s["e"]) == (2, 6) and "Saved setup A" in s["why"], s
    assert snap_cmd(c, 0, 1) == 0                                          # B = tb0 + 2
    assert snap_cmd(c, 2) == 0                                             # SWAP: B was current: edits back into B, A is loaded
    assert wait_for(lambda: c.status()["tb"] == tb0, timeout=3), "swap loaded A"
    assert snaps(c)[0] == 0
    assert snap_cmd(c, 2) == 0
    assert wait_for(lambda: c.status()["tb"] == tb0 + 2, timeout=3), "and back to B"
    assert snap_cmd(c, 1, 0) == 0 and wait_for(lambda: c.status()["tb"] == tb0, timeout=3)
    assert snap_cmd(c, 1, 5) == 1, "bad slot"
    names = snaps(c)[2]
    c.request(0x43, 0x7e)
    time.sleep(0.8)
    cfgt = (d / "settings.cfg").read_text()
    assert "snaa0=" in cfgt and "snab0=" in cfgt and "snapcur=" in cfgt
    c2, _ = spawn(d=d, args=("-t", "14", "-1", "sine"))
    time.sleep(0.6)
    cur2, used2, names2 = snaps(c2)
    assert used2 == [True, True] and names2 == names, "the setups and their names survive a restart"


def test_setup_menu_entries_click_saves_then_loads(spawn):
    c, d = spawn(args=("-t", "14", "-1", "sine"))
    c.ui_key(K["MENU-ACQUIRE"])
    for _ in range(7):                                                     # entry 6 = SETUP A
        c.ui_key(K["FN-MRIGHT"])
    press(c, "FN-MZERO")                                                   # empty: a click saves
    assert wait_for(lambda: snaps(c)[1][0], timeout=3)
    tb0 = c.status()["tb"]
    c.config(tb=tb0 + 1)
    press(c, "FN-MZERO")                                                   # value mode of the entry, then the next click presses: loads
    press(c, "FN-MZERO")
    assert wait_for(lambda: c.status()["tb"] == tb0, timeout=3), "a click on a saved setup loads it"
