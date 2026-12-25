"""Colour schemes, custom backgrounds and the channel of the right column (docs/ui/themes.md): pixel colours of the traces and of the chrome per scheme,
settings.cfg persistence across a restart, a background file from <assets>/bg that shows through, the menu entries, and tools/make_bg.py."""
import os
import shutil
import subprocess
import sys
import time

import numpy as np
import pytest
from PIL import Image

from hantek import KEY_INDEX as K
from test_otd_keys2 import press as _press
from test_otd_host import ASSETS, OTD_DIR, ROOT, Client, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_ui import count, wait_for, save_png

sys.path.insert(0, str(ROOT / "tools"))
import make_bg  # noqa: E402


def w565(r, g, b):
    return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)


# (CH1, CH2, M, TRIG, RUN) of docs/ui/themes.md
SCHEMES = {
    0: dict(name="Classic", ch1=w565(0xFF, 0xD4, 0x3B), ch2=w565(0x22, 0xD3, 0xEE), trig=w565(0xFF, 0x8A, 0x3D), run=w565(0x22, 0xC5, 0x5E)),
    1: dict(name="Panel", ch1=w565(0x3D, 0xDC, 0x5C), ch2=w565(0x3B, 0x8C, 0xFF), trig=w565(0xFF, 0x8A, 0x3D), run=w565(0xA3, 0xE6, 0x35)),
    2: dict(name="High contrast", ch1=w565(0xFF, 0xFF, 0x00), ch2=w565(0x00, 0xFF, 0xFF), trig=w565(0xFF, 0x80, 0x00), run=w565(0x00, 0xFF, 0x40)),
    3: dict(name="Colour-blind safe", ch1=w565(0xE6, 0x9F, 0x00), ch2=w565(0x56, 0xB4, 0xE9), trig=w565(0xF0, 0xE4, 0x42), run=w565(0x00, 0xC0, 0x8B)),
}
GRID = (slice(40, 430), (20, 650))
# pixels that are solid chrome in every scheme: the badge of CH1 / CH2, the trigger badge, the RUN pill, the colour bars of cards 1 and 4 (the position marker at the top of the grid is covered by overlay labels)
PROBES = dict(ch1=[(453, 10), (440 + 13, 10), (36 + 8 + 20, 671)], ch2=[(453, 166), (34 + 3 * 74 + 8 + 20, 671)], trig=[(453, 516), (449 + 4, 520)], run=[(16, 11)])


@pytest.fixture
def spawn(binary, tmp_path):
    procs = []

    def _spawn(settings="", bgs=None, args=("-t", "14", "-1", "sine", "-2", "square"), d=None, keep_settings=False):
        d = d or tmp_path / f"t{len(procs)}"
        assets = d / "assets"
        if not assets.exists():
            assets.mkdir(parents=True)
            for n in ("bg.raw", "font.bin"):
                shutil.copy(ASSETS / n, assets / n)
        for name, blob in (bgs or {}).items():
            (assets / "bg").mkdir(exist_ok=True)
            (assets / "bg" / f"{name}.raw").write_bytes(blob)
        if settings:
            (d / "settings.cfg").write_text(settings)
        env = dict(os.environ, OTD_SETTINGS_MS="20")
        p = subprocess.Popen([str(binary), "-a", str(assets), "-l", "otd.sock", *args], cwd=d, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        c = Client(d / "otd.sock")
        procs.append((p, c))
        time.sleep(0.9)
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


def press(c, name):
    """a panel key; the menu reads the key register once per UI tick (100 ms), so every press gets its own tick"""
    _press(c, name)
    time.sleep(0.3)


def cfg(d):
    try:
        return (d / "settings.cfg").read_text().split()
    except OSError:
        return []


def shot(c):
    return np.asarray(c.screenshot()).astype(int)


def stop(c):
    try:
        c.request(0x43, 0x7e)
    except Exception:
        pass


@pytest.mark.parametrize("sch", sorted(SCHEMES))
def test_every_scheme_colours_traces_and_chrome(spawn, sch):
    c, _ = spawn(f"scheme={sch}\n")
    fb = shot(c)
    s = SCHEMES[sch]
    assert count(fb, s["ch1"], *GRID) > 150, "CH1 trace in the scheme colour"
    assert count(fb, s["ch2"], *GRID) > 100, "CH2 trace in the scheme colour"
    for key, pts in PROBES.items():
        for y, x in pts:
            assert fb[y, x] == s[key], f"{s['name']}: {key} chrome at {x},{y}: {fb[y, x]:04x} != {s[key]:04x}"
    save_png(fb, f"scheme_{sch}")


def test_schemes_differ_in_pixels(spawn):
    seen = []
    for sch in range(4):
        c, _ = spawn(f"scheme={sch}\n")
        seen.append(shot(c))
        stop(c)
    for i in range(4):
        for j in range(i + 1, 4):
            assert (seen[i][34:478] != seen[j][34:478]).mean() > 0.01, (i, j)
    # the background structure (dark panels) is the same everywhere
    assert (seen[0][36:60, 100:300] == seen[1][36:60, 100:300]).mean() > 0.9


def test_classic_is_the_default_and_equals_the_baked_chrome(spawn):
    c, _ = spawn()
    fb = shot(c)
    bg = np.frombuffer((ASSETS / "bg.raw").read_bytes(), "<u2").reshape(480, 800)
    for key, pts in PROBES.items():
        for y, x in pts:
            assert fb[y, x] == bg[y, x] == SCHEMES[0][key], key


def test_scheme_persists_across_a_restart(spawn):
    c, d = spawn("scheme=2\n")
    time.sleep(0.4)
    c.ui_key(K["MENU-UTILITY"])                                       # change something else so that the file is written again
    c.ui_key(K["FN-0"])
    assert wait_for(lambda: "scheme=2" in cfg(d), timeout=5), cfg(d)
    stop(c)
    time.sleep(0.6)
    c2, _ = spawn(d=d)
    fb = shot(c2)
    assert fb[453, 10] == SCHEMES[2]["ch1"] and count(fb, SCHEMES[2]["ch1"], *GRID) > 150


def test_menu_entries_switch_scheme_and_background_and_are_saved(spawn):
    bgs = {"aa": custom_bg((200, 20, 20))}
    c, d = spawn(bgs=bgs, args=("-t", "14"))
    c.ui_key(K["MENU-UTILITY"])
    assert c.status()["menu_page"] == 4
    base = shot(c)
    for _ in range(2): press(c, "FN-6")                               # 18 entries on 5 rows (the pairing entries 16 and 17 are on this page): 5 + 5 + 5 + 3, the third column holds the entries 10..14 (F6 = next column)
    time.sleep(0.3)
    press(c, "FN-3")                                                 # row 3 of that column: entry 12, COLOUR SCHEME: Classic -> Panel
    assert wait_for(lambda: "scheme=1" in cfg(d), timeout=5), \
        (d / "settings.cfg").exists()
    time.sleep(0.4)
    press(c, "FN-4")                                                 # entry 13, BACKGROUND: Default -> the file "aa"
    assert wait_for(lambda: "bg=aa" in cfg(d), timeout=5), cfg(d)
    press(c, "FN-4")                                                 # BACKGROUND again: wraps to the default (no line in the file)
    assert wait_for(lambda: "bg=aa" not in cfg(d), timeout=5)
    press(c, "FN-4")                                                 # and round again
    assert wait_for(lambda: "bg=aa" in cfg(d), timeout=5)
    press(c, "FN-0")                                                 # menu off
    time.sleep(0.6)
    fb = shot(c)
    assert fb[453, 10] == SCHEMES[1]["ch1"]
    assert (fb[60:300, 100:600] == w565(200, 20, 20)).mean() > 0.4, "the background switched at once"
    assert (fb != base).any()


def custom_bg(color_grid=(200, 20, 20)):
    """a chrome-conform test background: the standard one with the grid area painted in one clearly different colour"""
    bg = np.frombuffer((ASSETS / "bg.raw").read_bytes(), "<u2").reshape(480, 800).copy()
    plain = bg == w565(0x0B, 0x0F, 0x16)
    bg[plain] = w565(*color_grid)
    return bg.astype("<u2").tobytes()


def test_background_file_shows_through_and_chrome_stays(spawn):
    red = w565(200, 20, 20)
    c, d = spawn("bg=mine\n", bgs={"mine": custom_bg()}, args=("-t", "14"))      # no signal sources: plain grid
    fb = shot(c)
    sel = fb[40:430, 20:650]
    assert (sel == red).mean() > 0.5, "the custom grid background is on the screen"
    assert fb[440 + 13, 10] == SCHEMES[0]["ch1"]                    # chrome of the standard background untouched
    save_png(fb, "custom_bg")
    stop(c)


def test_background_follows_the_scheme_and_missing_file_falls_back(spawn):
    c, d = spawn("scheme=1\nbg=mine\n", bgs={"mine": custom_bg()}, args=("-t", "14"))
    fb = shot(c)
    assert fb[453, 10] == SCHEMES[1]["ch1"] and (fb[60:300, 100:600] == w565(200, 20, 20)).mean() > 0.5
    stop(c)
    time.sleep(0.5)
    c2, _ = spawn("bg=gone\n", args=("-t", "14"))                   # a name without a file: the default
    fb2 = shot(c2)
    assert (fb2[60:300, 100:600] == w565(200, 20, 20)).mean() < 0.01


def test_wrong_sized_background_files_are_ignored(spawn):
    c, d = spawn("bg=bad\n", bgs={"bad": b"\x12\x34" * 1000}, args=("-t", "14"))
    fb = shot(c)
    assert fb[453, 10] == SCHEMES[0]["ch1"]
    assert (fb[60:300, 100:600] == w565(0x0B, 0x0F, 0x16)).mean() > 0.5


def test_right_cards_channel_choice(spawn):
    shots = {}
    for m in range(4):
        c, d = spawn(f"rcards={m}\nscheme=1\npmath=1\npmcd=0\n")
        time.sleep(0.5)
        shots[m] = shot(c)
        stop(c)
        time.sleep(0.4)
    bar = lambda fb, k: fb[34 + k * 74 + 8 + 20, 671]
    ch1, ch2 = SCHEMES[1]["ch1"], SCHEMES[1]["ch2"]
    assert [bar(shots[0], k) for k in range(6)] == [ch1] * 3 + [ch2] * 3
    assert [bar(shots[1], k) for k in range(6)] == [ch1] * 6
    assert [bar(shots[2], k) for k in range(6)] == [ch2] * 6
    math_col = w565(0xF4, 0x72, 0xB6)
    assert [bar(shots[3], k) for k in range(6)] == [math_col] * 6
    card = lambda fb, k: fb[34 + k * 74:34 + k * 74 + 71, 668:800]
    assert (card(shots[0], 4) != card(shots[1], 4)).any(), "the lower cards change with the choice"
    assert (card(shots[1], 3) != card(shots[2], 3)).any()


def test_right_cards_setting_roundtrip(spawn):
    c, d = spawn("rcards=2\n")
    c.ui_key(K["MENU-DISPLAY"])
    c.ui_key(K["FN-1"])
    assert wait_for(lambda: "rcards=2" in cfg(d), timeout=5)


# tools/make_bg.py

def test_make_bg_keeps_chrome_and_dims_the_picture(tmp_path):
    img = tmp_path / "bright.png"
    Image.fromarray(np.full((200, 300, 3), 255, np.uint8)).save(img)
    out = tmp_path / "bright.raw"
    assert make_bg.main([str(img), "-o", str(out), "--chrome", str(ASSETS / "bg.raw")]) == 0
    raw = np.frombuffer(out.read_bytes(), "<u2").reshape(480, 800)
    base = np.frombuffer((ASSETS / "bg.raw").read_bytes(), "<u2").reshape(480, 800)
    assert out.stat().st_size == 768000
    plain = base == w565(0x0B, 0x0F, 0x16)
    assert (raw[plain] != base[plain]).mean() > 0.99, "the plain grid area is replaced by the picture"
    chrome = ~plain & (base != w565(0x0A, 0x0D, 0x13))
    assert (raw[chrome] == base[chrome]).all(), "chrome pixels are kept"
    g = raw[plain].astype(int)
    lum = ((g >> 11) & 31) * 8 + ((g >> 5) & 63) * 4 + (g & 31) * 8
    assert lum.max() < 3 * 255 * 0.45, "a white picture is dimmed so that traces stay readable"


def test_make_bg_rejects_bad_input(tmp_path, capsys):
    assert make_bg.main([str(tmp_path / "nope.png")]) == 2
    (tmp_path / "bad.png").write_bytes(b"not a picture")
    assert make_bg.main([str(tmp_path / "bad.png"), "-o", str(tmp_path / "x.raw")]) == 2


def test_make_bg_output_runs_on_the_device_ui(spawn, tmp_path):
    img = tmp_path / "grad.png"
    a = np.zeros((480, 800, 3), np.uint8)
    a[..., 0] = np.linspace(0, 255, 800)[None, :]
    a[..., 2] = 255
    Image.fromarray(a).save(img)
    blob = make_bg.convert(img, ASSETS / "bg.raw", dim=0.6, blur=0)
    c, d = spawn("bg=grad\n", bgs={"grad": blob}, args=("-t", "14"))
    fb = shot(c)
    left, right = fb[100:140, 40:60].mean(), fb[100:140, 600:640].mean()
    assert left != right, "the gradient of the picture is visible in the grid"
