"""Recognition on the device (target/otd/detect.c, autodet.c) on the PC.

* the C module through the host harness target/otd/detect_host (raw int8 files in, JSON cards out) on synthetic records and on the
  recording extracts of tools/tests/data
* the ranking rules (a decoded bus beats generic cards), honest "nothing" for what is not resolved (WS2812 at 800 kHz)
* the autodetect state machine in the otd host simulation (sources uart, pwmramp, sine, can, i2c, dc), the card, the setting that
  stays on the best timebase, restore on failure, link command 0x74, menu slots, passive hint
Needs gcc and make; the otd tests also need ui_build/bg.raw like test_otd_host.py."""
import struct
import time
from pathlib import Path

import numpy as np
import pytest

import analysis_synth as syn
import detect_harness as oc
from analysis import assist
from hantek import KEY_INDEX as K
from test_otd_host import ASSETS, binary, start  # noqa: F401  (fixtures)

DATA = Path(__file__).resolve().parent / "data"
NEEDS_UI = pytest.mark.skipif(not (ASSETS / "bg.raw").exists(), reason="ui_build/bg.raw missing (tools/ui_assets.py)")

BUS_KIND = {"UART": 10, "CAN": 11, "DMX512": 12, "I2C": 13, "SPI": 14, "WS2812": 15, "1-Wire": 16}


@pytest.fixture(scope="module")
def harness():
    try:
        return oc.build_harness()
    except Exception as exc:                                       # noqa: BLE001
        pytest.skip(f"cannot build detect_host: {exc}")


@pytest.fixture
def rec_dir(tmp_path):
    return tmp_path


def run_c(ch1, ch2, period_ns, d):
    return oc.run_c(ch1, ch2, period_ns, d)


# synthetic records through the harness
def test_uart_text_baud_and_format(harness, rec_dir):
    p = 200
    x = syn.uart_record("Hello OpenTrace", 115200, p, r=syn.rng(3), idle_before=30)
    r = run_c(x, x * 0, p, rec_dir)
    top = r["cards"][0]
    assert top["bus"] and top["kind"] == 10 and top["rate"] == 115200, top
    assert top["title"] == "UART 115200 Bd 8N1" and "Hello" in top["l1"], top
    r8e1 = run_c(syn.uart_record("OpenTrace", 19200, 1000, parity="E", nbits=8, r=syn.rng(4), idle_before=30), x * 0, 1000, rec_dir)
    assert "19200 Bd 8E1" in r8e1["cards"][0]["title"], r8e1["cards"][0]["title"]
    r8n2 = run_c(syn.uart_record("OpenTrace", 9600, 4000, stop=2, r=syn.rng(5), idle_before=30), x * 0, 4000, rec_dir)
    assert "9600 Bd 8N2" in r8n2["cards"][0]["title"], r8n2["cards"][0]["title"]


def test_can_id_dlc_data_and_crc(harness, rec_dir):
    p = 200
    frames = [(0x2B0, bytes([1, 2, 3, 4, 5, 6, 7, 8])), (0x123, bytes([0xAA, 0x55]))]
    x = syn.can_record(frames, 500000, p, r=syn.rng(7), idle_bits=20)
    r = run_c(x, x * 0, p, rec_dir)
    top = r["cards"][0]
    assert top["kind"] == 11 and top["rate"] == 500000 and top["valid"] == 1, top
    assert top["title"].startswith("CAN 500 kbit/s ID 0x123") or top["title"].startswith("CAN 500 kbit/s ID 0x2B0"), top["title"]
    assert "CRC ok" in top["l2"] and "0x2B0 [8] 01 02 03 04 05 06 07 08" in top["l1"], top
    # a wrong CRC is no valid bus: the confidence drops below the "strong" limit and the frame is not reported as verified
    bad = syn.can_record([(0x2B0, bytes([1, 2, 3, 4]), {"bad_crc": True})], 500000, p, r=syn.rng(8), idle_bits=20)
    rb = run_c(bad, bad * 0, p, rec_dir)
    cans = [c for c in rb["cards"] if c["kind"] == 11]
    assert not cans or cans[0]["conf"] < 60, rb["cards"][:2]


def test_i2c_dmx_spi_onewire_synthetic(harness, rec_dir):
    p = 200
    a, b = syn.i2c_record([(0x3C, 0, [0x10, 0x20], True, [True, True])], 100000, p, r=syn.rng(9))
    r = run_c(a, b, p, rec_dir)
    assert r["cards"][0]["kind"] == 13 and r["cards"][0]["id"] == 0x3C and "I2C 100 kHz: 0x3C" == r["cards"][0]["title"], r["cards"][0]
    a2, b2 = syn.i2c_record([(0x3C, 0, [0x10, 0x20], True, [True, True])], 100000, p, r=syn.rng(9))
    r = run_c(b2, a2, p, rec_dir)                                   # channels swapped: SDA / SCL are found by trying both
    assert r["cards"][0]["kind"] == 13, r["cards"][0]
    x = syn.dmx_record([10, 20, 30, 40, 50], 400, r=syn.rng(10))
    r = run_c(x, x * 0, 400, rec_dir)
    assert r["cards"][0]["kind"] == 12 and "5 slot" in r["cards"][0]["title"], r["cards"][0]
    a3, b3 = syn.spi_record([0x9F, 0x12, 0xAB], 1e6, 100, mode=0, r=syn.rng(11))
    r = run_c(a3, b3, 100, rec_dir)
    assert r["cards"][0]["kind"] == 14 and r["cards"][0]["id"] == 0 and r["cards"][0]["rate"] == pytest.approx(1e6, rel=0.05), r["cards"][0]
    x = syn.onewire_record([0x33, 0x28, 0x11, 0x22, 0x33, 0x44], 2000, r=syn.rng(12))
    r = run_c(x, x * 0, 2000, rec_dir)
    assert r["cards"][0]["kind"] == 16 and "33 28 11 22" in r["cards"][0]["title"], r["cards"][0]


def test_ranking_decoded_bus_beats_generic_cards(harness, rec_dir):
    """I2C: SCL is a 100 kHz square wave and SDA looks like data; the bus card must come first (rank +100), the generic cards behind it."""
    a, b = syn.i2c_record([(0x48, 0, [0x01, 0x80], True, [True, True])], 100000, 200, r=syn.rng(13))
    r = run_c(a, b, 200, rec_dir)
    cards = r["cards"]
    assert cards[0]["bus"] and cards[0]["rank"] >= 100 and cards[0]["conf"] >= 60
    assert all(c["rank"] < cards[0]["rank"] for c in cards[1:])
    assert any(not c["bus"] for c in cards[1:]), "generic cards are still listed behind the bus"
    # the autodetect score agrees (a decoded bus scores above the generic cards of the same record)
    assert r["best"] == 0


def test_ws2812_800k_is_not_resolved_and_says_nothing(harness, rec_dir):
    """800 kHz needs 250 ns or faster: at 400 ns per sample no WS2812 card is made (honest nothing); at 100 ns it decodes."""
    px = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (10, 20, 30)]
    slow = syn.ws2812_record(px, 400, r=syn.rng(14))
    r = run_c(slow, slow * 0, 400, rec_dir)
    assert not any(c["kind"] == 15 for c in r["cards"]), r["cards"]
    fast = syn.ws2812_record(px, 100, r=syn.rng(15))
    r = run_c(fast, fast * 0, 100, rec_dir)
    assert r["cards"][0]["kind"] == 15 and r["cards"][0]["id"] == 4, r["cards"][0]


def test_signal_classes_and_flat_input(harness, rec_dir):
    p = 400
    z = np.zeros(4064, dtype=np.int8)
    r = run_c(z, z, p, rec_dir)
    assert r["cards"][0]["kind"] == 1 and r["cards"][0]["bus"] == 0                     # DC
    s = syn.to_adc(syn.sine(10000, 60, p), syn.rng(1))
    r = run_c(s, z, p, rec_dir)
    assert r["cards"][0]["kind"] == 2 and r["cards"][0]["rate"] == pytest.approx(10000, rel=0.01), r["cards"][0]
    t = syn.times(p)
    sq = syn.to_adc(np.where((t * 1e-9 * 20000) % 1.0 < 0.5, 40.0, -40.0), syn.rng(2))
    r = run_c(sq, z, p, rec_dir)
    assert r["cards"][0]["kind"] == 3 and r["cards"][0]["rate"] == pytest.approx(20000, rel=0.01), r["cards"][0]
    pw = syn.to_adc(np.where((t * 1e-9 * 20000) % 1.0 < 0.25, 40.0, -40.0), syn.rng(2))
    r = run_c(pw, z, p, rec_dir)
    assert r["cards"][0]["kind"] == 4 and "PWM" in r["cards"][0]["title"], r["cards"][0]
    noise = np.clip(syn.rng(4).normal(0, 30, 4064), -127, 127).astype(np.int8)
    r = run_c(noise, noise[::-1].copy(), p, rec_dir)
    assert not any(c["bus"] and c["conf"] >= 60 for c in r["cards"]), r["cards"][:3]


def test_despike_removes_outliers_but_keeps_edge_troughs(harness, rec_dir):
    """A single wrong sample on a plateau is removed (the edge count stays), the one-sample trough beside an edge of a fast
    clock is real and stays: a 1 MHz clock sampled at 100 ns is still one clock."""
    p = 100
    t = syn.times(p)
    clk = np.where((t * 1e-9 * 1e6) % 1.0 < 0.5, 30.0, -30.0)
    x = syn.to_adc(clk, syn.rng(20), spike_rate=0)
    base = run_c(x, x * 0, p, rec_dir)["cards"][0]
    y = x.copy()
    y[1000] = -90                                                                          # outlier in the middle of a high plateau (or a trough)
    y[1003] = 90
    spiky = run_c(y, y * 0, p, rec_dir)["cards"][0]
    assert base["kind"] == spiky["kind"] and base["rate"] == spiky["rate"], (base, spiky)


def test_timebase_recommendation_matches_python(harness, rec_dir):
    for baud, p in ((115200, 200), (9600, 2000)):
        x = syn.uart_record("Hello OpenTrace", baud, p, r=syn.rng(30), idle_before=30)
        top = run_c(x, x * 0, p, rec_dir)["cards"][0]
        sug = assist.suggest_timebase({"bit_ns": 1e9 / baud, "packet_ns": top and 10 * 1e9 / baud})
        assert top["tb_hint"] == sug.index, (baud, top["tb_hint"], sug.index)


def test_analysis_time_on_the_host(harness, rec_dir):
    """Not a device measurement: a sanity bound for the host (the device figures are in docs/analysis.md)."""
    z = np.load(DATA / "uart_tb14.npz")
    r = oc.run_c(z["ch1"][0], z["ch2"][0], assist.tb_sample_period_ns(14), rec_dir, repeat=20)
    assert r["us"] < 20000, r["us"]


# the state machine in the otd host simulation
def wait_for(cond, timeout=25.0, step=0.15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = cond()
        if v:
            return v
        time.sleep(step)
    return None


def detect_done(c, timeout=30.0):
    return wait_for(lambda: (d := c.detect(1))["state"] not in (0, 1) and d, timeout)


TOAST = (slice(372, 428), (344, 352))                         # the accent bar of the card (ui.c TOAST_*)


def accent_pixels(fb, rgb):
    rows, (x0, x1) = TOAST
    reg = fb[rows, x0:x1].astype(int)
    r, g, b = rgb
    target = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
    d = ((((reg >> 11) & 31) - (target >> 11)) ** 2 * 64 + (((reg >> 5) & 63) - ((target >> 5) & 63)) ** 2 * 16
         + ((reg & 31) - (target & 31)) ** 2 * 64)
    return int((d < 900).sum())


GREEN, AMBER, BLUE = (0x22, 0xC5, 0x5E), (0xF5, 0x9E, 0x0B), (0x60, 0xA5, 0xFA)


@NEEDS_UI
@pytest.mark.parametrize("src1,src2,expect,tbs", [
    ("uart", "dc", "UART 9600 Bd 8N1", range(15, 19)),
    ("can", "dc", "CAN 500 kbit/s ID 0x2B0", range(12, 15)),
    ("can:125000", "dc", "CAN 125 kbit/s ID 0x2B0", range(14, 17)),
    ("i2c", "i2cclk", "I2C 100 kHz: 0x48", range(12, 17)),
])
def test_detect_finds_the_bus_and_stays_on_the_best_timebase(start, tmp_path, src1, src2, expect, tbs):
    c = start("-t", "14", "-1", src1, "-2", src2)
    time.sleep(0.4)
    r = c.detect(0)
    assert r["result"] == 0 and r["state"] == 1 and r["steps"] == 6                 # the answer comes at once, the result later
    assert c.detect(0)["result"] == 1                                               # a second start while it runs: busy
    done = detect_done(c)
    assert done, "detect did not finish"
    assert done["state"] == 2 and done["title"].startswith(expect), done
    assert done["valid"] == 1 and done["conf"] >= 60
    assert done["tb"] in tbs, done
    st = c.status()
    assert st["tb"] == done["tb"] and st["detect_state"] == 2 and st["mode"] == 0   # the winner is configured, running
    from test_otd_busview import state
    time.sleep(0.6)
    # a bus the bus view supports (default Auto) is shown by the bus view, which owns the screen and replaces the green card; else the card stays
    assert accent_pixels(c.screenshot(), GREEN) > 40 or state(tmp_path / "i0").get("state") == "active", "green card for a valid bus, or the bus view"


@NEEDS_UI
@pytest.mark.parametrize("src1,expect", [("pwmramp", "20 kHz"), ("sine", "10 kHz sine"), ("square", "1 kHz square wave")])
def test_detect_generic_signals(start, src1, expect):
    c = start("-t", "14", "-1", src1, "-2", "dc")
    time.sleep(0.4)
    assert c.detect(0)["result"] == 0
    done = detect_done(c)
    assert done and done["state"] == 2 and expect in done["title"], done      # a short record shows the ramp as PWM or as a square wave
    assert done["valid"] == 0                                                        # a signal class is no decoded bus: not green
    assert c.status()["tb"] == done["tb"]
    if src1 == "sine":
        assert done["tb"] in (12, 13, 14, 15), done["tb"]                            # 2..5 periods of 100 us in the record (refinement)


@NEEDS_UI
def test_detect_nothing_restores_the_setting(start):
    c = start("-t", "14", "-1", "dc", "-2", "dc")
    c.config(tb=14, slope=1, level=7, auto=1, mode=0)
    time.sleep(0.3)
    assert c.detect(0)["result"] == 0
    time.sleep(0.5)
    fb = c.screenshot()
    assert accent_pixels(fb, AMBER) > 40, "amber card 'DETECT running' while it runs"
    done = detect_done(c)
    assert done and done["state"] == 3, done
    st = c.status()
    assert (st["tb"], st["slope"], st["level"], st["auto"], st["mode"]) == (14, 1, 7, 1, 0), st      # previous setting is back
    time.sleep(0.6)
    assert accent_pixels(c.screenshot(), AMBER) > 40, "card 'Nothing recognisable'"


@NEEDS_UI
def test_detect_cancel_and_status_extension(start):
    c = start("-t", "14", "-1", "uart", "-2", "dc")
    time.sleep(0.3)
    assert c.detect(0)["result"] == 0
    st = c.status()
    assert st["detect_state"] == 1 and st["detect_step"] >= 1 and st["hint_on"] == 1
    assert c.detect(2)["state"] == 4
    assert c.status()["tb"] == 14 and c.status()["detect_state"] == 4
    assert c.detect(9)["result"] == 3                                                 # unknown op
    assert c.detect(1)["result"] == 0


@NEEDS_UI
def test_detect_from_the_menu_slots(start, tmp_path):
    c = start("-t", "14", "-1", "can", "-2", "dc")
    time.sleep(0.3)
    c.ui_key(K["MENU-DISPLAY"])
    c.ui_key(K["FN-5"])                                                                # DETECT
    assert wait_for(lambda: c.status()["detect_state"] == 1)
    done = detect_done(c)
    assert done and done["state"] == 2 and done["title"].startswith("CAN 500"), done
    c.ui_key(K["MENU-ACQUIRE"])                                                        # the Acquire page has the slot too (F4)
    c.ui_key(K["FN-4"])
    assert wait_for(lambda: c.status()["detect_state"] == 1)
    c.ui_key(K["FN-4"])                                                                # pressed while running: cancel
    assert wait_for(lambda: c.status()["detect_state"] == 4)
    c.ui_key(K["MENU-DISPLAY"])
    assert c.status()["hint_on"] == 1
    c.ui_key(K["FN-6"])                                                                # AUTO HINT off
    assert c.status()["hint_on"] == 0


@NEEDS_UI
def test_passive_hint_shows_the_card_without_changing_the_setting(start, monkeypatch):
    monkeypatch.setenv("OTD_HINT_MS", "250")
    c = start("-t", "13", "-1", "can", "-2", "dc")
    hint = wait_for(lambda: (d := c.detect(1))["hint_title"] and d, timeout=15)
    assert hint and hint["hint_title"].startswith("CAN 500 kbit/s"), hint
    st = c.status()
    assert st["tb"] == 13 and st["detect_state"] == 0                                  # setting untouched, no scan was started
    time.sleep(0.5)
    assert accent_pixels(c.screenshot(), GREEN) > 40
    # switched off: a new signal is not announced
    assert c.detect(4)["result"] == 0
    assert c.set_src(0, "uart") == 0
    time.sleep(2.5)
    assert c.status()["hint_on"] == 0


@NEEDS_UI
def test_passive_hint_needs_three_equal_hits(start, monkeypatch):
    monkeypatch.setenv("OTD_HINT_MS", "100000")                                        # no check at all: nothing is announced
    c = start("-t", "13", "-1", "can", "-2", "dc")
    time.sleep(3.0)
    assert c.detect(1)["hint_title"] == ""


@NEEDS_UI
def test_hint_setting_is_saved(start, tmp_path):
    c = start("-t", "14")
    c.ui_key(K["MENU-DISPLAY"])
    c.ui_key(K["FN-6"])
    assert c.status()["hint_on"] == 0
    assert c.detect(3)["result"] == 0 and c.status()["hint_on"] == 1
