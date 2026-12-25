"""Menu and card fixes: help buffer of the Suggested cards (run under AddressSanitizer), menu columns inside the
picture, envelope bound to its item, pin star, F0 pointer, and the page limit."""
import os
import re
import struct
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest

from hantek import KEY_INDEX as K
from test_otd_host import ASSETS, OTD_DIR, Client, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_keys2 import press  # noqa: F401
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)
from test_otd_guidance import guide, on  # noqa: F401

SRC = Path(OTD_DIR)
PG_ACQ, PG_SYS, PG_BUS = 2, 4, 23


def src(name):
    return (SRC / name).read_text()


def pack_name(name):
    b = name.encode().ljust(20, b"\0")
    return [struct.unpack("<I", b[i:i + 4])[0] for i in range(0, 20, 4)]


def snap_cfg(slot, tb, name, level=0, pulse=1000, junk=b""):
    """settings.cfg lines of one setup slot (snaa / snab); junk = bytes behind the NUL of the name"""
    k = "snab" if slot else "snaa"
    b = name.encode() + b"\0" + junk
    b = b.ljust(20, b"\0")[:20]
    words = [struct.unpack("<I", b[i:i + 4])[0] for i in range(0, 20, 4)]
    t = f"{k}0={1 | tb << 1}\n{k}1={level + 32768}\n{k}2=0\n"
    if pulse is not None:
        t += f"{k}3={pulse}\n"
    for i, w in enumerate(words):
        t += f"{k}{4 + i}={w}\n"
    return t


def snap_raw(c):
    r = c.request(0x43, 0x6e, bytes([13, 3, 0]))
    return dict(res=r[1], cur=r[2], used=[r[3], r[24]], raw=[bytes(r[4:24]), bytes(r[25:45])])


def snap_cmd(c, cmd, slot=0):
    r = c.request(0x43, 0x6e, bytes([13, cmd, slot]))
    assert r[0] == 0
    return r[1]


def fmenu(c):
    """the F menu tail of the guide dump (R5): cursor, columns, per, rows used, columns that fit, (entries, capacity) of every page"""
    r = c.request(0x43, 0x6e, b"\x07")
    o = 23 + 60 * r[2] + 4
    mc = struct.unpack("<h", r[o:o + 2])[0]
    ncols, per, rows, maxc, npg = r[o + 2], r[o + 3], r[o + 4], r[o + 5], r[o + 6]
    pages = [(r[o + 7 + 2 * i], r[o + 8 + 2 * i]) for i in range(npg)]
    return dict(cur=mc, ncols=ncols, per=per, rows=rows, maxc=maxc, pages=pages)


# F-H1
@pytest.fixture
def asan():
    r = subprocess.run(["make", "-C", str(OTD_DIR), "otd_host_asan"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    procs = []

    def _spawn(d, files, args=("-t", "14", "-1", "sine"), exe="otd_host_asan"):
        d.mkdir(exist_ok=True)
        for n, t in files.items():
            (d / n).write_text(t)
        env = dict(os.environ, OTD_INSIGHT="1", OTD_HINT_MS="250", ASAN_OPTIONS="detect_leaks=0:abort_on_error=0")
        p = subprocess.Popen([str(OTD_DIR / exe), "-a", str(ASSETS), "-l", "otd.sock", *args], cwd=d, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        c = Client(d / "otd.sock")
        procs.append((p, c))
        return c, p
    yield _spawn
    for p, c in procs:
        try:
            c.request(0x43, 0x7e)
        except Exception:
            pass
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        c.close()


def test_long_setup_names_do_not_overflow_the_help_buffer_of_the_knob_menu(asan, tmp_path):
    name = "123.456 MHz SQUARE"                                       # 18 characters: the longest name make_name can build
    files = {"settings.cfg": snap_cfg(0, 20, name) + snap_cfg(1, 22, name)}
    c, p = asan(tmp_path / "a", files)
    g = wait_for(lambda: (gg := guide(c)) and sum(1 for s in gg["sug"] if s["rule"] == 6) == 2 and gg, timeout=25)
    assert g, "both saved setups differ from the present one: both are suggested"
    assert all(len(s["why"]) <= 33 for s in g["sug"])
    press(c, "FN-MZERO")                                              # the knob menu: the signature loop reads car_info of 11 cards at once
    time.sleep(1.0)
    for _ in range(6):
        c.ui_key(K["FN-MRIGHT"])
        time.sleep(0.2)
    assert p.poll() is None, "AddressSanitizer ended the process: " + (p.stdout.read().decode(errors="replace")[-1500:] if p.poll() is not None else "")
    assert c.status()["menu_page"] == 22


def test_help_buffer_is_256_and_copied_with_a_limit():
    s = src("menu.c")
    assert "static char hb[256];" in s and "hb[160]" not in s
    m = re.search(r"static char hb\[256\];.*?\*help = hb;", s, re.S)
    assert m and "q < end" in m.group(0) and "put_str" not in m.group(0), "bounded copy, no put_str"
    # the longest text that can arrive: the longest help text + the longest reason (guide.c) fits the buffer
    helps = re.findall(r'"((?:[^"\\]|\\.)*)"', src("menu_help.inc"))
    assert max(len(h) for h in helps) + 1 + 34 < 256


# F-M1
@pytest.mark.parametrize("rows,zoom", [(3, 150), (3, 100), (4, 125), (4, 150), (5, 150)])
def test_menu_columns_stay_inside_the_picture(spawn, rows, zoom):
    c, _ = spawn(files={"settings.cfg": f"menurows={rows}\nuizoom={zoom}\n"}, args=("-t", "14", "-1", "sine"))
    c.ui_key(K["MENU-UTILITY"])
    time.sleep(0.5)
    f = fmenu(c)
    n = f["pages"][PG_SYS][0]
    tw = (130 * zoom // 100) & ~1
    assert f["ncols"] <= f["maxc"], f
    assert 798 - tw - (f["ncols"] - 1) * (tw + 4) >= 0, "the last column starts inside the picture"
    assert f["ncols"] * f["per"] >= n and f["rows"] >= rows
    seen = set()
    for _ in range(n + 4):                                            # the cursor walks over all entries and never into a column that is not drawn
        c.ui_key(K["FN-MRIGHT"])
        f = fmenu(c)
        assert 0 <= f["cur"] < n and f["cur"] // f["per"] < f["ncols"], f
        seen.add(f["cur"])
    assert seen == set(range(n))


def test_menu_columns_unchanged_when_they_fit(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    c.ui_key(K["MENU-UTILITY"])
    f = fmenu(c)
    assert (f["ncols"], f["per"], f["rows"]) == (4, 5, 5)             # the System page has 18 entries since the pairing entries 16 and 17: 5 + 5 + 5 + 3


# F-M2, F-M3, F-L1, F-L6
def test_envelope_is_bound_to_the_serial_of_its_item_in_the_source():
    s = src("busview.c")
    m = re.search(r"const struct bv_env \*busview_env_get\(void\).*?\n}\n", s, re.S)
    assert m and "e->serial == bst.it[bvu.scur].rec" in m.group(0)
    assert "busview_env_get() ? \"item of an earlier record: only" in src("busview_ui.inc"), "the text follows the validated envelope"


def test_pin_star_uses_car_is_pinned_not_a_scan_from_index_0():
    s = src("ui.c")
    assert "int pinned = car_is_pinned(pg, e);" in s
    assert not re.search(r"for \(int i = 0; i < 16 && !pinned;", s)


def test_menu_rows_value_text_and_swap_error_code_in_the_source():
    s = src("menu.c")
    assert 'put_str(p, " = F1.."); p[6] = 0' not in s and 'put_str(p, " = F1.."); *state = 0;' in s
    assert "r = snap_swap() ? 2 : 0;" in src("snap.c")


# F-M4
def test_f0_with_the_key_row_layout_opens_the_page_of_a_pointer_from_another_page(spawn, on):
    c, _ = spawn(files={"settings.cfg": "fkeys=0\n"}, args=("-t", "14", "-1", "sine"))
    c.request(0x43, 0x6e, bytes([2]))
    c.request(0x43, 0x6e, bytes([9, 13]))                              # the tip "scheme": pointer to UTILITY entry 12
    g = wait_for(lambda: (gg := guide(c)) and gg["target_live"] and gg, timeout=30)
    assert g and (g["tpg"], g["te"]) == (PG_SYS, 12), g
    c.ui_key(K["MENU-ACQUIRE"])
    assert c.status()["menu_page"] == PG_ACQ
    assert guide(c)["target_live"]
    press(c, "FN-0")                                                   # fkeys=0: F0 is row 0 of the open page, but the text says "F0 ->": it goes to the target
    assert c.status()["menu_page"] == PG_SYS


# F-L2, L3, L4, L5
def test_swap_with_an_unknown_current_setup_overwrites_nothing(spawn):
    files = {"settings.cfg": snap_cfg(0, 20, "AAA SETUP") + snap_cfg(1, 22, "BBB SETUP")}      # no snapcur
    c, _ = spawn(files=files, args=("-t", "14", "-1", "sine"))
    time.sleep(0.5)
    s = snap_raw(c)
    assert s["cur"] == 255 and s["used"] == [1, 1]
    assert snap_cmd(c, 2) == 0
    assert wait_for(lambda: c.status()["tb"] == 22, timeout=3), "B was loaded"
    s = snap_raw(c)
    assert s["raw"][0].split(b"\0")[0] == b"AAA SETUP", "A was not overwritten by the present setup"
    assert s["raw"][1].split(b"\0")[0] == b"BBB SETUP" and s["cur"] == 1


def test_value_mode_saves_only_with_a_click(spawn, on):
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    tb0 = c.status()["tb"]
    c.ui_key(K["MENU-ACQUIRE"])
    for _ in range(7):                                                 # entry 6 = SETUP A
        c.ui_key(K["FN-MRIGHT"])
    press(c, "FN-MZERO")                                               # empty: the click saves and starts the value mode of the entry
    assert wait_for(lambda: snap_raw(c)["used"][0], timeout=3)
    c.config(tb=tb0 + 2)
    assert wait_for(lambda: (gg := guide(c)) and any(s["rule"] == 6 for s in gg["sug"]), timeout=25), "A differs from the present setup"
    for _ in range(4):                                                 # turning right must not save A again at every detent
        c.ui_key(K["FN-MRIGHT"])
        time.sleep(0.3)
    assert c.status()["tb"] == tb0 + 2
    time.sleep(1.0)
    assert any(s["rule"] == 6 for s in guide(c)["sug"]), "A still holds the old setup: turning did not save"
    press(c, "FN-MZERO")                                               # the click that ends the value mode: the overwrite armed by the turn is done now
    assert wait_for(lambda: not any(s["rule"] == 6 for s in guide(c)["sug"]), timeout=5), "the click saved the present setup into A"
    assert snap_raw(c)["cur"] == 0


def test_damaged_setup_lines_are_dropped_when_read(spawn):
    bad = snap_cfg(0, 20, "BAD LEVEL", level=5000)                    # a level the load path refuses
    ok = snap_cfg(1, 22, "NO PULSE TIME", pulse=None)                 # snab3 missing: the pulse time must not be 0
    c, _ = spawn(files={"settings.cfg": bad + ok}, args=("-t", "14", "-1", "sine"))
    time.sleep(0.5)
    s = snap_raw(c)
    assert s["used"] == [0, 1], "the slot with the impossible level is empty"
    assert snap_cmd(c, 1, 1) == 0, "the slot without a pulse time loads (shortest pulse time)"
    assert wait_for(lambda: c.status()["tb"] == 22, timeout=3)
    assert snap_cmd(c, 1, 0) == 2, "an empty slot cannot be loaded"


def test_name_has_no_rest_of_a_longer_earlier_name(spawn):
    files = {"settings.cfg": snap_cfg(0, 20, "123.456 MHz SQUARE", junk=b"")}
    c, d = spawn(files=files, args=("-t", "14", "-1", "sine"))
    assert snap_cmd(c, 0, 0) == 0                                      # saved over it: a shorter name
    raw = snap_raw(c)["raw"][0]
    name = raw.split(b"\0")[0]
    assert 0 < len(name) < 18, name
    assert raw[len(name):] == b"\0" * (20 - len(name)), "nothing of the old name behind the NUL"
    assert "out[i] = 0" in src("snap.c")


# F-L7
def test_a_lasting_bus_error_ticks_at_most_once_a_second_after_five(spawn, monkeypatch):
    import analysis_synth as syn
    from test_otd_busview import sim
    from test_otd_sound import log
    data = list(b"ABCDEFGHIJKLMN")
    bits = syn.uart_bits(data, 8, "E", 1, 20, 40)
    bits[20 + 11 * 2 + 9] ^= 1
    tg, _ = syn.nrz_toggles(bits, 1e9 / 115200, 0.0, 1)
    v = syn.toggles_render(True, tg, -45, 45, 2000, 0.0)
    rec = syn.to_adc(v, syn.rng(), 0.8)
    c, d = sim(spawn, monkeypatch, "uart", 16, rec, None, 2000, extra=())
    assert wait_for(lambda: len(log(d, "tick2", "ok")) >= 6, 40), "the first five and one more"
    n0 = len(log(d, "tick2", "ok"))
    time.sleep(6.0)
    n1 = len(log(d, "tick2", "ok"))
    assert 4 <= n1 - n0 <= 8, f"{n1 - n0} double ticks in 6 s (every record has the error: about one per second)"
    assert len(log(d, "tick2", "drop")) > 5, "the others were dropped"


def test_the_limiter_is_in_the_source():
    s = src("sound.c")
    assert "s->run > 5" in s and "1000u" in s and "snd_glitch" in src("insight.c")


# page limit
def test_pages_have_room_the_two_full_pages_are_known(spawn):
    """a page with as many entries as its capacity drops a further entry silently (menu_item, MAXENT): a new entry on a full page must raise the limit
    first. Known full pages: System (18 of 18: 16 plus PAIRED CLIENTS and REVOKE ALL, entries 16 and 17 like the Display page), Display (18 of 18), Bus (32 of 32)."""
    c, _ = spawn(args=("-t", "14", "-1", "sine"))
    f = fmenu(c)
    full = {pg for pg, (n, cap) in enumerate(f["pages"]) if cap and n >= cap}
    assert all(n <= cap for n, cap in f["pages"] if cap)
    assert full == {PG_SYS, 3, 23}, f"pages at their limit: {sorted(full)}; another page is full now: raise its limit (menu.c menu_item / MAXENT) before adding entries"   # System 18 of 18, Display 18 of 18, Bus 32 of 32 (GRID, GRID OPT)
