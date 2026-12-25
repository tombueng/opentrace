"""Paint order of the otd display (docs/ui/paint_order.md): every layer is drawn into `back` in a fixed z-order and the dirty rectangles are written to the
frame buffer once per tick. Three kinds of checks on the host build:
* flicker meter: the host build counts the pixels that are written twice with different values within one tick (link 0x6e op 17), so a layer that is copied
  to the screen and then overwritten by a higher one shows up as a count > 0 in that area
* the notice / toast / popups / ticker never write into the area of the menu (higher layer): the menu pixels stay equal, nothing transient
* the screen after incremental drawing equals the screen after a complete redraw (op 18) of the same state
Same host build as test_otd_host.py."""
import struct
import time

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from test_otd_keys2 import press  # noqa: F401
from test_otd_host import binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)

TW = 17          # 0x6e op: transient writes in a rectangle
REDRAW = 18      # 0x6e op: compose the whole screen again
NOTICE = 19      # 0x6e op: show a notice
PG_CAR = 22
NOTE = (22, 406, 320, 22)                 # notice (x, y, w, h)
TOAST = (346, 372, 300, 56)
POPS = (238, 44, 408, 124)                # histogram + spectrum popups
SCREEN = (0, 0, 800, 480)


def tw(c, rect=SCREEN, reset=0):
    x, y, w, h = rect
    r = c.request(0x43, 0x6e, bytes([TW, reset]) + struct.pack("<4H", x, y, w, h))
    assert r[0] == 0
    return struct.unpack("<I", r[1:5])[0]


def notice(c, text):
    c.request(0x43, 0x6e, bytes([NOTICE]) + text.encode() + b"\0")


def card(c, title, l1, l2, ttl=2):
    assert c.request(0x43, 0x73, bytes([2, ttl]) + f"{title}\0{l1}\0{l2}\0".encode()) == b"\x00"


def shot(c):
    return np.asarray(c.screenshot()).copy()


def settle(t=0.45):
    time.sleep(t)


def churn(c, rounds=12, texts=("Saved", "Autoset running ...", "no way back for this value: turn right", "ok"), toast=True, src=True):
    """notice texts of changing width and a changing signal (cards, toast numbers and bubbles change), 0.15 s apart"""
    for i in range(rounds):
        notice(c, texts[i % len(texts)])
        if src:
            c.set_src(0, ("sine:1000:50", "sine:2000:40", "square:1000:60")[i % 3])
        if toast and i % 4 == 1:
            card(c, "CAN 500 kbit/s", "ID 0x2B0 DLC 8", "data %02d" % i, 1)
        time.sleep(0.15)


def quiet(c):
    """bubbles on (annotations full), no tips, no suggestions, no tour badge: nothing changes on the screen by itself"""
    for op in ((1, 2), (3, 0), (8, 0), (4, 0)):
        c.request(0x43, 0x6e, bytes(op))
    time.sleep(0.5)


def menu_rect(ncols):
    x0 = 668 - 134 * (ncols - 1)
    return (x0, 34, 800 - x0, 444)


# (a) notice / toast over the menu
@pytest.mark.parametrize("page,rows,ncols", [("MENU-CURSOR", 7, 1), ("MENU-CURSOR", 5, 2), ("MENU-CURSOR", 3, 3)])
def test_notice_and_toast_leave_the_function_key_menu_alone(spawn, page, rows, ncols):
    c, _ = spawn(files={"settings.cfg": f"menurows={rows}\n"}, args=("-t", "14", "-1", "sine"))
    quiet(c)
    assert c.ui_key(K[page]) == 0
    settle(0.8)
    assert c.request(0x43, 0x6e, bytes([20]))[1] == ncols
    mr = menu_rect(ncols)
    before = shot(c)
    x, y, w, h = mr
    assert (before[y:y + h, x:x + w] != before[y:y + h, x:x + w][0, 0]).any()
    tw(c, SCREEN, 1)
    churn(c)
    assert tw(c, mr) == 0, "menu pixels were written twice in one tick"
    assert tw(c, NOTE) == 0 and tw(c, TOAST) == 0
    after = shot(c)
    assert (before[y:y + h, x:x + w] == after[y:y + h, x:x + w]).all(), "a message changed pixels of the menu"


def test_notice_and_toast_leave_the_knob_menu_alone(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    quiet(c)
    press(c, "FN-MZERO")
    assert wait_for(lambda: c.status()["menu_page"] == PG_CAR)
    settle(0.8)
    mr = (392, 34, 408, 444)
    before = shot(c)
    tw(c, SCREEN, 1)
    churn(c)
    assert tw(c, mr) == 0
    assert tw(c, NOTE) == 0
    after = shot(c)
    x, y, w, h = mr
    assert (before[y:y + h, x:x + w] == after[y:y + h, x:x + w]).all()
    assert tw(c) == 0


# (b) the other layers
def test_opening_and_closing_menus_writes_every_pixel_once(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    quiet(c)
    tw(c, SCREEN, 1)
    for page in ("MENU-CURSOR", "MENU-DISPLAY", "MENU-CURSOR"):
        for _ in range(2):                                                  # open, close
            c.ui_key(K[page])
            settle(0.3)
    press(c, "FN-MZERO")                                                    # knob menu
    settle(0.3)
    press(c, "FN-MZERO")
    settle(0.3)
    assert tw(c) == 0


def test_popups_with_notice_and_ticker(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    quiet(c)
    c.ui_key(K["MENU-DISPLAY"]); c.ui_key(K["FN-1"]); c.ui_key(K["FN-2"]); c.ui_key(K["MENU-DISPLAY"])      # histogram and spectrum
    assert wait_for(lambda: c.status()["popups"] == 3)
    settle(0.8)
    tw(c, SCREEN, 1)
    churn(c, 16)
    for _ in range(6):
        c.status()                                                          # remote commands feed the ticker
        time.sleep(0.1)
    assert tw(c, POPS) == 0
    assert tw(c, NOTE) == 0 and tw(c, TOAST) == 0
    assert tw(c, (22, 44, 440, 130)) == 0                                    # ticker
    c.ui_key(K["MENU-DISPLAY"]); c.ui_key(K["FN-1"]); c.ui_key(K["FN-2"]); c.ui_key(K["MENU-DISPLAY"])      # popups off again
    settle(0.6)
    print("popups", tw(c))


def test_bus_view_with_notice_menu_and_popup_keeps_the_view_intact(spawn, monkeypatch):
    """the bus view is part of the base of the layers above it: a notice that comes and goes leaves no hole in it, and menus over it do not make it redraw"""
    from test_otd_busview import SIM, sim, state
    gen, tb, period, _ = SIM["can"]
    a, b = gen()
    c, d = sim(spawn, monkeypatch, "can", tb, a, b, period)
    quiet(c)
    assert wait_for(lambda: state(d).get("state") == "active", timeout=25)
    time.sleep(4.5)                                                         # the notice of the bus view (hint) expires
    plot = (20, 40, 630, 390)
    ref = shot(c)
    tw(c, SCREEN, 1)
    churn(c, 12, toast=False, src=False)
    assert tw(c, NOTE) == 0
    assert tw(c, (14, 36, 640, 400)) == 0
    time.sleep(4.0)                                                         # the last notice expires
    gone = shot(c)
    x, y, w, h = plot
    dd = gone[y:y + h, x:x + w] != ref[y:y + h, x:x + w]
    ys, xs = np.nonzero(dd)
    assert not dd.any(), f"hole in the bus view: {dd.sum()} px x {xs.min() + x}..{xs.max() + x} y {ys.min() + y}..{ys.max() + y} gen {state(d).get('gen')}"
    g0 = state(d).get('gen')
    c.ui_key(K["MENU-CURSOR"])                                              # a menu over the view and away again
    settle(0.6)
    notice(c, "over the menu")
    settle(0.5)
    c.ui_key(K["MENU-CURSOR"])
    time.sleep(4.0)
    back = shot(c)
    c.request(0x43, 0x6e, bytes([REDRAW]))                                  # the view itself may have moved on (new records): the reference is a complete redraw of the same state
    settle(0.8)
    full = shot(c)
    dd = back != full
    dd[:34] = False                                                         # top bar (rate)
    dd[40:135, 20:470] = False                                              # the ticker (its lines age)
    dd[392:416, :] = False                                                  # the time axis of the live view moves on by itself
    assert not dd.any(), f"bus view differs from its complete redraw: {dd.sum()} px"


def test_trigger_marker_moves_without_a_flash(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    quiet(c)
    tw(c, SCREEN, 1)
    for _ in range(5):
        c.ui_key(K["TG-PADD"])
        time.sleep(0.15)
    for _ in range(10):
        c.ui_key(K["TG-PSUB"])
        time.sleep(0.15)
    settle(0.4)
    assert tw(c, (640, 34, 28, 402)) == 0
    assert tw(c) == 0


# (c) incremental == complete redraw
def equal_after_redraw(c, what, mask=None):
    """screen after incremental drawing == screen after a complete redraw of the same state (STOP: the traces stand still)"""
    time.sleep(4.0)                                                         # notices expire, popups and menus settle
    inc = shot(c)
    c.request(0x43, 0x6e, bytes([REDRAW]))
    settle(0.7)
    full = shot(c)
    diff = inc != full
    if mask is not None:
        diff &= mask
    ys, xs = np.nonzero(diff)
    assert not diff.any(), f"{what}: {diff.sum()} pixels differ, x {xs.min()}..{xs.max()}, y {ys.min()}..{ys.max()}"


def live_mask():
    """areas that change by themselves (the rate in the top bar, the sparklines of the cards): not compared"""
    m = np.ones((480, 800), bool)
    m[0:32, 480:600] = False
    m[40:175, 20:470] = False                                               # the remote ticker: its lines age with every screenshot request
    return m


def stop(c):
    c.ui_key(K["CT-RS"])
    settle(0.5)


@pytest.mark.parametrize("sequence", ["menus", "popups", "messages", "everything"])
def test_incremental_drawing_equals_a_complete_redraw(spawn, sequence):
    c, _ = spawn(files={"settings.cfg": "menurows=3\n"}, args=("-t", "14", "-1", "sine"))
    quiet(c)
    stop(c)
    if sequence in ("menus", "everything"):
        for page, n in (("MENU-CURSOR", 3), ("MENU-DISPLAY", 2), ("MENU-CURSOR", 1)):
            c.ui_key(K[page]); settle(0.35)
            notice(c, "notice over a menu"); settle(0.35)
            c.ui_key(K["FN-6"]) if n > 1 else None
            settle(0.3)
            c.ui_key(K[page]); settle(0.35)
        press(c, "FN-MZERO"); settle(0.4)
        notice(c, "notice over the knob menu"); card(c, "T", "a", "b", 1); settle(0.5)
        press(c, "FN-MZERO"); settle(0.4)
    if sequence in ("popups", "everything"):
        c.ui_key(K["MENU-DISPLAY"]); c.ui_key(K["FN-1"]); c.ui_key(K["FN-2"]); c.ui_key(K["MENU-DISPLAY"])
        settle(0.8)
        notice(c, "notice over the popups"); settle(0.4)
        c.ui_key(K["MENU-CURSOR"]); settle(0.4); c.ui_key(K["MENU-CURSOR"]); settle(0.4)
    if sequence in ("messages", "everything"):
        for t in ("short", "a longer notice text for the bottom", "x"):
            notice(c, t); settle(0.3)
        card(c, "CAN 500 kbit/s", "ID 0x2B0 DLC 8", "data 11 22", 1); settle(0.5)
        for _ in range(3):
            c.status()
    if sequence == "everything":
        c.ui_key(K["MENU-DISPLAY"]); c.ui_key(K["FN-1"]); c.ui_key(K["FN-2"]); c.ui_key(K["MENU-DISPLAY"]); settle(0.5)
    equal_after_redraw(c, sequence, live_mask())
