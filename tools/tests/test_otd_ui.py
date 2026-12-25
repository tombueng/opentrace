"""otd UI on the PC: stable measurements (cards with plus-minus), histogram / spectrum popups, soft-key menu and
key handling through UI_KEY (0x72) and the simulated key register, settings, autoset, remote overlay. The screenshots
go to docs/img/otd_ui_*.png. Same host build as test_otd_host.py."""
import subprocess
import struct
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from hantek import KEY_INDEX as K
from test_otd_host import ASSETS, OTD_DIR, ROOT, Client, binary, pytestmark, start  # noqa: F401  (fixtures)

IMG = ROOT / "docs" / "img"
AMBER = (0xF5 >> 3) << 11 | (0x9E >> 2) << 5 | (0x0B >> 3)      # COL_WAIT: the colour of a plus-minus line
ORANGE = (0xFF >> 3) << 11 | (0x8A >> 2) << 5 | (0x3D >> 3)     # COL_TRIG: the REMOTE badge
CARD_X = (668, 800)


def card_rows(k):
    return slice(34 + k * 74, 34 + k * 74 + 71)


def count(fb, color, rows, cols):
    """pixels near an RGB565 colour (text is anti-aliased: exact matches are rare)"""
    reg = fb[rows, cols[0]:cols[1]].astype(int)
    d = ((((reg >> 11) & 31) - (color >> 11)) ** 2 * 64 + (((reg >> 5) & 63) - ((color >> 5) & 63)) ** 2 * 16
         + ((reg & 31) - (color & 31)) ** 2 * 64)
    return int((d < 900).sum())


def save_png(fb, name):
    IMG.mkdir(parents=True, exist_ok=True)
    r, g, b = ((fb >> 11) & 31) << 3, ((fb >> 5) & 63) << 2, (fb & 31) << 3
    Image.fromarray(np.stack([r, g, b], -1).astype(np.uint8)).save(IMG / f"otd_ui_{name}.png")


def wait_for(cond, timeout=8.0, step=0.1):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = cond()
        if v:
            return v
        time.sleep(step)
    return None


@pytest.fixture
def spawn(binary, tmp_path):
    """spawn(files={name: text}, args=()) -> (Client, dir): a fresh otd_host in a directory prepared with files."""
    procs = []

    def _spawn(files=None, args=("-t", "14"), d=None):
        d = d or tmp_path / f"u{len(procs)}"
        d.mkdir(exist_ok=True)
        for n, t in (files or {}).items():
            (d / n).write_bytes(t) if isinstance(t, bytes) else (d / n).write_text(t)
        p = subprocess.Popen([str(binary), "-a", str(ASSETS), "-l", "otd.sock", *args], cwd=d,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        c = Client(d / "otd.sock")
        procs.append((p, c))
        return c, d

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
        c.close()


# stable measurements

def test_clean_sine_is_stable_without_plus_minus(spawn):
    c, _ = spawn()
    st = wait_for(lambda: (s := c.status())["stat"][0]["n"] >= 30 and s)
    assert st, "window did not fill"
    s0 = st["stat"][0]
    assert s0["f_ok"] and not s0["f_unst"] and not s0["pp_unst"], s0
    assert st["meas"][0]["f_mhz"] == pytest.approx(10_000_000, rel=0.001)    # the median, not a single flickering measurement
    assert st["meas"][0]["pp"] in range(148, 153) and st["meas"][0]["shape"] == 1
    assert st["meas"][1]["shape"] == 2                                       # majority vote: square
    fb = c.screenshot()
    assert count(fb, AMBER, card_rows(0), CARD_X) == 0 and count(fb, AMBER, card_rows(1), CARD_X) == 0   # no plus-minus
    save_png(fb, "main")


def test_noisy_signal_shows_plus_minus(spawn):
    # gauss: stationary noise. The "flicker" source lets the noise breathe by +-60 % every 2.7 s: its pk-pk never stands still, so the calm display
    # (docs/ui/stable_display.md) keeps that card on the placeholder; the plus-minus of steady noise is what this test is about
    c, _ = spawn(args=("-t", "15", "-2", "gauss:24:0"))                       # sigma 24 counts: the spread of the pk-pk values is then 3 .. 8 counts, never 0
    st = wait_for(lambda: (s := c.status())["stat"][1]["n"] >= 30 and s)
    assert st
    s1 = st["stat"][1]
    # the spread of the pk-pk values of this noise is only 1 .. 4 counts (one count = 15.6 mV at the range of the test: values 15, 31, 47, 62 mV):
    # more than 20 mV failed in about one run in ten when the 30 records happened to spread by a single count. One count is the plus-minus.
    assert s1["pp_unst"] and s1["pp_sd_mv"] >= 10, s1
    assert s1["f_unst"] or not s1["f_ok"]                                    # random crossings: plus-minus or "unsteady"
    assert not st["stat"][0]["pp_unst"]                                      # the clean sine on CH1 stays stable
    assert wait_for(lambda: count(c.screenshot(), AMBER, card_rows(4), CARD_X) > 12, timeout=10)    # "+-0.9 V" under the CH2 PK-PK value (shown after the calm phase of 3 s)
    fb = c.screenshot()
    assert count(fb, AMBER, card_rows(1), CARD_X) == 0
    save_png(fb, "noisy")


def test_jump_empties_the_window_and_follows_fast(spawn):
    c, _ = spawn()
    st = wait_for(lambda: (s := c.status())["stat"][0]["n"] >= 30 and s)
    assert st and st["stat"][0]["n"] >= 30
    j0 = st["stat"][0]["jumps"]
    assert c.set_src(0, "sine:4000:75") == 0                                 # new signal
    t0 = time.time()
    st = wait_for(lambda: (s := c.status())["meas"][0]["f_mhz"] == pytest.approx(4_000_000, rel=0.02) and s, timeout=4)
    assert st, "did not follow the new frequency"
    assert time.time() - t0 < 1.5                                            # about three updates, not half a window
    assert st["stat"][0]["jumps"] == j0 + 1
    assert st["stat"][0]["n"] < 20                                           # the old values are gone
    assert c.set_src(0, "sine:4000:75:0") == 0 and c.set_src(0, "bogus") == 1


def test_window_setting_changes_with_menu(spawn):
    c, _ = spawn()
    assert c.ui_key(K["MENU-ACQUIRE"]) == 0 and c.status()["menu_page"] == 2
    assert c.ui_key(K["FN-3"]) == 0                                          # averaging: 4 s -> 8 s
    assert c.status()["avg"] == 80
    st = wait_for(lambda: (s := c.status())["stat"][0]["n"] > 45 and s, timeout=8)
    assert st, "window did not grow to 8 s"
    for _ in range(2):
        c.ui_key(K["FN-3"])                                                  # 8 s -> off -> 2 s
    assert c.status()["avg"] == 20


# popups

def test_histogram_and_spectrum_popups(spawn):
    c, _ = spawn()
    time.sleep(0.6)
    before = c.screenshot()
    assert c.status()["hist_kind"] == 255                                    # popup closed: not computed
    assert c.ui_key(K["MENU-DISPLAY"]) == 0 and c.ui_key(K["FN-1"]) == 0 and c.ui_key(K["FN-2"]) == 0    # Display page: HISTOGRAM and SPECTRUM on
    st = wait_for(lambda: (s := c.status())["hist_kind"] != 255 and s["peak_hz"][0] and s)
    assert st and st["popups"] == 3
    assert (st["hist_kind"], st["hist_kind2"]) == (0, 1)                     # sine: analog, square: digital (two peaks)
    assert st["peak_hz"][0] == pytest.approx(10_000, rel=0.03)               # spectrum peak of the 10 kHz sine
    c.ui_key(K["MENU-DISPLAY"])                                              # close the menu (the key again): its second and third column cover the popups
    time.sleep(0.4)
    after = c.screenshot()
    for x0 in (446, 238):                                                    # histogram at the right, spectrum next to it
        reg = (slice(44, 164), slice(x0, x0 + 200))
        assert (before[reg] != after[reg]).mean() > 0.5
    assert (before[300:420, 20:230] == after[300:420, 20:230]).mean() > 0.9  # the rest of the grid is the same picture
    save_png(after, "popups")
    c.ui_key(K["MENU-DISPLAY"])
    c.ui_key(K["FN-1"])
    c.ui_key(K["FN-2"])
    c.ui_key(K["MENU-DISPLAY"])
    st = wait_for(lambda: (s := c.status())["popups"] == 0 and s["hist_kind"] == 255 and s)
    assert st
    time.sleep(0.3)
    gone = c.screenshot()
    assert (gone[44:164, 238:646] != after[44:164, 238:646]).mean() > 0.2    # popups gone, traces back


def test_histogram_dc_and_digital(spawn):
    c, _ = spawn(args=("-t", "14", "-1", "dc:30", "-2", "square:1000:60"))
    c.ui_key(K["MENU-DISPLAY"]); c.ui_key(K["FN-1"])
    st = wait_for(lambda: (s := c.status())["hist_kind"] != 255 and s)
    assert st and (st["hist_kind"], st["hist_kind2"]) == (2, 1)


# menu and keys

def test_menu_navigation_through_ui_key(spawn):
    c, _ = spawn()
    st = c.status()
    assert st["menu_page"] == -1 and st["tb"] == 14
    assert c.ui_key(K["HZ-TBADD"]) == 0 and c.status()["tb"] == 15           # direct keys work without a menu
    assert c.ui_key(K["HZ-TBSUB"]) == 0 and c.ui_key(K["HZ-TBSUB"]) == 0 and c.status()["tb"] == 13
    assert c.ui_key(K["HZ-MENU"]) == 0 and c.status()["menu_page"] == 0
    c.ui_key(K["FN-1"])                                                      # time/div +
    assert c.status()["tb"] == 14
    c.ui_key(K["FN-0"])                                                      # time/div -
    assert c.status()["tb"] == 13
    assert c.ui_key(K["TG-MENU"]) == 0 and c.status()["menu_page"] == 1
    c.ui_key(K["FN-0"])                                                      # edge
    st = c.status()
    assert st["slope"] == 1
    c.ui_key(K["FN-1"]); c.ui_key(K["FN-1"])                                 # level -2 counts each
    assert c.status()["level"] == -4
    c.ui_key(K["TG-PADD"])
    assert c.status()["level"] == -2
    c.ui_key(K["TG-PZERO"])
    assert c.status()["level"] == 0 and c.status()["dac"] == 18997
    c.ui_key(K["FN-3"])                                                      # auto / normal
    assert c.status()["auto"] == 0
    c.ui_key(K["FN-4"])                                                      # sensitivity High -> Mid
    assert c.status()["sens"] == 0x4000
    c.ui_key(K["FN-0"])
    assert c.status()["slope"] == 0
    shadow = c.shadow()
    assert shadow[0x2e] == 0 and shadow[0x22] == 0x4000                      # the menu wrote the registers through CONFIG
    c.ui_key(K["TG-MENU"])                                                   # second press: page "Trigger type"
    assert c.status()["menu_page"] == 5
    c.ui_key(K["TG-MENU"])                                                   # third press closes the menu
    assert c.status()["menu_page"] == -1
    assert c.ui_key(99) == 1 and c.ui_key(49) == 1             # unknown key index


def test_run_stop_single_by_keys(spawn):
    c, _ = spawn()
    assert c.ui_key(K["CT-RS"]) == 0
    st = c.status()
    assert st["mode"] == 1 and st["state"] == 1
    time.sleep(0.2)
    n = c.status()["frames"]
    time.sleep(0.3)
    assert c.status()["frames"] == n                                         # stopped: no records
    c.ui_key(K["CT-SINGLESEQ"])
    st = wait_for(lambda: (s := c.status())["state"] == 3 and s)
    assert st and st["mode"] == 2                                            # single: done
    c.ui_key(K["CT-RS"])                                                     # RUN/STOP after a single: back to run
    assert wait_for(lambda: c.status()["state"] == 0), "run again"
    assert wait_for(lambda: c.status()["frames"] > n + 5)
    c.ui_key(K["CT-RS"])
    assert c.status()["state"] == 1


def test_physical_keys_register_map_and_unknown_log(spawn):
    keys = "# learned on the device\n0x30 CT-RS\n31=HZ-TBADD\n32 17\n"
    c, d = spawn(files={"keys.cfg": keys})
    assert c.request(0x43, 0x67, (0x30).to_bytes(2, "little")) == b"\x00"    # simulated key register 0x0e
    assert wait_for(lambda: c.status()["mode"] == 1), "RS from keys.cfg"
    assert c.request(0x43, 0x67, (0x30).to_bytes(2, "little")) == b"\x00"    # while stopped the register is still polled
    assert wait_for(lambda: c.status()["mode"] == 0)
    c.request(0x43, 0x67, (31).to_bytes(2, "little"))
    assert wait_for(lambda: c.status()["tb"] == 15)
    c.request(0x43, 0x67, (0x7f).to_bytes(2, "little"))                      # not mapped: logged, no action
    assert wait_for(lambda: (d / "otd.keys").exists())
    assert "code=0x7f (127)" in (d / "otd.keys").read_text()
    assert c.status()["tb"] == 15 and c.status()["mode"] == 0
    # built-in map: RUN/STOP = 48, the release code 49 does nothing and is not logged
    c2, d2 = spawn()
    c2.request(0x43, 0x67, (48).to_bytes(2, "little"))
    assert wait_for(lambda: c2.status()["mode"] == 1)
    c2.request(0x43, 0x67, (49).to_bytes(2, "little"))
    time.sleep(0.3)
    assert c2.status()["mode"] == 1 and not (d2 / "otd.keys").exists()
    # the register read through the link never consumes key codes
    c2.request(0x43, 0x67, (48).to_bytes(2, "little"))
    c2.read_regs(0x0e, 1)
    assert wait_for(lambda: c2.status()["mode"] == 0)


def test_keys_do_not_touch_the_fifo_data(spawn):
    c, _ = spawn()
    for _ in range(10):
        c.ui_key(K["MENU-DISPLAY"]); c.ui_key(K["FN-0"])
        info, c1, _ = c.acquire()
        assert info["ok"] and info["count"] == 1016 and int(c1.max()) - int(c1.min()) >= 120


def test_display_page_cards_and_persistence(spawn):
    c, d = spawn()
    time.sleep(0.5)
    with_cards = c.screenshot()
    c.ui_key(K["MENU-DISPLAY"])
    c.ui_key(K["FN-0"])                                                      # cards off
    st = c.status()
    assert st["cards"] == 0
    time.sleep(0.4)
    menu = c.screenshot()
    save_png(menu, "menu")
    assert (menu[34:478, 668:800] != with_cards[34:478, 668:800]).mean() > 0.2          # (DETECT and AUTO HINT fill two more slots)
    c.ui_key(K["MENU-DISPLAY"])                                              # close the menu: dark column, no cards
    time.sleep(0.4)
    off = c.screenshot()
    assert count(off, AMBER, slice(34, 478), CARD_X) == 0
    assert (off[100:300, 700:790] == off[100, 700]).mean() > 0.95            # plain dark column
    c.ui_key(K["MENU-ACQUIRE"])
    c.ui_key(K["FN-2"])                                                      # persistence 1 -> 2
    assert c.status()["persist"] == 2
    # settings.cfg is rate limited (5 s): the second change is written with the next write, not at once
    assert wait_for(lambda: (d / "settings.cfg").exists() and "persist=2" in (d / "settings.cfg").read_text(), timeout=9)
    assert "cards=0" in (d / "settings.cfg").read_text()


def test_settings_file_roundtrip(spawn, tmp_path):
    c, d = spawn()
    c.ui_key(K["MENU-UTILITY"])
    assert c.status()["menu_page"] == 4
    c.ui_key(K["FN-0"])                                                      # sleep 60 min -> never
    assert c.status()["sleep_after_s"] == 0
    c.ui_key(K["FN-0"])                                                      # -> 1 min
    assert c.status()["sleep_after_s"] == 60
    c.ui_key(K["MENU-DISPLAY"])
    c.ui_key(K["FN-4"]); c.ui_key(K["FN-4"])                                 # brightness +
    assert c.status()["backlight"] == 76
    assert wait_for(lambda: (d / "settings.cfg").exists() and "brightness=76" in (d / "settings.cfg").read_text().split(), timeout=9)     # rate limited: the last change follows within 5 s
    txt = (d / "settings.cfg").read_text().split()
    assert "sleep=60" in txt and "brightness=76" in txt
    c.request(0x43, 0x7e)
    time.sleep(0.5)
    c2, _ = spawn(d=d)                                                       # restart in the same directory: settings are back
    st = c2.status()
    assert st["sleep_after_s"] == 60 and st["bkl"] == 76 and st["backlight"] == 76
    c2.request(0x43, 0x7e)
    time.sleep(0.5)
    c3, _ = spawn(args=("-t", "14", "-s", "120"), d=d)                       # -s wins over the file
    assert c3.status()["sleep_after_s"] == 120


def test_menu_times_out_and_remote_overlay(spawn):
    c, _ = spawn()
    time.sleep(0.5)
    plain = c.screenshot()
    assert count(plain, ORANGE, slice(7, 25), (594, 656)) == 0               # no REMOTE badge
    c.ui_key(K["TG-MENU"])
    time.sleep(0.4)
    st = c.status()
    assert st["remote"] == 1 and st["menu_page"] == 1
    fb = c.screenshot()
    assert count(fb, ORANGE, slice(7, 25), (594, 656)) > 200                 # badge in the top bar
    assert (fb[44:70, 22:230] != plain[44:70, 22:230]).mean() > 0.2          # command ticker at the top left of the grid
    c.config(tb=14, level=10)                                                # CONFIG appears in the ticker as well
    c.ui_key(K["HZ-TBADD"])
    time.sleep(0.4)
    save_png(c.screenshot(), "remote")
    assert wait_for(lambda: c.status()["menu_page"] == -1, timeout=12), "the menu closes after 10 s without a key"
    assert wait_for(lambda: c.status()["remote"] == 0, timeout=12)
    time.sleep(0.4)
    fb = c.screenshot()
    assert count(fb, ORANGE, slice(7, 25), (594, 656)) == 0
    assert (fb[44:110, 22:230] != plain[44:110, 22:230]).mean() < 0.05       # ticker gone


# autoset

def test_autoset_picks_timebase_and_level(spawn):
    c, _ = spawn(args=("-t", "20", "-1", "sine:10000:60:20"))
    assert c.ui_key(K["CT-AUTOSET"]) == 0                                    # 1st press: AUTO 1 LAYOUT (docs/ui/auto_mode.md), no autoset yet
    assert c.status()["autoset"] == 0
    assert c.ui_key(K["CT-AUTOSET"]) == 0                                    # 2nd press: AUTO 2 SETUP = the classic autoset once
    assert c.status()["autoset"] == 1
    st = wait_for(lambda: (s := c.status())["autoset"] == 0 and s, timeout=15)
    assert st, "autoset did not finish"
    # 10 kHz: 100 us per period; 3..5 periods in 16 divisions means 18.8..31 us per division = index 12 (20 us)
    assert st["tb"] == 12
    assert abs(st["level"] - 20) <= 3                                        # middle of the signal (offset 20 counts)
    assert st["slope"] == 0 and st["auto"] == 1 and st["mode"] == 0
    time.sleep(0.6)
    assert c.status()["meas"][0]["f_mhz"] == pytest.approx(10_000_000, rel=0.01)
    save_png(c.screenshot(), "autoset")


def test_autoset_by_menu_and_searches_timebases(spawn):
    c, _ = spawn(args=("-t", "9", "-1", "sine:1000:60:0", "-2", "dc:0"))     # 1 kHz is invisible at 2 ns/div
    c.ui_key(K["CT-AUTOSET"]); c.ui_key(K["CT-AUTOSET"])                     # the AUTOSET key twice (1 LAYOUT, 2 SETUP = the classic autoset); it has no soft key row any more
    st = wait_for(lambda: (s := c.status())["autoset"] == 0 and s, timeout=20)
    assert st and st["tb"] in (15, 16)                                       # 1 ms period: 3..5 periods -> 200 us (15) or 400 us


def test_autoset_without_signal_changes_nothing_but_the_trigger(spawn):
    c, _ = spawn(args=("-t", "13", "-1", "dc:0", "-2", "dc:0"))
    c.ui_key(K["CT-AUTOSET"]); c.ui_key(K["CT-AUTOSET"])
    st = wait_for(lambda: (s := c.status())["autoset"] == 0 and s, timeout=10)
    assert st and st["tb"] == 13 and st["slope"] == 0 and st["level"] == 0


def test_screenshots_for_the_docs(spawn):
    c, _ = spawn(args=("-t", "15", "-1", "sine:10000:75", "-2", "flicker:10:0"))
    time.sleep(5)
    c.ui_key(K["HZ-MENU"])
    time.sleep(0.4)
    save_png(c.screenshot(), "horizontal")
    c.ui_key(K["TG-MENU"])
    time.sleep(0.4)
    save_png(c.screenshot(), "trigger")
    c.ui_key(K["MENU-UTILITY"])
    c.ui_key(K["FN-1"])
    time.sleep(0.4)
    save_png(c.screenshot(), "system")


# vector splash (-S)

SPLASH_BG = 0x08A3


def logo_pixels(fb):
    return int((fb[40:440, 240:600] != SPLASH_BG).sum())


def ui_up(c):
    return bool((c.screenshot()[:30] != SPLASH_BG).any())


def test_splash_is_time_controlled_and_keeps_the_link_alive(spawn, tmp_path):
    t0 = time.time()
    c, d = spawn(args=("-t", "14", "-S", "-d", "dump.png"))
    assert c.echo(b"splash") == b"splash"
    early = c.screenshot()
    t_early = time.time() - t0
    assert logo_pixels(early) < 4000 and t_early < 1.0
    time.sleep(max(0.0, 1.25 - (time.time() - t0)))
    for _ in range(3):                                   # the link answers all the time during the animation
        assert c.echo(b"x" * 20) == b"x" * 20
    mid = c.screenshot()
    assert 1.0 < time.time() - t0 < 2.4, "mid frame taken at the wrong time"
    assert logo_pixels(mid) > logo_pixels(early) + 5000
    assert (mid[:30] == SPLASH_BG).all()                 # no user interface yet
    # animation 2.6 s + 0.6 s hold: the user interface stands after about 3.2 s
    assert wait_for(lambda: ui_up(c), timeout=4.0, step=0.2)
    assert 2.9 < time.time() - t0 < 4.5
    c.request(0x43, 0x7e)
    assert wait_for(lambda: (d / "dump.png").exists(), timeout=12)
    time.sleep(0.2)
    dump = np.asarray(Image.open(d / "dump.png").convert("RGB"))
    assert dump.shape == (480, 800, 3) and (dump[:30] != dump[0, 0]).any()


def test_splash_without_option_starts_at_once(spawn):
    t0 = time.time()
    c, _ = spawn()
    assert wait_for(lambda: ui_up(c), timeout=2.0) and time.time() - t0 < 2.0


def test_key_learn_mode_logs_every_code_and_does_nothing(spawn):
    """keys.learn present: even mapped codes are only logged (to learn the real panel codes), no action."""
    c, d = spawn(files={"keys.learn": "1\n"})
    c.request(0x43, 0x67, (48).to_bytes(2, "little"))                       # mapped by default: would stop the scope
    c.request(0x43, 0x67, (24).to_bytes(2, "little"))                       # a timebase knob code
    assert wait_for(lambda: (d / "otd.keys").exists() and len((d / "otd.keys").read_text().splitlines()) >= 2)
    text = (d / "otd.keys").read_text()
    assert "(48)" in text and "(24)" in text
    st = c.status()
    assert st["mode"] == 0 and st["tb"] == 14                               # nothing happened


def test_external_card_shows_and_expires(spawn):
    """0x73 CARD: the PC pushes a card (title, two lines, accent, ttl); it replaces the key-fact toast and expires."""
    c, d = spawn()
    green = (0x22 >> 3) << 11 | (0xC5 >> 2) << 5 | (0x5E >> 3)         # accent 1 in RGB565
    payload = bytes([2, 1]) + b"CAN 500 kbit/s\x00ID 0x2B0 DLC 8\x00data 11 22 33 44\x00"
    assert c.request(0x43, 0x73, payload) == b"\x00"
    time.sleep(0.6)
    fb = c.screenshot()
    assert int((fb[380:420, 346:350] == green).sum()) > 20             # accent bar of the card
    time.sleep(2.6)                                                      # ttl 2 s: back to the automatic toast
    fb = c.screenshot()
    assert int((fb[380:420, 346:350] == green).sum()) == 0


def test_timebase_knob_decodes_quadrature_one_step_per_detent(spawn):
    """SEC/DIV (stepped knob): right cycle 28,25,29,24; a new direction counts after two codes the same way, then one step per four
    codes; a reverse cycle turns the other way after two codes."""
    c, _ = spawn()
    tb0 = c.status()["tb"]
    for code in (28, 25):                                                   # rest position, first move: only noted
        c.request(0x43, 0x67, code.to_bytes(2, "little"))
        time.sleep(0.12)
    assert c.status()["tb"] == tb0
    c.request(0x43, 0x67, (29).to_bytes(2, "little"))                       # second code the same way: one step
    assert wait_for(lambda: c.status()["tb"] == tb0 + 1)
    for code in (24, 28, 25):                                               # three more codes: still the same step
        c.request(0x43, 0x67, code.to_bytes(2, "little"))
        time.sleep(0.12)
    assert c.status()["tb"] == tb0 + 1
    c.request(0x43, 0x67, (29).to_bytes(2, "little"))                       # fourth code: the next step
    assert wait_for(lambda: c.status()["tb"] == tb0 + 2)
    for code in (25, 28):                                                   # reverse: after two codes
        c.request(0x43, 0x67, code.to_bytes(2, "little"))
        time.sleep(0.12)
    assert wait_for(lambda: c.status()["tb"] == tb0 + 1)


def test_fine_knob_gives_a_step_per_code(spawn):
    """trigger level knob: every code is one step (4 per detent), the direction follows the cycle"""
    c, _ = spawn()
    lv0 = c.status()["level"]
    for code in (72, 76, 73, 77, 72):                                       # TG-PADD cycle: 4 steps up
        c.request(0x43, 0x67, code.to_bytes(2, "little"))
        time.sleep(0.12)
    assert wait_for(lambda: c.status()["level"] > lv0)
    up = c.status()["level"]
    for code in (77, 73, 76, 72):                                           # reverse cycle: down again
        c.request(0x43, 0x67, code.to_bytes(2, "little"))
        time.sleep(0.12)
    assert wait_for(lambda: c.status()["level"] < up)


def test_knob_noise_does_not_turn(spawn):
    """a bouncing encoder (A, B, A, B back and forth) gives no detent"""
    c, _ = spawn()
    tb0 = c.status()["tb"]
    for code in (28, 25, 28, 25, 28, 25, 28, 25, 28, 25):
        c.request(0x43, 0x67, code.to_bytes(2, "little"))
        time.sleep(0.1)
    time.sleep(0.3)
    assert c.status()["tb"] == tb0


# Replay of codes recorded at the real SEC/DIV knob (3 detents to the right, real timing): the timebase must move
REAL = [(0, 24), (82, 28), (177, 25), (303, 29), (340, 24), (665, 28), (730, 25), (813, 29), (1165, 24), (1221, 28), (1315, 25), (1399, 29)]


def test_real_timebase_knob_recording_moves_the_timebase(spawn):
    c, _ = spawn()
    tb0 = c.status()["tb"]
    t0 = time.time()
    for ms, code in REAL:
        while time.time() - t0 < ms / 1000.0:
            time.sleep(0.002)
        c.request(0x43, 0x67, code.to_bytes(2, "little"))
    assert wait_for(lambda: c.status()["tb"] > tb0, timeout=3.0), (tb0, c.status()["tb"])
    time.sleep(0.3)
    assert c.status()["tb"] == tb0 + 3


def test_knob_lab_draws_bars_and_does_not_act(spawn):
    """keys.learn starting with 'l': knob codes only move the lab bars (all variants count), the timebase stays"""
    c, _ = spawn(files={"keys.learn": "lab\n"})
    tb0 = c.status()["tb"]
    time.sleep(0.8)                                                          # menu_poll notices the lab file
    for ms, code in REAL:
        c.request(0x43, 0x67, code.to_bytes(2, "little"))
        time.sleep(0.02)
    time.sleep(0.6)
    assert c.status()["tb"] == tb0
    fb = c.screenshot()
    assert fb is not None
    save_png(fb, "knob_lab")


# analog front end writer (analog.c): controlled only on a scope started with -K (cold start); locked in the default boot
CAL_ZERO = [[29000 + ch * 9 + vb * 7 for vb in range(11)] for ch in range(2)]
CAL_FACT = [[0.87 + 0.01 * vb for vb in range(11)] for ch in range(2)]
VGA = [213, 162, 121, 60, 24, 12, 6, 65, 33, 16, 7]
VK = [1, 2, 4, 8, 20, 40, 80, 8, 16, 32, 80]


def _cal_bytes(zero=None):
    buf = bytearray(0x8A20)
    z = zero or CAL_ZERO
    for ch in range(2):
        for vb in range(11):
            struct.pack_into("<if", buf, 0x8894 + (ch * 11 + vb) * 8, z[ch][vb], CAL_FACT[ch][vb])
    return bytes(buf)


def _afe(c, op, ch=0, val=0):
    return c.request(0x43, 0x7C, bytes([op, ch]) + (val & 0xFFFF).to_bytes(2, "little"))


def _afe_status(c):
    r = c.request(0x43, 0x7C, b"\x00")
    return {"enabled": r[0], "init": r[1], "fault": r[2], "writes": r[3] | r[4] << 8, "refused": r[5] | r[6] << 8, "reason": r[7],
            "b1": r[8] | r[9] << 8, "b2": r[10] | r[11] << 8, "n1": r[12] | r[13] << 8, "n2": r[14] | r[15] << 8,
            "reserved": r[16:22]}


def _shadow(c):
    r = c.request(0x43, 0x68, b"")
    return [r[2 * i] | r[2 * i + 1] << 8 for i in range(len(r) // 2)]


def _afe_spawn(spawn, vb=(5, 5), cal=True, files=None):
    """a scope started with -K vb0,vb1: waits until the cold start is done (the only way the analog stage is written)"""
    f = dict(files or {})
    if cal:
        f["chk1kb"] = _cal_bytes()
    c, d = spawn(files=f, args=("-t", "14", "-K", f"{vb[0]},{vb[1]}"))
    if cal:
        assert wait_for(lambda: (d / "otd.cold").exists() and (d / "otd.cold").read_text().strip() == "cold start result 0", timeout=8.0)
        assert wait_for(lambda: _afe_status(c)["init"] == 1)
    return c, d


def test_analog_writer_is_closed_in_the_default_boot(spawn):
    c, _ = spawn(files={"chk1kb": _cal_bytes()})                               # no -K, no gate file
    assert _afe(c, 1, 0, CAL_ZERO[0][5]) == b"\x02"
    st = _afe_status(c)
    assert st["enabled"] == 0 and st["init"] == 0 and st["writes"] == 0 and st["refused"] == 1 and st["reserved"] == bytes(6)
    assert _shadow(c)[0x24] != CAL_ZERO[0][5]                                   # nothing reached the (simulated) register
    c2, _ = spawn(files={"analog.enable": "1\n", "chk1kb": _cal_bytes()})      # the gate file alone does not open it: no cold start, no front end state
    assert _afe(c2, 1, 0, CAL_ZERO[0][5]) == b"\x03"
    assert _afe_status(c2)["init"] == 0 and _shadow(c2)[0x40] == 0


def test_analog_writer_position_dac_steps_and_limits(spawn):
    c, _ = _afe_spawn(spawn, files={"analog.enable": "1\n"})
    z1, z2 = CAL_ZERO[0][5], CAL_ZERO[1][5]                                     # the cold start leaves the position DACs at the calibrated zero of range 5
    st = _afe_status(c)
    assert st["enabled"] == 1 and st["init"] == 1 and (st["b1"], st["b2"]) == (z1, z2) and st["reserved"] == bytes(6)
    assert _afe(c, 1, 0, z1) == b"\x00"                                        # C1: the cold-start value
    sh = _shadow(c)
    assert sh[0x24] == z1 and sh[0x25] == 0x0030
    time.sleep(0.07)
    assert _afe(c, 2, 0, 100) == b"\x00"                                       # C2: +100 codes
    assert _shadow(c)[0x24] == z1 + 100
    assert _afe(c, 2, 0, -100 & 0xFFFF) == b"\x06"                             # too fast after the last write
    time.sleep(0.07)
    assert _afe(c, 2, 0, -100 & 0xFFFF) == b"\x00" and _shadow(c)[0x24] == z1 - 100
    time.sleep(0.07)
    assert _afe(c, 2, 0, 301) == b"\x05" and _afe(c, 2, 0, -301 & 0xFFFF) == b"\x05"       # outside the window
    assert _afe(c, 1, 0, z1 + 400) == b"\x05" and _afe(c, 1, 0, 0) == b"\x05" and _afe(c, 1, 0, 0xFFFF) == b"\x05"
    assert _afe(c, 1, 2, z1) == b"\x01"                                        # no such channel
    time.sleep(0.07)
    assert _afe(c, 1, 1, z2 + 5) == b"\x00" and _shadow(c)[0x20] == z2 + 5     # CH2 has its own zero
    assert _shadow(c)[0x24] == z1 - 100                                        # CH1 untouched


def test_analog_writer_position_dac_needs_the_gate_file_even_with_k(spawn):
    c, _ = _afe_spawn(spawn)
    assert _afe(c, 1, 0, CAL_ZERO[0][5]) == b"\x02"


def test_analog_writer_cap_per_start(spawn):
    c, _ = _afe_spawn(spawn, files={"analog.enable": "1\n"})
    z1 = CAL_ZERO[0][5]
    for i in range(200):
        time.sleep(0.052)
        assert _afe(c, 1, 0, z1 + (i % 3)) == b"\x00", i
    time.sleep(0.06)
    assert _afe(c, 1, 0, z1) == b"\x07"                                        # the 201st write is refused
    assert _afe_status(c)["writes"] == 200


def test_analog_relays_and_gain_are_not_reachable_from_the_link(spawn):
    c, _ = _afe_spawn(spawn, files={"analog.enable": "1\n"})
    for reg in (0x40, 0x41, 0x42, 0x1C, 0x24, 0x16, 0x20):
        try:
            assert c.request(0x43, 0x60, bytes([0, reg]) + (0x1234).to_bytes(2, "little"))[0] == 1      # the old register write must still refuse the analog stage
        except AssertionError:
            raise
        except Exception:
            pass
    sh = _shadow(c)
    assert all(sh[r] != 0x1234 for r in (0x40, 0x41, 0x42, 0x1C, 0x24, 0x16, 0x20))


# raw register access (0x7d): gated, with rules that protect the analog stage
def _raw(c, *recs):
    pl = b"".join(bytes([0, r]) + (v & 0xFFFF).to_bytes(2, "little") for r, v in recs)
    return c.request(0x43, 0x7D, pl)


def _raw_shadow(c):
    r = c.request(0x43, 0x7D, b"")
    sh = [r[2 * i] | r[2 * i + 1] << 8 for i in range(0x50)]
    return sh, {"writes": r[160] | r[161] << 8, "refused": r[162] | r[163] << 8, "fault": r[164], "r40": r[165] | r[166] << 8}


def test_raw_access_is_closed_without_the_gate_file(spawn):
    c, _ = _afe_spawn(spawn)                                                   # cold start done, but no raw.enable
    r40 = _shadow(c)[0x40]
    assert _raw(c, (0x40, r40))[0] == 2
    c2, _ = spawn(files={"raw.enable": "1\n"})                                 # the gate file alone, no cold start: locked
    assert _raw(c2, (0x40, 0x4E8E))[0] == 3
    assert _shadow(c2)[0x40] != 0x4E8E


def test_raw_access_writes_and_reads_back_the_shadow(spawn):
    c, _ = _afe_spawn(spawn, files={"raw.enable": "1\n"})
    sh, st = _raw_shadow(c)
    r40 = sh[0x40]
    assert r40 == 0x4E8E and sh[0x24] == CAL_ZERO[0][5] and st["writes"] == 0                      # the state the cold start wrote is the starting point
    assert _raw(c, (0x24, 0x7250), (0x25, 0x0030))[:1] == b"\x00"
    assert _shadow(c)[0x24] == 0x7250 and _raw_shadow(c)[0][0x24] == 0x7250
    assert _raw(c, (0x41, 0x020C))[:1] == b"\x00"                                                  # VGA code 12 on CH1
    time.sleep(0.02)
    assert _raw(c, (0x40, r40 ^ 0x0004))[:1] == b"\x00"                                            # a relay bit
    assert _raw_shadow(c)[1]["r40"] == 1


def test_raw_access_rules_protect_the_hardware(spawn):
    c, _ = _afe_spawn(spawn, files={"raw.enable": "1\n"})
    r40 = _shadow(c)[0x40]
    assert _raw(c, (0x25, 0x1234))[0] == 10                                                        # a DAC command word is always 0x0030, not latched
    assert _raw_shadow(c)[1]["fault"] == 0
    assert _raw(c, (0x40, r40 | 0x0011))[0] == 11                                                  # both max-sps bits: latched
    sh, st = _raw_shadow(c)
    assert st["fault"] == 1 and sh[0x40] == r40
    assert _raw(c, (0x24, 0x7249))[0] == 4                                                         # nothing is accepted after a fault


def test_raw_access_other_forbidden_values_latch(spawn):
    for rec in ((0x40, 0x0040), (0x40, 0x2000), (0x40, 0x8000), (0x41, 0x0300), (0x41, 0x0500), (0x41, 0x0700), (0x41, 0x1000), (0x42, 0x0002), (0x43, 0), (0x44, 1)):
        c, _ = _afe_spawn(spawn, files={"raw.enable": "1\n"})
        assert _raw(c, rec)[0] == 11, rec
        assert _raw_shadow(c)[1]["fault"] == 1, rec


def test_raw_access_relay_rate_and_unknown_registers(spawn):
    c, _ = _afe_spawn(spawn, files={"raw.enable": "1\n"})
    r40 = _shadow(c)[0x40]
    assert _raw(c, (0x40, r40))[0] == 0
    assert _raw(c, (0x40, r40))[0] == 9                                                            # less than 10 ms after the last relay word
    time.sleep(0.02)
    assert _raw(c, (0x40, r40))[0] == 0
    assert _raw(c, (0x50, 0))[0] == 1 and _raw(c, (0x2F, 0))[0] == 1                               # unknown registers
    assert _raw_shadow(c)[1]["fault"] == 0


def test_raw_access_error_reports_the_record_index(spawn):
    c, _ = _afe_spawn(spawn, files={"raw.enable": "1\n"})
    r = _raw(c, (0x24, 0x7250), (0x25, 0x0030), (0x50, 0))
    assert r[0] == 1 and r[1] == 2 and _shadow(c)[0x24] == 0x7250                                  # the first two were done


# relay part of the analog writer: ranges, coupling, bandwidth, position (0x7c ops 5..10), open after the cold start of -K
def _op(c, *b):
    return c.request(0x43, 0x7C, bytes(b))


def _log(c):
    r = c.request(0x43, 0x7C, bytes([9]))
    return [(r[3 * i], r[3 * i + 1] | r[3 * i + 2] << 8) for i in range(len(r) // 3)]


def _afe_state(c):
    r = c.request(0x43, 0x7C, bytes([10]))
    return {"armed": r[0], "vb": [r[1], r[2]], "couple": [r[3], r[4]], "bw": [r[5], r[6]],
            "pos": [struct.unpack("<h", r[7:9])[0], struct.unpack("<h", r[9:11])[0]], "relay": r[11] | r[12] << 8, "log": r[13] | r[14] << 8}


def test_relay_ops_are_locked_without_the_cold_start(spawn):
    c, _ = spawn(files={"analog.enable": "1\n", "chk1kb": _cal_bytes()})      # default boot: no -K, even with the gate file and the calibration
    for rec in ((5, 0, 7, 0), (6, 0, 2), (7, 0, 1), (8, 0, 5, 0)):
        assert _op(c, *rec) == b"\x02", rec
    assert _op(c, 3) == b"\xff" and _op(c, 4, 5, 5) == b"\xff"                   # the old ops 3 and 4 do not exist any more
    assert _op(c, 11, 7, 7, 0, 0, 0) == b"\x02" and _op(c, 11, 7, 7, 0, 0, 1) == b"\x02"      # the cold start is only done by -K
    assert _afe_state(c)["armed"] == 0 and _afe_state(c)["log"] == 0
    assert _shadow(c)[0x40] == 0 and _shadow(c)[0x24] != CAL_ZERO[0][5]       # not one register was written


def test_relay_cold_start_state_is_armed_and_needs_a_plausible_calibration_file(spawn):
    c, _ = _afe_spawn(spawn)
    st = _afe_state(c)
    assert st["armed"] == 1 and st["vb"] == [5, 5] and st["couple"] == [0, 0] and st["bw"] == [0, 0] and st["pos"] == [0, 0]
    bad = [[100] * 11, [100] * 11]
    c2, d2 = spawn(files={"chk1kb": _cal_bytes(bad)}, args=("-t", "14", "-K", "5,5"))
    assert wait_for(lambda: (d2 / "otd.cold").exists() and (d2 / "otd.cold").read_text().strip() == "cold start result 14", timeout=8.0)
    assert _op(c2, 5, 0, 7, 0) == b"\x02" and _afe_status(c2)["init"] == 0


def test_relay_divider_orders_and_log(spawn):
    c, _ = _afe_spawn(spawn)
    n0 = len(_log(c))                                                          # the writes of the cold start
    assert _op(c, 5, 0, 7, 0) == b"\x00"                                       # 5 -> 7: insert the divider, relay first, then gain 65
    lg = _log(c)[n0:]
    regs = [r for r, _ in lg]
    i_r40 = regs.index(0x40)
    i_vga = [i for i, (r, v) in enumerate(lg) if r == 0x41 and v == (0x200 | VGA[7])][0]
    assert i_r40 < i_vga and lg[i_r40][1] & 0x0020
    sh = _shadow(c)
    assert sh[0x40] & 0x0020 and sh[0x24] == int(CAL_ZERO[0][7] + 0)           # position 0 of range 7
    time.sleep(0.15)
    n1 = len(_log(c))
    assert _op(c, 5, 0, 5, 0) == b"\x00"                                       # 7 -> 5: remove the divider, gain first, then the relay
    lg2 = _log(c)[n1:]
    i_vga2 = [i for i, (r, v) in enumerate(lg2) if r == 0x41 and v == (0x200 | VGA[5])][-1]
    i_r402 = [i for i, (r, v) in enumerate(lg2) if r == 0x40 and not v & 0x0020][-1]
    assert i_vga2 < i_r402
    assert _shadow(c)[0x40] & 0x0020 == 0 and _afe_state(c)["vb"] == [5, 5]


def test_relay_range_rules(spawn):
    c, _ = _afe_spawn(spawn)
    assert _op(c, 5, 0, 2, 0) == b"\x0f"                                       # sensitive range needs "allow"
    assert _op(c, 5, 0, 11, 0) == b"\x12" and _op(c, 5, 2, 5, 0) == b"\x12"
    assert _op(c, 5, 0, 6, 0) == b"\x00"
    assert _op(c, 5, 0, 5, 0) == b"\x10"                                       # a second range change within 100 ms
    time.sleep(0.12)
    assert _op(c, 5, 0, 2, 1) == b"\x00"                                       # allowed explicitly
    assert _shadow(c)[0x24] == CAL_ZERO[0][2]


def test_relay_coupling_goes_through_ac(spawn):
    c, _ = _afe_spawn(spawn)
    n0 = len(_log(c))
    assert _op(c, 6, 0, 2) == b"\x00"                                          # DC -> GND: C off first, then B off
    r40 = [v for r, v in _log(c)[n0:] if r == 0x40]
    assert r40 == [0x4E8E & ~0x0080, (0x4E8E & ~0x0080) & ~0x0004], [hex(v) for v in r40]
    assert _afe_state(c)["couple"] == [2, 0]
    n1 = len(_log(c))
    assert _op(c, 6, 0, 0) == b"\x00"                                          # GND -> DC: B on first, then C on
    r40 = [v for r, v in _log(c)[n1:] if r == 0x40]
    assert r40 == [0x4E8E & ~0x0080, 0x4E8E], [hex(v) for v in r40]
    assert _shadow(c)[0x40] == 0x4E8E
    assert _op(c, 6, 1, 1) == b"\x00" and _afe_state(c)["couple"] == [0, 1]    # CH2 DC -> AC


def test_relay_bandwidth_limit_and_position(spawn):
    c, _ = _afe_spawn(spawn)
    assert _op(c, 7, 0, 1) == b"\x00"                                          # limit on: bit cleared, DAC 0x1c = 0xed80
    sh = _shadow(c)
    assert sh[0x40] & 0x0008 == 0 and sh[0x1C] == 0xED80 and sh[0x1D] == 0x0030
    assert _op(c, 7, 0, 0) == b"\x00" and _shadow(c)[0x40] & 0x0008 and _shadow(c)[0x1C] == 0xA8C0
    time.sleep(0.02)
    assert _op(c, 8, 0, 100 & 0xFF, 0) == b"\x00"                              # position +100 counts at range 5
    assert _shadow(c)[0x24] == int(CAL_ZERO[0][5] + VK[5] * CAL_FACT[0][5] * 100 + 0) or abs(_shadow(c)[0x24] - (CAL_ZERO[0][5] + VK[5] * CAL_FACT[0][5] * 100)) <= 1
    assert _op(c, 8, 0, *struct.pack("<h", 501)) == b"\x12"                    # beyond the limit of range 5 (500)
    assert _op(c, 8, 0, *struct.pack("<h", -500)) == b"\x00"


def test_relay_cap_per_start(spawn):
    c, _ = _afe_spawn(spawn)
    res = []
    for i in range(50):                                                        # DC -> AC -> DC: one relay bit per call
        res.append(_op(c, 6, 0, 1 if i % 2 == 0 else 0)[0])
    assert res[:5] == [0, 0, 0, 0, 0]
    assert 17 in res and _afe_state(c)["relay"] == 40
    assert _afe_state(c)["relay"] <= 40


def test_cold_start_by_k_writes_the_whole_front_end(spawn):
    c, d = spawn(files={"chk1kb": _cal_bytes()}, args=("-t", "14", "-K", "7,7"))
    assert wait_for(lambda: (d / "otd.cold").exists(), timeout=8.0)
    assert (d / "otd.cold").read_text().strip() == "cold start result 0"
    sh = _shadow(c)
    assert sh[0x40] == 0x5EAE, hex(sh[0x40])                                                # CH1 0x00ae | CH2 0x5e00: A, B, C, limit off, divider
    assert sh[0x24] == CAL_ZERO[0][7] and sh[0x20] == CAL_ZERO[1][7] and sh[0x25] == 0x30 and sh[0x1C] == 0xA8C0
    lg = _log(c)
    assert lg[0] == (0x40, 0) and lg[1] == (0x41, 0)                                        # the first writes of the cold start
    i_div = [i for i, (r, v) in enumerate(lg) if r == 0x40 and v & 0x0020][0]
    i_vga = [i for i, (r, v) in enumerate(lg) if r == 0x41 and v == (0x200 | VGA[7])][0]
    assert i_div < i_vga                                                                    # divider before the gain
    st = _afe_state(c)
    assert st["armed"] == 1 and st["vb"] == [7, 7] and st["couple"] == [0, 0]
    time.sleep(0.15)
    assert _op(c, 5, 0, 8, 0) == b"\x00"                                                    # the normal operations work after a cold start


def test_cold_start_rules(spawn):
    c, _ = _afe_spawn(spawn)
    time.sleep(0.2)
    assert _op(c, 11, 7, 7, 0, 0, 0) == b"\x14"                                             # already initialised by -K: only with force
    assert _op(c, 11, 2, 7, 0, 0, 1) == b"\x0f"                                             # sensitive range refused
    assert _op(c, 11, 7, 11, 0, 0, 1) == b"\x12" and _op(c, 11, 7, 7, 3, 0, 1) == b"\x12"
    assert _op(c, 11, 9, 9, 2, 2, 1) == b"\x00"                                             # GND at the start is fine
    assert _afe_state(c)["couple"] == [2, 2]
    c4, _ = spawn(files={"analog.enable": "1\n"})
    assert _op(c4, 11, 7, 7, 0, 0, 0) == b"\x02"                                            # no -K: the scope never cold-starts on a link command


def test_boot_cold_start_option_initialises_the_front_end(spawn):
    """otd -K 7,7 (boot without the vendor program): the front end is written once after the DACs are enabled, no gate file needed"""
    c, d = spawn(args=("-t", "14", "-K", "7,7"), files={"chk1kb": _cal_bytes()})
    assert wait_for(lambda: (d / "otd.cold").exists(), timeout=5.0)
    assert (d / "otd.cold").read_text().strip() == "cold start result 0"
    sh = _shadow(c)
    assert sh[0x40] == 0x5EAE and sh[0x24] == CAL_ZERO[0][7]
    assert _afe_state(c)["armed"] == 1
    assert _op(c, 5, 0, 8, 0) == b"\x00"                                                    # -K is the consent: the later operations (range change) work without analog.enable (afe_live)
    assert _afe_state(c)["vb"][0] == 8


def test_boot_cold_start_reports_a_missing_calibration(spawn):
    c, d = spawn(args=("-t", "14", "-K", "7,7"))
    assert wait_for(lambda: (d / "otd.cold").exists(), timeout=5.0)
    assert (d / "otd.cold").read_text().strip() == "cold start result 14"
    assert _shadow(c)[0x40] == 0                                                            # nothing was written


def test_trigger_marker_follows_the_level(spawn):
    """the T marker at the right edge of the grid is drawn at the trigger level (2 px per count)"""
    c, _ = spawn(args=("-t", "14", "-1", "square:1000:60"))
    CH1 = ((0xFF >> 3) << 11) | ((0xD4 >> 2) << 5) | (0x3B >> 3)

    def marker_y():
        time.sleep(0.5)
        fb = c.screenshot()
        ys = [y for y in range(36, 436) if (fb[y, 662:667] == CH1).sum() >= 4]
        return (min(ys) + max(ys)) // 2 if ys else None

    for level in (0, 30, -30):
        c.config(tb=14, level=level, auto=1, mode=0)
        y = marker_y()
        assert y is not None and abs(y - (236 - 2 * level)) <= 3, (level, y)
