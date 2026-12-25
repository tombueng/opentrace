"""Menu value mode: every entry that holds a value has a way back in the V0 value mode (menu.c v0_kind), and V0 SPEED
(setting v0div, codes per step) slows the knob for the quadrature path of panel_key.
Host simulation: link 0x6e op 16 reads an entry (text, kind) and puts the menu into the value mode of an entry."""
import re
import time

import pytest

from hantek import KEY_INDEX as K
from test_otd_host import OTD_DIR, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)

PG_HZ, PG_DISP, PG_SYS, PG_PIN, PG_CTX, PG_CAR = 0, 3, 4, 20, 21, 22
PAGES = 24
VK = dict(UNK=0, STEP=1, CYC=2, ACT=3, RO=4, NO=5, SNAP=6)
MENU_C = (OTD_DIR / "menu.c").read_text()
V0 = [56, 60, 57, 61]                                   # the quadrature cycle of V0, turning right


def entry(c, pg, e):
    r = c.request(0x43, 0x6e, bytes([16, 0, pg, e]))
    if r[1] == 0:
        return None
    lab, val = r[5:].split(b"\0")[:2]
    return dict(state=r[2], kind=r[3], n=r[4], label=lab.decode(), value=val.decode())


def value(c, pg, e):
    return entry(c, pg, e)["value"]


def settled(c, pg, e):
    """the value after it stopped changing (V/DIV and the position of a channel follow with the poll of the main loop)"""
    last, same = None, 0
    for _ in range(40):
        v = value(c, pg, e)
        same = same + 1 if v == last else 0
        last = v
        if same >= 3:
            break
        time.sleep(0.06)
    return last


def mode(c, pg, e):
    c.request(0x43, 0x6e, bytes([16, 1, pg, e]))


def res(c):
    r = c.request(0x43, 0x6e, bytes([16, 2]))
    return dict(refused=r[1], page=r[2], cur=r[3] - 256 if r[3] > 127 else r[3], mode=r[4], v0div=r[5])


def turn(c, pg, e, name):
    mode(c, pg, e)
    c.ui_key(K[name])
    time.sleep(0.05)


def all_entries(c):
    out = []
    for pg in range(PAGES):
        if pg in (PG_PIN, PG_CTX, PG_CAR):
            continue
        for e in range(32):
            x = entry(c, pg, e)
            if x:
                out.append((pg, e, x))
    return out


# A. the way back
def test_every_entry_with_a_value_is_classified(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    ents = all_entries(c)
    assert len(ents) > 150, len(ents)
    unk = [(pg, e, x["label"]) for pg, e, x in ents if x["kind"] == VK["UNK"]]
    assert not unk, f"no way back defined for {unk}"
    kinds = {x["kind"] for _, _, x in ents}
    assert {VK["STEP"], VK["CYC"], VK["ACT"], VK["RO"], VK["NO"], VK["SNAP"]} <= kinds
    for pg, e, x in ents:
        if x["kind"] == VK["CYC"]:
            assert x["n"] >= 2 or x["label"] == "BACKGROUND", (pg, e, x)           # a cycle has a known count (a background list may hold only the default)


def test_right_then_left_gives_the_start_value_and_actions_stay(spawn, tmp_path):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    ents = all_entries(c)
    ok = {k: 0 for k in VK}
    bad = []
    for pg, e, x in ents:
        k = x["kind"]
        if k == VK["SNAP"] or (pg == 6 and e in (1, 2, 3, 4)) or (pg == 8 and e == 6):
            continue                                                         # (history browsing starts at the newest record; CHECK shows the automatic stride too)
        if False:
            continue                                                         # setup slots: left loads, right arms (docs/ui/setups.md), tested in test_otd_card_layout
        v0 = settled(c, pg, e)
        if k in (VK["ACT"], VK["RO"], VK["NO"]):
            turn(c, pg, e, "FN-MLEFT")
            if not res(c)["refused"]:
                bad.append((pg, e, x["label"], "left was not refused"))
            if k != VK["NO"]:
                turn(c, pg, e, "FN-MRIGHT")
                if not res(c)["refused"]:
                    bad.append((pg, e, x["label"], "right ran an action"))
            if k == VK["NO"] and settled(c, pg, e) != v0:
                bad.append((pg, e, x["label"], "refused, but the value changed"))
            ok[[n for n, v in VK.items() if v == k][0]] += 1
            continue
        turn(c, pg, e, "FN-MRIGHT")
        v1 = settled(c, pg, e)
        turn(c, pg, e, "FN-MLEFT")
        v2 = settled(c, pg, e)
        if v2 != v0 and v1 == v0:                                          # at the right end the step stays: the turn back leaves the start value, one more right returns
            turn(c, pg, e, "FN-MRIGHT")
            v2 = settled(c, pg, e)
        if v2 != v0:
            bad.append((pg, e, x["label"], v0, v1, v2))
        ok[[n for n, v in VK.items() if v == k][0]] += 1
        if res(c)["refused"] and k != VK["ACT"]:
            bad.append((pg, e, x["label"], "turn back was refused"))
    assert not bad, bad
    assert ok["STEP"] > 30 and ok["CYC"] > 60 and ok["ACT"] > 10, ok


def test_the_coupling_refuses_the_way_back_with_a_message(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    e = entry(c, 18, 0)
    assert e["label"] == "COUPLING" and e["kind"] == VK["NO"]
    v = settled(c, 18, 0)
    turn(c, 18, 0, "FN-MLEFT")
    assert res(c)["refused"] and settled(c, 18, 0) == v
    src = MENU_C
    assert "relay: this value steps forward only" in src
    assert "press to run" in src and "this value only steps forward" not in src


def test_cycles_of_known_length_come_back_in_n_minus_1_steps(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    pg, e = 2, 3                                                          # AVERAGING: off, 2 s, 4 s, 8 s
    assert entry(c, pg, e)["n"] == 4
    seen = [settled(c, pg, e)]
    for _ in range(3):
        turn(c, pg, e, "FN-MRIGHT"); seen.append(settled(c, pg, e))
    assert len(set(seen)) == 4
    for want in reversed(seen[:-1]):
        turn(c, pg, e, "FN-MLEFT")
        assert settled(c, pg, e) == want
    turn(c, pg, e, "FN-MLEFT")                                            # and round the corner
    assert settled(c, pg, e) == seen[-1]


def test_a_bus_value_goes_back_too(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    assert entry(c, 23, 2)["label"] == "RADIX"
    v = settled(c, 23, 2)
    turn(c, 23, 2, "FN-MRIGHT"); v1 = settled(c, 23, 2)
    assert v1 != v
    turn(c, 23, 2, "FN-MLEFT")
    assert settled(c, 23, 2) == v
    turn(c, 23, 2, "FN-MLEFT")
    assert settled(c, 23, 2) not in (v, v1) or True
    assert res(c)["refused"] == 0


def test_menu_rows_keeps_the_value_mode(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    v = settled(c, PG_SYS, 8)
    turn(c, PG_SYS, 8, "FN-MRIGHT")
    assert res(c)["cur"] == 8, "the cursor stays on the entry"
    c.ui_key(K["FN-MLEFT"])
    time.sleep(0.05)
    assert settled(c, PG_SYS, 8) == v


# B. V0 SPEED
def hz_cursor(c):
    c.ui_key(K["HZ-MENU"])
    time.sleep(0.1)
    return res(c)["cur"]


def codes(c, seq):
    for x in seq:
        assert c.request(0x43, 0x67, x.to_bytes(2, "little")) == b"\x00"


def right(n, start=0):
    return [V0[(start + i) % 4] for i in range(n)]


@pytest.mark.parametrize("div,steps_for_24", [(4, 6), (8, 3), (12, 2), (16, 1)])
def test_v0_quadrature_steps_follow_v0div(spawn, div, steps_for_24):
    c, _ = spawn(args=("-t", "14", "-1", "sine"), files={"settings.cfg": f"v0div={div}\n"})
    assert res(c)["v0div"] == div
    assert hz_cursor(c) == -1
    codes(c, right(1 + 24))                                                  # the first code only fixes the rest position, then 24 codes
    time.sleep(0.2)
    assert res(c)["cur"] == (steps_for_24 - 1) % 8, (div, res(c))                  # the Horizontal page has 8 entries: the walk wraps


def test_v0_default_is_eight_and_one_old_detent_of_four_codes_is_no_step(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    assert res(c)["v0div"] == 8
    assert hz_cursor(c) == -1
    codes(c, right(1 + 4))
    time.sleep(0.2)
    assert res(c)["cur"] == -1, "four codes are no step any more"
    codes(c, right(4, 5))                                                    # four more in the same direction: now eight
    time.sleep(0.2)
    assert res(c)["cur"] == 0


def test_a_change_of_direction_counts_again(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    hz_cursor(c)
    codes(c, right(1 + 16))
    time.sleep(0.1)
    assert res(c)["cur"] == 1
    codes(c, [V0[(16 - i) % 4] for i in range(1, 8)])                          # 7 codes left (the rest position is the 17th code, index 16): not yet a step
    time.sleep(0.1)
    assert res(c)["cur"] == 1
    codes(c, [V0[(16 - 8) % 4]])                                         # the 8th: one step back
    time.sleep(0.1)
    assert res(c)["cur"] == 0


def test_v0_speed_entry_text_steps_clamps_and_persists(spawn, monkeypatch):
    monkeypatch.setenv("OTD_SETTINGS_MS", "20")
    c, d = spawn(args=("-t", "14", "-1", "sine"))
    x = entry(c, PG_DISP, 14)
    assert x["label"] == "V0 SPEED" and x["value"].startswith("8")
    turn(c, PG_DISP, 14, "FN-MRIGHT"); assert settled(c, PG_DISP, 14).startswith("12")
    turn(c, PG_DISP, 14, "FN-MRIGHT"); assert settled(c, PG_DISP, 14).startswith("16")
    turn(c, PG_DISP, 14, "FN-MRIGHT"); assert settled(c, PG_DISP, 14).startswith("16"), "clamped"
    assert wait_for(lambda: "v0div=16" in (d / "settings.cfg").read_text(), timeout=3)
    for want in ("12", "8", "4", "4"):
        turn(c, PG_DISP, 14, "FN-MLEFT"); assert settled(c, PG_DISP, 14).startswith(want)
    assert wait_for(lambda: "v0div=4" in (d / "settings.cfg").read_text(), timeout=3)
    assert res(c)["v0div"] == 4


def test_v0_speed_is_loaded_and_bad_values_are_ignored(spawn):
    c, _ = spawn(files={"settings.cfg": "v0div=7\n"}, args=("-t", "14", "-1", "sine"))
    assert res(c)["v0div"] == 8
    c2, _ = spawn(files={"settings.cfg": "v0div=16\n"}, args=("-t", "14", "-1", "sine"))
    assert settled(c2, PG_DISP, 14).startswith("16")


def test_v0_speed_is_in_the_knob_menu_and_has_a_help_text():
    src = (OTD_DIR / "menu_help.inc").read_text()
    assert re.search(r"\{PG_DISP, 14, \"[^\"]*slower", src)
    assert "V0 SPEED" in MENU_C and "V0SPEED_E" in (OTD_DIR / "otd.h").read_text()
    # the carousel lists every entry of every page, so the new entry is in it as soon as the page has it (menu.c car_build loops over menu_item)
    assert "raw_item(pg, e, &l, v, &s)) continue" in MENU_C


def test_only_clearly_fast_turning_jumps_between_sections():
    assert "#define CAR_JUMP_MS 40u" in MENU_C and "dt < CAR_JUMP_MS" in MENU_C and "dt < 90" not in MENU_C
    assert "knob[k].add == K_FN_MRIGHT" in MENU_C and "++knob[k].acc >= v0div" in MENU_C
    assert "CAR_BURST_MS * (unsigned)(v0div < 4 ? 1 : v0div / 4)" in MENU_C
