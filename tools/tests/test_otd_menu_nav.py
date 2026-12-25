"""Menu navigation of otd (docs/ui/menu_navigation.md): the V0 knob walks through the entries, a click presses and switches to value mode,
holding opens PIN / UNPIN, a click with the menu closed opens the pinned menu; columns of menu_rows entries, F6 = next column.
Physical keys go through the simulated key register (0x67), turns through UI_KEY FN-MLEFT / FN-MRIGHT."""
import time

import numpy as np

from hantek import KEY_INDEX as K
from test_otd_host import binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_keys2 import CODES, press  # noqa: F401
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)

PG_HORIZ, PG_SYS, PG_PIN, PG_CTX, PG_CAR = 0, 4, 20, 21, 22


def v0_down(c):
    assert c.request(0x43, 0x67, CODES["FN-MZERO"].to_bytes(2, "little")) == b"\x00"


def v0_up(c):
    c.request(0x43, 0x67, (CODES["FN-MZERO"] + 1).to_bytes(2, "little"))


def tb(c):
    return c.status()["tb"]


def test_click_with_the_menu_closed_opens_the_knob_menu(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    assert c.status()["menu_page"] == -1
    press(c, "FN-MZERO")
    assert c.status()["menu_page"] == PG_CAR


def test_walk_click_and_value_mode(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    c.ui_key(K["HZ-MENU"])
    assert c.status()["menu_page"] == PG_HORIZ
    t0 = tb(c)
    c.ui_key(K["FN-MRIGHT"]); c.ui_key(K["FN-MRIGHT"])                      # walk: entry 0 (TIME/DIV -), entry 1 (TIME/DIV +)
    assert tb(c) == t0, "walking changes nothing"
    press(c, "FN-MZERO")                                                    # click: presses TIME/DIV + and enters value mode
    assert wait_for(lambda: tb(c) == t0 + 1, timeout=3)
    c.ui_key(K["FN-MRIGHT"])
    assert wait_for(lambda: tb(c) == t0 + 2, timeout=3), "value mode: right = plus"
    c.ui_key(K["FN-MLEFT"])
    assert wait_for(lambda: tb(c) == t0 + 1, timeout=3), "value mode: left = minus"
    press(c, "FN-MZERO")                                                    # click: back to walking
    c.ui_key(K["FN-MRIGHT"])
    time.sleep(0.3)
    assert tb(c) == t0 + 1, "walking again: the value stays"


def test_knob_menu_remembers_its_place_and_pins(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    press(c, "FN-MZERO")                                                    # opens at the start of the list
    assert c.status()["menu_page"] == PG_CAR
    c.ui_key(K["FN-MRIGHT"]); time.sleep(0.35)                              # slow turn: one entry (TIME/DIV +)
    v0_down(c); time.sleep(0.9); v0_up(c)                                   # hold: pin it
    c.ui_key(K["FN-MZERO"])                                                 # remote key closes the menu
    assert c.status()["menu_page"] == -1
    t0 = tb(c)
    press(c, "FN-MZERO")                                                    # opens again where it was left
    assert c.status()["menu_page"] == PG_CAR
    press(c, "FN-MZERO")                                                    # click presses TIME/DIV +
    assert wait_for(lambda: tb(c) == t0 + 1, timeout=3)


def test_fast_turning_jumps_between_sections(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    press(c, "FN-MZERO")
    t0 = tb(c)
    for _ in range(3):
        c.ui_key(K["FN-MRIGHT"])                                            # three quick detents: three sections on
    time.sleep(0.3)
    press(c, "FN-MZERO")                                                    # presses an entry far from TIME/DIV: the time base is not what changed
    time.sleep(0.4)
    assert tb(c) == t0, "the focus left the Horizontal page"


def test_second_column_is_an_overlay_and_f6_moves_on(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    time.sleep(0.5)
    base = np.asarray(c.screenshot()).copy()
    c.ui_key(K["MENU-UTILITY"])                                             # System: 9 entries = 2 columns of 5 rows
    time.sleep(0.5)
    one = np.asarray(c.screenshot()).copy()
    left = (slice(40, 470), slice(534, 664))
    assert (one[left] != base[left]).mean() > 0.3, "the second column covers the grid next to the first"
    press(c, "FN-6")                                                        # MODE key: next column, F tags move there
    time.sleep(0.5)
    two = np.asarray(c.screenshot()).copy()
    assert (two != one).any()
    press(c, "FN-0")                                                        # MENU ON/OFF closes
    time.sleep(0.5)
    assert c.status()["menu_page"] == -1
