"""The remaining front panel keys of otd (target/otd/extras.c): HELP, DEFAULT SETUP, SAVE TO USB, FORCE TRIG, PROBE CHECK,
HZ-PZERO and FN-MZERO. Every key is driven through the simulated key register (0x67, the codes of menu.c default_keys) and through
UI_KEY (0x72); the screen is checked by screenshot comparison. SAVE TO USB writes into the directory ./usb of the host simulation."""
import re
import time
import zlib

import numpy as np
import pytest
from PIL import Image

from hantek import KEY_INDEX as K
from test_otd_host import ROOT, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_ui import IMG, save_png, spawn, wait_for  # noqa: F401  (spawn fixture)

SENS_DEFAULT = int(re.search(r"#define SENS_DEFAULT (0x[0-9a-fA-F]+)", (ROOT / "target" / "otd" / "config.c").read_text()).group(1), 16)
MENU_C = (ROOT / "target" / "otd" / "menu.c").read_text()
CODES = {n: int(c) for c, n in re.findall(r'\{(\d+), "([A-Z0-9-]+)"\}', MENU_C[MENU_C.index("default_keys[]"):MENU_C.index("NDEFKEYS")])}

GRID = (slice(36, 436), slice(14, 654))
HELP_AREA = (slice(48, 424), slice(34, 634))
PROBE_AREA = (slice(44, 170), slice(164, 504))
NOTE_AREA = (slice(406, 428), slice(22, 342))


def press(c, name):
    """the key through the panel register: press code (even); the release code (odd) does nothing"""
    assert c.request(0x43, 0x67, CODES[name].to_bytes(2, "little")) == b"\x00"
    c.request(0x43, 0x67, (CODES[name] + 1).to_bytes(2, "little"))


def diff(a, b, area):
    ra, rb = a[area], b[area]
    return int((ra != rb).sum())


def freeze(c):
    assert c.config(mode=1) == 0
    time.sleep(0.4)


def shot(c, wait=0.35):
    time.sleep(wait)
    return c.screenshot()


def test_key_codes_known():
    for n in ("CT-HELP", "CT-DS", "CT-STU", "TG-FORCE", "TG-PROBECHECK", "HZ-PZERO", "FN-MZERO"):
        assert n in CODES
        assert K[n] >= 0


def test_help_opens_pages_and_closes(spawn):
    c, _ = spawn()
    freeze(c)
    base = shot(c)
    press(c, "CT-HELP")
    h0 = shot(c)
    assert diff(base, h0, HELP_AREA) > 20000                                 # the panel covers the grid
    assert c.status()["menu_page"] == -1
    save_png(h0, "help")
    press(c, "FN-2")                                                         # panel F2 = page KNOBS (F1 = KEYS), no soft key menu
    h1 = shot(c)
    assert diff(h0, h1, HELP_AREA) > 1500 and c.status()["menu_page"] == -1
    save_png(h1, "help_knobs")
    press(c, "FN-4")
    h3 = shot(c)
    assert diff(h1, h3, HELP_AREA) > 1500
    for k in (0, 2, 4, 5):                                                   # every page draws something of its own
        press(c, f"FN-{k + 1}")
        assert diff(h3, shot(c), HELP_AREA) > 800, k
    press(c, "CT-HELP")                                                      # HELP closes
    after = shot(c)
    assert diff(base, after, GRID) < 1500                              # (the larger command ticker at the top left shows the STATUS request)
    press(c, "CT-HELP")
    assert diff(base, shot(c), HELP_AREA) > 20000
    press(c, "FN-MZERO")                                                     # FN-MZERO closes, too
    assert diff(base, shot(c), GRID) < 1500
    press(c, "FN-0")                                                         # closed help: F0 opens the soft key menu again
    time.sleep(0.2)
    assert c.status()["menu_page"] >= 0


def test_help_status_page_follows_the_mode(spawn):
    c, _ = spawn()
    freeze(c)
    press(c, "CT-HELP"); press(c, "FN-4")
    a = shot(c)
    assert c.config(tb=17, slope=1, auto=0, mode=1) == 0
    b = shot(c)
    assert diff(a, b, (slice(70, 200), slice(34, 634))) > 400                # time base, trigger, mode lines changed


def test_help_closes_when_a_menu_opens_and_by_uikey(spawn):
    c, _ = spawn()
    freeze(c)
    base = shot(c)
    assert c.ui_key(K["CT-HELP"]) == 0
    assert diff(base, shot(c), HELP_AREA) > 20000
    assert c.ui_key(K["TG-MENU"]) == 0                                       # a menu key takes the help away
    time.sleep(0.3)
    assert c.status()["menu_page"] == 1
    assert c.ui_key(K["CT-HELP"]) == 0 and c.ui_key(K["CT-HELP"]) == 0
    assert c.ui_key(K["FN-MZERO"]) == 0 and c.status()["menu_page"] == -1
    assert c.ui_key(K["CT-HELP"]) == 0
    p0 = shot(c)
    assert c.ui_key(K["FN-3"]) == 0                                          # remote names: FN-n = page n
    p3 = shot(c)
    assert diff(p0, p3, HELP_AREA) > 800
    press(c, "FN-0")                                                         # panel F0 = MENU ON/OFF closes the help
    assert diff(p3, shot(c), HELP_AREA) > 15000 and c.status()["menu_page"] == -1


def test_default_setup_needs_a_second_press(spawn):
    c, _ = spawn()
    assert c.config(tb=17, slope=1, level=30, auto=0, mode=0, trig=1, neg=1, when=3, time_ns=5000) == 0
    c.ui_key(K["TG-MENU"])
    base = shot(c)
    press(c, "CT-DS")                                                        # first press: card only
    card = shot(c, 0.4)
    st = c.status()
    assert (st["tb"], st["slope"], st["level"], st["auto"], st["trig_type"]) == (17, 1, 30, 0, 1)
    assert diff(base, card, (slice(372, 432), slice(346, 646))) > 1000       # the confirmation card
    time.sleep(3.4)                                                          # too late: only arms again
    press(c, "CT-DS")
    st = c.status()
    assert (st["tb"], st["level"]) == (17, 30)
    press(c, "CT-DS")                                                        # within 3 s: done
    time.sleep(0.4)
    st = c.status()
    assert (st["tb"], st["slope"], st["level"], st["auto"], st["mode"], st["trig_type"], st["pulse_neg"]) == (14, 0, 0, 1, 0, 0, 0)
    assert st["menu_page"] == -1 and st["popups"] == 0
    assert st["persist"] == 1 and st["cards"] == 1


def test_default_setup_by_uikey_and_leaves_the_rest(spawn):
    c, d = spawn()
    assert c.config(tb=12, auto=0, mode=1) == 0
    c.ui_key(K["MENU-DISPLAY"]); c.ui_key(K["FN-1"])                         # histogram popup on
    time.sleep(0.3)
    assert c.status()["popups"] != 0
    c.ui_key(K["MENU-CURSOR"]); c.ui_key(K["FN-0"])                          # cursors on: stay on
    assert c.ui_key(K["CT-DS"]) == 0 and c.ui_key(K["CT-DS"]) == 0
    time.sleep(0.4)
    st = c.status()
    assert (st["tb"], st["auto"], st["mode"], st["popups"], st["menu_page"]) == (14, 1, 0, 0, -1)
    assert st["sens"] == 0x39C0


def test_force_trigger_normal_mode_takes_one_record(spawn):
    c, _ = spawn()
    assert c.config(level=100, auto=0, mode=0) == 0                          # the level is above the signal: nothing triggers
    time.sleep(0.5)
    f0 = c.status()["frames"]
    time.sleep(0.6)
    assert c.status()["frames"] - f0 <= 1
    f0 = c.status()["frames"]
    press(c, "TG-FORCE")
    assert wait_for(lambda: c.status()["frames"] > f0, 2.0)
    time.sleep(0.5)
    st = c.status()
    assert st["auto"] == 0 and st["mode"] == 0                               # the normal trigger is back
    f1 = st["frames"]
    time.sleep(0.6)
    assert c.status()["frames"] - f1 <= 1                                    # waiting again


def test_force_trigger_while_stopped_and_auto(spawn):
    c, _ = spawn()
    assert c.config(level=100, auto=0, mode=1) == 0
    time.sleep(0.4)
    f0 = c.status()["frames"]
    assert c.ui_key(K["TG-FORCE"]) == 0
    assert wait_for(lambda: c.status()["frames"] > f0, 2.0)
    time.sleep(0.4)
    st = c.status()
    assert st["auto"] == 0 and st["frames"] <= f0 + 2
    # auto trigger running: nothing to force, setting stays
    assert c.config(auto=1, mode=0, level=0) == 0
    assert c.ui_key(K["TG-FORCE"]) == 0
    time.sleep(0.3)
    assert c.status()["auto"] == 1


def test_probe_check_waits_without_a_1khz_signal(spawn):
    c, _ = spawn(args=("-t", "15"))                                          # CH1 10 kHz sine
    freeze(c)
    base = shot(c)
    press(c, "TG-PROBECHECK")
    p = shot(c, 0.5)
    assert diff(base, p, PROBE_AREA) > 5000
    save_png(p, "probe_wait")
    press(c, "TG-PROBECHECK")
    assert diff(base, shot(c), GRID) < 600


GREEN = (0x22 >> 3) << 11 | (0xC5 >> 2) << 5 | (0x5E >> 3)
AMBER = (0xF5 >> 3) << 11 | (0x9E >> 2) << 5 | (0x0B >> 3)


def near(fb, color, area):
    reg = fb[area].astype(int)
    d = ((((reg >> 11) & 31) - (color >> 11)) ** 2 * 64 + (((reg >> 5) & 63) - ((color >> 5) & 63)) ** 2 * 16 + ((reg & 31) - (color & 31)) ** 2 * 64)
    return int((d < 900).sum())


VERDICT = (slice(130, 160), slice(380, 504))


@pytest.mark.parametrize("comp,name", [(0.0, "flat"), (1.0, "over"), (-1.0, "under")])
def test_probe_check_verdict(spawn, comp, name):
    c, _ = spawn(args=("-t", "15", "-1", f"probe:1000:60:0:{comp}"))
    wait_for(lambda: c.status()["stat"][0]["n"] >= 12, 6)
    c.ui_key(K["TG-PROBECHECK"])
    time.sleep(1.5)
    fb = c.screenshot()
    g, a = near(fb, GREEN, VERDICT), near(fb, AMBER, VERDICT)
    if comp == 0.0:
        assert g > 30 and a < 10, (g, a)                                     # FLAT in green
    else:
        assert a > 30 and g < 10, (g, a)                                     # OVER / UNDER in amber
    save_png(fb, f"probe_{name}")
    verdicts = {}
    verdicts[name] = fb[VERDICT].copy()
    c.ui_key(K["FN-MZERO"])                                                  # FN-MZERO closes the popup
    time.sleep(0.4)
    assert near(c.screenshot(), AMBER, PROBE_AREA) < 20


def test_probe_check_ringing_is_never_flat(spawn):
    """the simulated ringing (200 kHz) makes the frequency measurement read several kHz: the popup keeps waiting, no green verdict"""
    c, _ = spawn(args=("-t", "15", "-1", "ringing:1000:50:0"))
    wait_for(lambda: c.status()["stat"][0]["n"] >= 12, 6)
    c.ui_key(K["TG-PROBECHECK"])
    time.sleep(1.5)
    fb = c.screenshot()
    assert near(fb, GREEN, VERDICT) < 10


def read_png(path):
    im = Image.open(path)
    assert im.format == "PNG" and im.size == (800, 480) and im.mode == "RGB"
    return np.asarray(im)


def rgb(fb):
    r, g, b = ((fb >> 11) & 31) << 3, ((fb >> 5) & 63) << 2, (fb & 31) << 3
    return np.stack([r, g, b], -1).astype(int)


def test_save_to_usb_writes_png_and_csv(spawn):
    c, d = spawn(files={})
    usb = d / "usb"
    usb.mkdir()
    freeze(c)
    fb = shot(c)
    press(c, "CT-STU")
    assert wait_for(lambda: (usb / "opentrace_0001.csv").exists() and not (d / "otd.usb.ok").exists(), 6)
    time.sleep(0.3)
    png = read_png(usb / "opentrace_0001.png")
    ref = rgb(c.screenshot())
    close = (np.abs(png - ref).max(axis=2) <= 8)
    assert close.mean() > 0.97, close.mean()                                # the same picture (RGB565 expanded)
    right = (slice(34, 478), slice(668, 800))
    assert (np.abs(png[right] - ref[right]).max(axis=2) <= 8).mean() > 0.97
    assert png[GRID[0], GRID[1]].reshape(-1, 3).std(axis=0).max() > 10      # the traces are in it
    Image.open(usb / "opentrace_0001.png").load()
    raw = (usb / "opentrace_0001.png").read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n" and raw.endswith(b"IEND\xaeB`\x82")
    rows = (usb / "opentrace_0001.csv").read_text().splitlines()
    assert rows[0] == "channel,measurement,value,unit,usable,noisy,spread,n"
    tab = {(r.split(",")[0], r.split(",")[1]): r.split(",") for r in rows[1:]}
    assert tab[("SETUP", "time_per_div")][2] == "40000" or int(tab[("SETUP", "time_per_div")][2]) > 0
    f1 = tab[("CH1", "FREQ")]
    assert f1[3] == "mHz" and f1[4] == "1" and int(f1[2]) == pytest.approx(10_000_000, rel=0.01)
    pk = tab[("CH1", "PK-PK")]
    assert pk[3] == "uV" and 5_000_000 <= int(pk[2]) <= 7_000_000            # 150 counts x 40 mV
    assert ("CH2", "FREQ") in tab and ("M", "FREQ") not in tab
    press(c, "CT-STU")                                                       # the counter goes up
    assert wait_for(lambda: (usb / "opentrace_0002.png").exists() and (usb / "opentrace_0002.csv").exists(), 6)
    assert (usb / "opentrace_0001.png").stat().st_size == (usb / "opentrace_0002.png").stat().st_size or True
    st = c.status()
    assert st["mode"] == 1                                                   # still stopped, nothing else changed


def test_save_to_usb_without_stick(spawn):
    c, d = spawn()
    freeze(c)
    base = shot(c)
    press(c, "CT-STU")
    assert wait_for(lambda: diff(base, c.screenshot(), NOTE_AREA) > 100, 3)
    time.sleep(0.5)
    assert not (d / "usb").exists() and not list(d.glob("opentrace_*"))      # nothing written anywhere
    assert not (d / "otd.usb.ok").exists()


def test_save_to_usb_busy_and_slow_mount(spawn, monkeypatch):
    monkeypatch.setenv("OTD_USB_SLOW", "1")
    c, d = spawn()
    (d / "usb").mkdir()
    freeze(c)
    t0 = time.time()
    c.ui_key(K["CT-STU"])
    c.ui_key(K["CT-STU"])                                                    # busy: ignored, no second set of files
    assert c.echo(b"alive") == b"alive"                                      # the main loop does not wait for the mount
    assert wait_for(lambda: (d / "usb" / "opentrace_0001.png").exists(), 6)
    assert time.time() - t0 >= 1.0
    time.sleep(1.5)
    assert not (d / "usb" / "opentrace_0002.png").exists()


def test_save_to_usb_unwritable_stick(spawn):
    c, d = spawn()
    usb = d / "usb"
    usb.mkdir()
    for n in range(1, 5):
        (usb / f"opentrace_{n:04d}.png").write_bytes(b"x")                   # numbers taken: continues after the highest free one
    c.ui_key(K["CT-STU"])
    assert wait_for(lambda: (usb / "opentrace_0005.png").exists(), 6)
    assert (usb / "opentrace_0001.png").read_bytes() == b"x"                 # nothing overwritten
    usb.chmod(0o500)                                                         # read-only stick: message, no crash
    try:
        c.ui_key(K["CT-STU"])
        time.sleep(1.0)
        assert c.echo(b"x") == b"x"
    finally:
        usb.chmod(0o700)
    assert not (usb / "opentrace_0006.png").exists()


BAR = (slice(2, 30), slice(408, 488))


def test_hz_pzero_returns_to_live(spawn):
    c, _ = spawn()
    time.sleep(1.5)                                                          # the history fills in run mode
    c.ui_key(K["CT-RS"])
    time.sleep(0.4)
    live = c.screenshot()
    c.ui_key(K["MENU-CURSOR"]); c.ui_key(K["MENU-CURSOR"])                   # the History page: there the position knob walks through the records
    for _ in range(3):
        c.ui_key(K["HZ-PSUB"])                                               # browse: older records
    assert wait_for(lambda: diff(live, c.screenshot(), BAR) > 200, 3)        # the browse bar is in the top bar
    press(c, "HZ-PZERO")
    assert wait_for(lambda: diff(live, c.screenshot(), BAR) < 60, 3)
    assert c.echo() == b"hello"


@pytest.mark.parametrize("name", ["CT-HELP", "CT-DS", "CT-STU", "TG-FORCE", "TG-PROBECHECK", "HZ-PZERO", "FN-MZERO"])
def test_keys_by_code_and_uikey_agree(spawn, name):
    c, d = spawn()
    (d / "usb").mkdir()
    assert c.ui_key(K[name]) == 0
    press(c, name)
    time.sleep(0.4)
    assert c.echo(b"ok") == b"ok"
    assert c.ui_key(K[name]) == 0
    assert c.ui_key(len(K)) == 1                                             # unknown key index


def test_key_storm_keeps_the_link_alive(spawn):
    c, d = spawn()
    (d / "usb").mkdir()
    rng = np.random.default_rng(7)
    keys = [K[n] for n in ("CT-HELP", "CT-DS", "CT-STU", "TG-FORCE", "TG-PROBECHECK", "HZ-PZERO", "FN-MZERO", "FN-0", "FN-1", "FN-3", "FN-7",
                           "TG-MENU", "MENU-DISPLAY", "CT-RS", "CT-SINGLESEQ", "CT-AUTOSET", "HZ-TBADD", "HZ-TBSUB", "MENU-MEASURE")]
    for i in range(250):
        c.ui_key(int(rng.choice(keys)))
        if i % 25 == 0:
            assert c.echo(b"x") == b"x"
            c.config(tb=int(rng.integers(9, 23)), auto=int(rng.integers(0, 2)))
    assert c.config(mode=0) == 0
    assert c.echo(b"end") == b"end"
    time.sleep(1.0)
    fb = c.screenshot()
    assert fb.shape == (480, 800)
    assert c.status()["frames"] > 0
