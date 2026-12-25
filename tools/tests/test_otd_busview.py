"""Bus view (target/otd/busview.c, busdec.c, busview_ui.inc; docs/bus_view.md).

* the decoders through the host harness busview_host (raw int8 record in, JSON events out): every bus of the synthetic generators of
  analysis_synth against the data that went in, error flags, the curve rebuilt from the events against the record
* the mode logic and the keys in the otd host simulation (source file:<raw>:<period>): candidate -> sure -> active, V0 step / leave, V0 click = knob
  menu with the ZOOM entry, the memory of a closed signal, the menu page Bus, the screen (the view covers the plot, draws only when something changed)
* the stream over many records (busstream_host: windows cut out of long synthetic signals with a read-out delay, gaps and overlaps): joins, gap markers,
  open messages, DMX universe (tail numbering, placement by content, a whole 512 slot frame), reconstruction of the text / frames against the generator
* the layout Timeline (curve dimmed in the background, data over it, zoom to the bits) and the cost report (link command 0x6e op 10)
* the decoded views (layout 2): the CAN node table (counts, period, stable / varying bytes, diff against the frame before, gaps, bad frames), the WS2812 frame over many
  records (byte orders, 3 / 4 bytes, head / tail / length) and its matrix, the DMX grid and the UART text, checked in the pixels of the screenshot
Needs gcc and make; the simulation tests also need ui_build/bg.raw (tools/ui_assets.py)."""
import json
import struct
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest

import analysis_synth as syn
from hantek import KEY_INDEX as K
from test_otd_host import ASSETS, OTD_DIR, binary, pytestmark  # noqa: F401  (fixtures)
from test_otd_keys2 import CODES
from test_otd_ui import spawn, wait_for  # noqa: F401  (spawn fixture)

# event kinds / flags (busview.h)
EK = dict(BYTE=1, START=2, RSTART=3, ADDR=4, DATA=5, STOP=6, SPI=7, CAN_ID=8, CAN_CTRL=9, CAN_DATA=10, CAN_CRC=11, CAN_ACK=12, CAN_EOF=13,
          CAN_ERR=14, OW_RESET=15, OW_ROM=16, OW_BYTE=17, DMX_BREAK=18, DMX_SLOT=19, WS_PIX=20)
FL_ERR, FL_PAR, FL_FRM, FL_NACK, FL_READ, FL_EXT, FL_RTR = 1, 2, 4, 8, 16, 32, 64
PG_CAR, PG_BUS = 22, 23


@pytest.fixture(scope="module")
def harness():
    r = subprocess.run(["make", "-C", str(OTD_DIR), "busview_host"], capture_output=True, text=True)
    if r.returncode:
        pytest.skip("cannot build busview_host: " + r.stderr[-300:])
    return OTD_DIR / "busview_host"


@pytest.fixture
def decode(harness, tmp_path):
    def run(ch1, ch2, period_ns, kind=0):
        p1 = tmp_path / "a.raw"
        np.asarray(ch1, dtype=np.int8).tofile(p1)
        args = [str(harness), str(int(period_ns)), str(p1)]
        if ch2 is not None:
            p2 = tmp_path / "b.raw"
            np.asarray(ch2, dtype=np.int8).tofile(p2)
            args.append(str(p2))
        else:
            args.append("-")
        args.append(str(kind))
        j = json.loads(subprocess.run(args, capture_output=True, text=True, check=True).stdout)
        j["events"] = [dict(zip(("kind", "s", "e", "v", "flags", "msg", "idx", "lane", "nb"), e)) for e in j.pop("ev", [])]
        return j
    return run


def recon_error(j, lane=None):
    """worst share of samples where the rebuilt curve differs from the record (edge zones excluded)"""
    return max(m / t for (m, t) in j["recon"] if t) if lane is None else j["recon"][lane][0] / j["recon"][lane][1]


def of(j, kind):
    return [e for e in j["events"] if e["kind"] == EK[kind]]


# UART
@pytest.mark.parametrize("text,baud,period,kw", [
    ("Hello, bus!", 115200, 2000, {}),
    ("OTD:42\r\n", 9600, 20000, dict(parity="E")),
    ("odd", 19200, 4000, dict(parity="O")),
    ("7bit", 57600, 1000, dict(nbits=7, parity="E")),
    ("RS232 style", 9600, 20000, dict(invert=True)),
    ("two stop", 38400, 2000, dict(stop=2)),
])
def test_uart_bytes_and_cells(decode, text, baud, period, kw):
    j = decode(syn.uart_record(text, baud, period, **kw), None, period)
    assert j["bus"] == 10 and j["ok"], j["card"]
    got = bytes(e["v"] for e in of(j, "BYTE"))
    mask = 0x7F if kw.get("nbits") == 7 else 0xFF
    assert got == bytes(b & mask for b in text.encode()), (got, text)
    assert j["nerr"] == 0
    nb = kw.get("nbits", 8) + 1 + (1 if kw.get("parity") else 0) + kw.get("stop", 1)
    assert all(e["nb"] == nb for e in of(j, "BYTE"))          # start + data + parity + stop cells
    assert recon_error(j) < 0.03, j["recon"]
    assert j["us"] < 3000


def test_uart_parity_error_is_flagged(decode):
    data = list(b"ABCDEFGHIJKLMN")
    bits = syn.uart_bits(data, 8, "E", 1, 20, 40)
    bits[20 + 11 * 2 + 9] ^= 1                                   # parity bit of the third byte
    tg, _ = syn.nrz_toggles(bits, 1e9 / 9600, 0.0, 1)
    v = syn.toggles_render(True, tg, -45, 45, 20000, 0.0)
    j = decode(syn.to_adc(v, syn.rng(), 0.8), None, 20000)
    ev = of(j, "BYTE")
    assert [e["v"] for e in ev] == data
    assert [bool(e["flags"] & FL_PAR) for e in ev] == [i == 2 for i in range(len(data))]
    assert j["nerr"] == 1


# CAN
def test_can_frames_fields_and_stuffing(decode):
    frames = [(0x2B0, [1, 2, 3, 4, 5, 6, 7, 8]), (0x123, [0xDE, 0xAD]), (0x7FF, [])]
    j = decode(syn.can_record(frames, 500000, 400), None, 400)
    assert j["bus"] == 11 and j["ok"] and j["nerr"] == 0
    assert [e["v"] for e in of(j, "CAN_ID")] == [0x2B0, 0x123, 0x7FF]
    assert [e["v"] for e in of(j, "CAN_CTRL")] == [8, 2, 0]
    data = [e["v"] for e in of(j, "CAN_DATA")]
    assert data == [1, 2, 3, 4, 5, 6, 7, 8, 0xDE, 0xAD]
    assert all(not e["flags"] & FL_ERR for e in of(j, "CAN_CRC")) and all(not e["flags"] & FL_NACK for e in of(j, "CAN_ACK"))
    assert recon_error(j) < 0.03


def test_can_extended_remote_badcrc_noack(decode):
    frames = [(0x1ABCDEF, [9, 8], {"ext": True}), (0x55, [], {"rtr": True}), (0x77, [1], {"bad_crc": True}), (0x78, [2], {"ack": False})]
    j = decode(syn.can_record(frames, 125000, 1000), None, 1000)
    ids = of(j, "CAN_ID")
    assert [e["v"] for e in ids] == [0x1ABCDEF, 0x55, 0x77, 0x78]
    assert ids[0]["flags"] & FL_EXT and ids[1]["flags"] & FL_RTR
    crc = of(j, "CAN_CRC")
    assert [bool(e["flags"] & FL_ERR) for e in crc] == [False, False, True, False]
    assert [bool(e["flags"] & FL_NACK) for e in of(j, "CAN_ACK")] == [False, False, False, True]
    assert j["nerr"] == 1                                          # only the CRC is an error, a missing ACK is a flag of the ACK slot
    assert recon_error(j) < 0.03


def test_can_differential_pair(decode):
    h, l = syn.can_record([(0x100, [1, 2, 3])], 250000, 800, differential=True)
    j = decode(h, l, 800)
    assert j["bus"] == 11 and [e["v"] for e in of(j, "CAN_ID")] == [0x100]


# I2C / SPI / 1-Wire / DMX / WS2812
def test_i2c_transactions(decode):
    tx = [(0x48, 0, [0x5A, 0x3C], 1, [1, 1]), (0x50, 1, [0x11], 1, [0]), (0x3C, 0, [0xAA], 0, [])]
    a, b = syn.i2c_record(tx, 100000, 1000)
    j = decode(a, b, 1000)
    assert j["bus"] == 13
    ev = j["events"]
    assert [e["v"] for e in of(j, "ADDR")] == [0x48, 0x50, 0x3C]
    assert [bool(e["flags"] & FL_READ) for e in of(j, "ADDR")] == [False, True, False]
    assert [bool(e["flags"] & FL_NACK) for e in of(j, "ADDR")] == [False, False, True]
    assert [e["v"] for e in of(j, "DATA")] == [0x5A, 0x3C, 0x11]       # a NACKed address ends the transaction (the generator sends no data)
    assert [bool(e["flags"] & FL_NACK) for e in of(j, "DATA")] == [False, False, True]   # the master NACKs the last byte it reads
    assert len(of(j, "START")) == 3 and len(of(j, "STOP")) == 3
    assert all(e["nb"] == 9 for e in ev if e["kind"] in (EK["ADDR"], EK["DATA"]))
    assert recon_error(j) < 0.03


def test_i2c_channels_swapped(decode):
    a, b = syn.i2c_record([(0x48, 0, [0x5A], 1, [1])], 100000, 1000)
    j = decode(b, a, 1000)                                         # SCL on CH1, SDA on CH2
    assert [e["v"] for e in of(j, "ADDR")] == [0x48] and [e["v"] for e in of(j, "DATA")] == [0x5A]


@pytest.mark.parametrize("mode", [0, 1, 2, 3])
def test_spi_modes(decode, mode):
    words = [0x9F, 0x12, 0xA5, 0x00]
    clk, dat = syn.spi_record(words, 1000000, 200, mode=mode)
    j = decode(clk, dat, 200)
    assert j["bus"] == 14, j["card"]
    assert [e["v"] for e in of(j, "SPI")] == words
    assert len({e["msg"] for e in of(j, "SPI")}) == 4               # one burst per word (gap between them)
    assert recon_error(j) < 0.04, j["recon"]


def test_onewire_reset_presence_rom_command(decode):
    j = decode(syn.onewire_record([0x33, 0x01, 0x02, 0xFE], 2000), None, 2000)
    assert j["bus"] == 16
    r = of(j, "OW_RESET")[0]
    assert r["v"] >= 100 and not r["flags"] & FL_NACK             # presence pulse of about 120 us
    assert of(j, "OW_ROM")[0]["v"] == 0x33
    assert [e["v"] for e in of(j, "OW_BYTE")] == [1, 2, 0xFE]
    assert recon_error(j) < 0.03


def test_dmx_slots_stay_over_records(decode):
    slots = [(i * 37) % 256 for i in range(60)]
    j = decode(syn.dmx_record(slots, 1000, lead_idle_us=200), None, 1000)
    assert j["bus"] == 12
    assert of(j, "DMX_BREAK")[0]["v"] >= 90
    got = {e["idx"]: e["v"] for e in of(j, "DMX_SLOT")}
    assert got[0] == 0 and all(got[i + 1] == slots[i] for i in range(50)), got
    assert dict(map(tuple, j["dmx"]))[5] == slots[4]


def test_ws2812_pixels(decode):
    px = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (10, 20, 30)]
    j = decode(syn.ws2812_record(px, 50), None, 50)
    assert j["bus"] == 15
    cols = [e["v"] for e in of(j, "WS_PIX")]
    want = [(r << 16) | (g << 8) | b for r, g, b in px]
    assert cols == want[:len(cols)] and len(cols) >= 3
    assert all(e["nb"] == 24 for e in of(j, "WS_PIX"))


def test_nothing_decoded_for_a_sine(decode):
    j = decode(syn.sine(10000, 50, 400), None, 400)
    assert j.get("card") is None


def test_event_lists_are_ordered_and_bounded(decode):
    j = decode(syn.uart_record("x" * 150, 115200, 400), None, 400)
    ev = j["events"]
    assert len(ev) <= 400
    assert all(a["e"] <= b["s"] + 2 for a, b in zip(ev, ev[1:])), "events overlap"
    assert all(e["s"] < e["e"] for e in ev)


# device logic on the host
def sim(spawn, monkeypatch, name, tb, rec1, rec2=None, period=None, extra=()):
    monkeypatch.setenv("OTD_HINT_MS", "250")
    files = {"r1.raw": np.asarray(rec1, dtype=np.int8).tobytes(), "settings.cfg": "sound=2\n"}   # the buzzer is off by default; these tests listen to sound.log
    args = ["-t", str(tb), "-1", f"file:r1.raw:{period}"]
    if rec2 is not None:
        files["r2.raw"] = np.asarray(rec2, dtype=np.int8).tobytes()
        args += ["-2", f"file:r2.raw:{period}"]
    else:
        args += ["-2", "dc"]
    c, d = spawn(files=files, args=tuple(args) + tuple(extra))
    return c, d


def state(d):
    for _ in range(20):                                              # the file is rewritten in place: retry on a half written one
        try:
            t = (d / "busview.state").read_text().split()
        except FileNotFoundError:
            return {}
        if len(t) >= 12 and all("=" in x for x in t):
            return {k: v for k, v in (x.split("=") for x in t)}
        time.sleep(0.01)
    return {}


def press(c, name):
    c.request(0x43, 0x67, CODES[name].to_bytes(2, "little"))


def click(c):
    press(c, "FN-MZERO")
    time.sleep(0.05)
    c.request(0x43, 0x67, (CODES["FN-MZERO"] + 1).to_bytes(2, "little"))


SIM = {
    "uart": (lambda: (syn.uart_record("Hello, bus!", 115200, 2000), None), 16, 2000, 10),
    "can": (lambda: (syn.can_record([(0x2B0, list(range(8))), (0x123, [0xDE, 0xAD])], 500000, 400), None), 14, 400, 11),
    "i2c": (lambda: syn.i2c_record([(0x48, 0, [0x5A, 0x3C], 1, [1, 1])], 100000, 1000), 15, 1000, 13),
    "spi": (lambda: syn.spi_record([0x9F, 0x12, 0xA5, 0x00], 1000000, 200), 13, 200, 14),
    "onewire": (lambda: (syn.onewire_record([0x33, 1, 2], 2000), None), 16, 2000, 16),
    "dmx": (lambda: (syn.dmx_record([10, 20, 30, 255, 128, 7], 1000), None), 15, 1000, 12),
    "ws2812": (lambda: (syn.ws2812_record([(255, 0, 0), (0, 255, 0), (0, 0, 255)], 100), None), 12, 100, 15),
}


@pytest.mark.parametrize("name", list(SIM))
def test_every_bus_becomes_sure_and_the_view_opens(spawn, monkeypatch, name):
    gen, tb, period, kind = SIM[name]
    a, b = gen()
    c, d = sim(spawn, monkeypatch, name, tb, a, b, period)
    st = wait_for(lambda: (s := state(d)).get("state") == "active" and int(s.get("ev", 0)) >= 3 and int(s.get("nrec", 0)) >= 3 and s, timeout=25)     # a record that starts inside a pixel / byte holds fewer events: wait for a whole one
    assert st, state(d)
    assert int(st["bus"]) == kind
    assert int(st["cost"]) < 20000                                  # decode time of one record in us (host)


def test_view_covers_the_plot_and_stays_quiet_when_nothing_changes(spawn, monkeypatch):
    gen, tb, period, _ = SIM["can"]                                 # a record that does not move (stable trigger): no new picture
    a, b = gen()
    c, d = sim(spawn, monkeypatch, "dmx", tb, a, b, period)
    assert wait_for(lambda: state(d).get("state") == "active", timeout=20)
    time.sleep(0.8)
    g0 = int(state(d)["gen"])
    fb = c.screenshot()
    plot = fb[40:430, 20:650]
    assert (plot != plot[0, 0]).any()
    time.sleep(1.5)
    assert int(state(d)["gen"]) == g0, "the view redraws without a change"
    assert np.array_equal(fb[40:430, 20:650], c.screenshot()[40:430, 20:650])


def test_v0_steps_click_opens_the_knob_menu_and_hold_leaves(spawn, monkeypatch):
    gen, tb, period, _ = SIM["uart"]
    a, b = gen()
    c, d = sim(spawn, monkeypatch, "uart", tb, a, b, period)
    assert wait_for(lambda: state(d).get("state") == "active", timeout=20)
    c.ui_key(K["FN-MRIGHT"])                                         # turn: freezes the view on the shown record and selects its first event
    st = wait_for(lambda: (s := state(d)).get("frozen") == "1" and s.get("cur") != "-" and s)
    assert st and st["cur"] == "0" and st["zoom"] == "0"
    c.ui_key(K["FN-MRIGHT"]); c.ui_key(K["FN-MRIGHT"])
    assert wait_for(lambda: state(d).get("cur") == "2")
    c.ui_key(K["FN-MLEFT"])
    assert wait_for(lambda: state(d).get("cur") == "1")
    fb0 = c.screenshot()
    click(c)                                                         # the plan of the user: a click with no menu open opens the knob menu, here at ZOOM
    assert wait_for(lambda: c.status()["menu_page"] == PG_CAR)
    assert state(d)["state"] == "active"                             # the view stays next to the menu
    click(c)                                                         # select the entry: a click steps one octave (3), then V0 changes the value, one step per detent
    assert wait_for(lambda: state(d).get("zoom") == "3")
    for _ in range(14):
        c.ui_key(K["FN-MRIGHT"])
    assert wait_for(lambda: state(d).get("zoom") == "17")
    c.ui_key(K["FN-MLEFT"])
    assert wait_for(lambda: state(d).get("zoom") == "16")
    click(c)                                                         # back to the list
    for _ in range(4):                                               # DISPLAY: knob menu -> Display -> Bus -> closed
        if c.status()["menu_page"] == -1:
            break
        c.ui_key(K["MENU-DISPLAY"])
        time.sleep(0.15)
    assert wait_for(lambda: c.status()["menu_page"] == -1)
    fb1 = c.screenshot()
    assert not np.array_equal(fb0[40:430, 20:650], fb1[40:430, 20:650]), "the zoom changes the picture"
    press(c, "FN-MZERO")                                             # hold: leave and remember
    time.sleep(0.9)
    assert wait_for(lambda: state(d).get("state") == "off", timeout=5)
    assert state(d)["dis"] == "1"
    time.sleep(3.0)                                                  # the same signal does not open again
    assert state(d)["state"] == "off"
    assert c.status()["menu_page"] == -1


def test_turning_past_the_newest_item_returns_to_live(spawn, monkeypatch):
    gen, tb, period, _ = SIM["uart"]
    a, b = gen()
    c, d = sim(spawn, monkeypatch, "uart", tb, a, b, period)
    assert wait_for(lambda: state(d).get("state") == "active", timeout=20)
    c.ui_key(K["FN-MLEFT"])                                          # the last item of the stream (the stream goes on while the view is held)
    assert wait_for(lambda: state(d).get("frozen") == "1" and state(d).get("scur", "-") != "-")
    n0 = int(state(d)["scur"])
    for _ in range(300):                                             # turning right walks to the newest item, one more turn: live again
        c.ui_key(K["FN-MRIGHT"])
        if state(d).get("frozen") == "0":
            break
    assert wait_for(lambda: state(d).get("frozen") == "0" and state(d).get("scur") == "-", timeout=5)
    assert n0 > 5


def test_the_page_bus_changes_the_view_and_forgets(spawn, monkeypatch):
    gen, tb, period, _ = SIM["uart"]
    a, b = gen()
    c, d = sim(spawn, monkeypatch, "uart", tb, a, b, period)
    assert wait_for(lambda: state(d).get("state") == "active", timeout=20)
    c.ui_key(K["MENU-DISPLAY"]); c.ui_key(K["MENU-DISPLAY"])         # DISPLAY twice: the page Bus (while the view is open: the page Bus; the F keys press the entries 0..7)
    assert wait_for(lambda: c.status()["menu_page"] == PG_BUS)
    g0 = int(state(d)["gen"])
    c.ui_key(K["FN-2"])                                              # entry 2: RADIX
    assert wait_for(lambda: int(state(d)["gen"]) > g0)
    assert state(d)["state"] == "active"                             # the menu is next to the view, not instead of it
    c.ui_key(K["FN-0"])                                              # entry 0: VIEW -> Off: the view closes (no memory: the user switched it off)
    assert wait_for(lambda: state(d).get("state") == "off", timeout=5) and state(d)["dis"] == "0"
    c.ui_key(K["FN-0"]); c.ui_key(K["FN-0"])                         # Offer, Auto again
    assert wait_for(lambda: state(d).get("state") == "active", timeout=20)
    c.ui_key(K["FN-1"])                                              # entry 1: NOW closes the view and remembers the signal
    assert wait_for(lambda: state(d).get("state") == "off" and state(d)["dis"] == "1", timeout=5)
    time.sleep(3)
    assert state(d)["state"] == "off"
    for _ in range(15):                                              # V0 walks to entry 14: FORGET, a click presses it
        c.ui_key(K["FN-MRIGHT"])
    click(c)
    assert wait_for(lambda: state(d).get("dis") == "0", timeout=5)
    assert wait_for(lambda: state(d).get("state") == "active", timeout=20)
    c.ui_key(K["MENU-DISPLAY"])                                      # closed again
    assert wait_for(lambda: c.status()["menu_page"] == -1)
    assert wait_for(lambda: "bvr=1" in (d / "settings.cfg").read_text(), timeout=15)    # settings are written (RADIX = Decimal)


def test_offer_mode_waits_for_a_click(spawn, monkeypatch):
    gen, tb, period, _ = SIM["can"]
    a, b = gen()
    c, d = sim(spawn, monkeypatch, "can", tb, a, b, period, extra=())
    assert wait_for(lambda: state(d).get("state") == "active", timeout=20)
    c.ui_key(K["MENU-DISPLAY"]); c.ui_key(K["MENU-DISPLAY"])
    c.ui_key(K["FN-0"])                                              # Off
    assert wait_for(lambda: state(d).get("state") == "off")
    c.ui_key(K["FN-0"])                                              # Offer
    assert wait_for(lambda: state(d).get("state") == "offer", timeout=20)
    time.sleep(1.5)
    assert state(d)["state"] == "offer"                              # it waits
    c.ui_key(K["MENU-DISPLAY"])                                      # menu closed
    click(c)                                                         # a click of V0 opens the view
    assert wait_for(lambda: state(d).get("state") == "active", timeout=5)


def test_signal_change_closes_the_view(spawn, monkeypatch):
    gen, tb, period, _ = SIM["can"]
    a, b = gen()
    c, d = sim(spawn, monkeypatch, "can", tb, a, b, period)
    assert wait_for(lambda: state(d).get("state") == "active", timeout=20)
    assert c.set_src(0, "sine:1000:50") == 0                          # the bus is gone
    assert wait_for(lambda: state(d).get("state") == "off", timeout=15)
    assert state(d)["dis"] == "0"                                      # not a choice of the user: no memory


def test_timebase_change_closes_the_view(spawn, monkeypatch):
    gen, tb, period, _ = SIM["can"]
    a, b = gen()
    c, d = sim(spawn, monkeypatch, "can", tb, a, b, period)
    assert wait_for(lambda: state(d).get("state") == "active", timeout=20)
    c.config(tb=tb + 1)
    assert wait_for(lambda: state(d).get("state") in ("off", "cand"), timeout=5)


# stream over records
READ_DELAY_MS = 12.0                                # the device stamps a record when it has read it: a constant delay after the capture


@pytest.fixture(scope="module")
def stream_host():
    r = subprocess.run(["make", "-C", str(OTD_DIR), "busstream_host"], capture_output=True, text=True)
    if r.returncode:
        pytest.skip("cannot build busstream_host: " + r.stderr[-300:])
    return OTD_DIR / "busstream_host"


@pytest.fixture
def stream(stream_host, tmp_path):
    def run(recs, period, kind=0, dlen=0, tol_ns=None, env=None):
        extra_env = env
        """recs: list of (ch1, ch2 or None, end_ms) -> the JSON of the stream after feeding them in order"""
        args = [str(stream_host), str(int(period)), str(kind), str(dlen)]
        for i, (a, b, end_ms) in enumerate(recs):
            fa = tmp_path / f"s{i}a.raw"
            np.asarray(a, dtype=np.int8).tofile(fa)
            f = str(fa)
            if b is not None:
                fb = tmp_path / f"s{i}b.raw"
                np.asarray(b, dtype=np.int8).tofile(fb)
                f += "+" + str(fb)
            args.append(f"{f}@{end_ms}")
        env = dict(__import__("os").environ)
        if tol_ns is not None:
            env["BS_TOL_NS"] = str(tol_ns)
        env.update(extra_env or {})
        j = json.loads(subprocess.run(args, capture_output=True, text=True, check=True, env=env).stdout)
        j["items"] = [dict(zip(("kind", "t", "dur", "v", "gmsg", "gap", "gap_us", "rec", "open"), i)) for i in j["items"]]
        j["dmx"] = {s: v for s, v, _ in j["dmx"]}
        j["ws"] = {i: v for i, v in j["ws"]}
        return j
    return run


def uart_long(text, baud):
    bits = [1] * 20
    for ch in text.encode():
        bits += [0] + [(ch >> i) & 1 for i in range(8)] + [1]
    tg, _ = syn.nrz_toggles(bits + [1] * 20, 1e9 / baud, 0.0, 1)
    return tg


def window(toggles, t0_ns, period, lo=-45, hi=45, seed=1):
    return syn.to_adc(syn.toggles_render(True, toggles, lo, hi, period, t0_ns), syn.rng(seed), 0.8)


LINES = "".join("line %03d ok;" % i for i in range(30))          # unique content: a repetition cannot fake an overlap
UART_TG = uart_long(LINES, 115200)
UP = 2000                                                        # 2 us per sample: a record is 8.128 ms
URL = 4064 * UP / 1e6


def uart_recs(starts_ms, seed0=1):
    return [(window(UART_TG, t * 1e6, UP, seed=seed0 + k), None, 1000.0 + t + URL + READ_DELAY_MS) for k, t in enumerate(starts_ms)]


def text_of(j):
    return "".join(chr(i["v"]) for i in j["items"] if i["kind"] == EK["BYTE"])


def test_stream_joins_overlapping_records_into_the_whole_text(stream):
    j = stream(uart_recs([0, 5, 10, 15, 20]), UP)                 # the records overlap by 3 ms: the stream is the text, once, in order
    s = text_of(j)
    assert j["recs"] == 5 and j["gaps"] == 0 and j["joins"] == 4
    assert LINES.startswith(s) and len(s) >= 320, s[-40:]         # the signal ends at 33.9 ms, the last record ends at 28 ms
    assert [i["t"] for i in j["items"]] == sorted(i["t"] for i in j["items"])
    d = np.diff([i["t"] for i in j["items"]])
    assert d.min() > 0 and abs(np.median(d) - 86800) < 2000       # one character = 10 bits at 115200: the times are continuous over the joins


def test_stream_marks_the_gap_between_records_and_invents_nothing(stream):
    j = stream(uart_recs([0, 12, 24]), UP)                        # 8.128 ms records, 3.87 ms unseen between them
    gaps = [i for i in j["items"] if i["gap"]]
    assert j["joins"] == 0 and len(gaps) == 2 and j["gaps"] == 2
    assert all(abs(g["gap_us"] / 1000 - (12 - URL)) < 0.4 for g in gaps), [g["gap_us"] for g in gaps]
    parts, cur = [], ""
    for i in j["items"]:
        if i["gap"]:
            parts.append(cur); cur = ""
        cur += chr(i["v"])
    parts.append(cur)
    assert len(parts) == 3 and all(p in LINES for p in parts)     # every part is a piece of the real text: nothing invented
    assert sum(len(p) for p in parts) < len(LINES)


def test_contiguous_records_without_overlap_are_not_glued_to_a_false_overlap(stream):
    j = stream(uart_recs([0, URL, 2 * URL]), UP)                  # the records touch: no overlap, the cut characters are lost and marked
    assert j["joins"] == 0 and j["gaps"] == 2


def test_a_record_that_comes_twice_is_dropped(stream):
    a = uart_recs([0])[0]
    j = stream([a, (a[0], None, a[2] + 30)], UP)
    assert j["dups"] == 1 and j["recs"] == 1 and j["gaps"] == 0


def test_a_repeating_message_does_not_fake_an_overlap(stream):
    t0 = 0.0
    recs = [(window(UART_TG, t0, UP, seed=k + 1), None, 1000.0 + URL + READ_DELAY_MS + 40 * k) for k in range(4)]    # the same text in every record, 40 ms apart
    j = stream(recs, UP)
    assert j["joins"] == 0 and j["gaps"] == 3 and j["recs"] == 4
    per = j["n"] // 4
    assert j["n"] == 4 * per and per > 80


def i2c_long(n, scl_hz=100000):
    tr = [(0x10 + i, 0, [0x40 + i, 0x80 + i], 1, [1, 1]) for i in range(n)]
    sda, scl = syn.i2c_toggles(tr, 1e9 / scl_hz, 20000.0)
    return tr, sda, scl


def i2c_window(sda, scl, t0, period, seed):
    a = syn.toggles_render(True, sda, 0, 60, period, t0, rise_ns=max(1.2 * period, 500.0))
    b = syn.toggles_render(True, scl, 0, 60, period, t0, rise_ns=max(1.2 * period, 500.0))
    r = syn.rng(seed)
    return syn.to_adc(a, r, 0.8), syn.to_adc(b, r, 0.8)


def test_i2c_message_cut_by_the_record_end_is_completed_by_the_next_record(stream):
    tr, sda, scl = i2c_long(24)                                   # 24 transactions of 0.31 ms: 7.5 ms
    period = 1000
    rl = 4064 * period / 1e6
    recs = []
    for k, t0 in enumerate([0.0, 3.0, 6.0]):                      # records of 4.06 ms every 3 ms: each transaction is seen whole at least once
        a, b = i2c_window(sda, scl, t0 * 1e6, period, k + 1)
        recs.append((a, b, 500.0 + t0 + rl + READ_DELAY_MS))
    j = stream(recs, period, kind=13)
    assert j["gaps"] == 0 and j["joins"] == 2, (j["gaps"], j["joins"])
    addr = [i["v"] for i in j["items"] if i["kind"] == EK["ADDR"]]
    assert addr == list(range(addr[0], addr[0] + len(addr))) and len(addr) >= 20      # every transaction once, in order
    data = [i["v"] for i in j["items"] if i["kind"] == EK["DATA"]]
    assert data[:6] == [0x40 + (addr[0] - 0x10), 0x80 + (addr[0] - 0x10), 0x41 + (addr[0] - 0x10), 0x81 + (addr[0] - 0x10), 0x42 + (addr[0] - 0x10), 0x82 + (addr[0] - 0x10)]
    kinds = [i["kind"] for i in j["items"]]
    assert kinds.count(EK["START"]) == kinds.count(EK["STOP"]) + (0 if j["open"] == 0 else 1)


def test_can_frames_over_records_are_joined_in_order(stream):
    frames = [(0x100 + i, [i, i + 1, i + 2]) for i in range(14)]
    period = 400
    bits = [1] * 30
    for ident, data in frames:
        bits += syn.can_frame_bits(ident, data)
    tg, _ = syn.nrz_toggles(bits + [1] * 20, 2000.0, 0.0, 1)       # 500 kbit/s
    rl = 4064 * period / 1e6
    recs = []
    for k, t0 in enumerate([0.0, 1.0, 2.0, 3.0]):                  # 1.6 ms records every 1 ms
        recs.append((window(tg, t0 * 1e6, period, lo=-30, hi=30, seed=k + 1), None, 100.0 + t0 + rl + READ_DELAY_MS))
    j = stream(recs, period, kind=11)
    ids = [i["v"] for i in j["items"] if i["kind"] == EK["CAN_ID"]]
    assert j["gaps"] == 0 and ids == sorted(set(ids)) and len(ids) >= 8, (ids, j["gaps"], j["joins"])
    assert ids == list(range(ids[0], ids[0] + len(ids)))


# DMX: the universe from many records
def dmx_long(nslots, frames=3, gap_us=60):
    rnd = __import__("random").Random(nslots)
    vals = [rnd.randrange(1, 256) for _ in range(nslots)]                   # not periodic: a run fits at one place only, never 0
    tg, t = [], 5000.0
    starts = []
    for f in range(frames):
        starts.append(t)
        tg += [t, t + 100000.0]
        t += 112000.0
        b, _ = syn.nrz_toggles(syn.dmx_bits(vals) + [1] * 4, 4000.0, t, 1)
        tg += b
        t += (nslots + 1) * 44000.0 + gap_us * 1000.0
    return tg, vals, starts


def dmx_window(tg, t0, period=1000):
    return syn.to_adc(syn.toggles_render(True, tg, -30, 30, period, t0), syn.rng(3), 0.8)


def test_dmx_tail_before_the_break_is_numbered_backwards_from_the_frame_end(stream, decode):
    tg, vals, starts = dmx_long(150)
    # a record that holds the break of frame 2 and 60 slots before it: the slots 91..150 of frame 1 sit in front of the break
    t_break2 = starts[1]
    r_tail = dmx_window(tg, t_break2 - 60 * 44000.0 - 30000.0)
    j = decode(r_tail, None, 1000, 12)
    assert j["dmx_tail"] >= 58 and j["dmx_float"] == 0
    r_head = dmx_window(tg, starts[0] - 20000.0)                  # break + the first 88 slots
    recs = [(r_head, None, 100.0 + 4.064 + READ_DELAY_MS), (r_tail, None, 200.0 + 4.064 + READ_DELAY_MS)]
    j = stream(recs, 1000, kind=12, dlen=150)
    assert j["dmx_placed"] == 1
    bad = [s for s, v in j["dmx"].items() if s >= 1 and v != vals[s - 1]]
    assert not bad, bad
    assert all(s in j["dmx"] for s in range(1, 80)) and all(s in j["dmx"] for s in range(95, 151))


def test_dmx_run_without_a_break_is_placed_by_its_content_only_where_it_agrees(stream):
    tg, vals, starts = dmx_long(150)
    r_head = dmx_window(tg, starts[0] - 20000.0)
    r_tail = dmx_window(tg, starts[1] - 60 * 44000.0 - 30000.0)
    r_mid = dmx_window(tg, starts[0] + 112000.0 + 35 * 44000.0)   # slots 36..127, no break in the record
    j0 = stream([(r_head, None, 100.0), (r_tail, None, 200.0)], 1000, kind=12, dlen=150)
    j1 = stream([(r_head, None, 100.0), (r_tail, None, 200.0), (r_mid, None, 300.0)], 1000, kind=12, dlen=150)
    assert j1["dmx_placed"] == 2 and len(j1["dmx"]) > len(j0["dmx"])           # the tail of frame 1 and the run without a break
    assert all(v == vals[s - 1] for s, v in j1["dmx"].items() if s >= 1)
    assert all(s in j1["dmx"] for s in range(1, 151)), sorted(set(range(1, 151)) - set(j1["dmx"]))
    vals_other = [(11 * i + 5) % 251 + 1 for i in range(1, 151)]
    tgo = []
    t = 5000.0
    tgo += [t, t + 100000.0]
    b, _ = syn.nrz_toggles(syn.dmx_bits(vals_other) + [1] * 4, 4000.0, t + 112000.0, 1)
    tgo += b
    r_other = dmx_window(tgo, t + 112000.0 + 35 * 44000.0)
    j2 = stream([(r_head, None, 100.0), (r_tail, None, 200.0), (r_other, None, 300.0)], 1000, kind=12, dlen=150)
    assert j2["dmx_placed"] == 1 and j2["dmx"] == j0["dmx"]                  # other data: not placed on a guess


def test_dmx_periodic_data_is_not_placed_by_content(stream):
    vals = [255, 0, 0] * 60                                                  # RGB fixtures: the same at every third slot
    tg, t = [5000.0, 105000.0], 117000.0
    b, _ = syn.nrz_toggles(syn.dmx_bits(vals) + [1] * 4, 4000.0, t, 1)
    tg += b
    r1 = dmx_window(tg, -20000.0 + 5000.0)
    r2 = dmx_window(tg, 5000.0 + 112000.0 + 35 * 44000.0)
    j = stream([(r1, None, 100.0), (r2, None, 200.0)], 1000, kind=12, dlen=180)
    assert j["dmx_placed"] == 0


def test_dmx_whole_512_slot_frame_from_many_records(stream):
    tg, vals, starts = dmx_long(512, frames=2, gap_us=200)
    recs = [(dmx_window(tg, starts[0] - 20000.0), None, 100.0)]                  # break + slots 1..88
    recs.append((dmx_window(tg, starts[1] - 60 * 44000.0 - 30000.0), None, 150.0))      # the tail of frame 1 in front of the break of frame 2
    for k in range(1, 9):                                                          # windows of 92 slots every 56 slots: each overlaps the known part by 30+
        recs.append((dmx_window(tg, starts[0] + 112000.0 + (56 * k) * 44000.0), None, 200.0 + 50 * k))
    j = stream(recs, 1000, kind=12, dlen=512)
    known = {s: v for s, v in j["dmx"].items() if s >= 1}
    assert all(v == vals[s - 1] for s, v in known.items()), "a slot was placed wrongly"
    assert len(known) == 512, f"{len(known)} of 512 slots, missing {sorted(set(range(1, 513)) - set(known))[:20]}"
    assert j["dmx_known"] >= 512


# decoder edge cases
def test_uart_record_that_starts_inside_a_back_to_back_stream_syncs_on_a_clean_character(decode):
    for t0 in (5e6, 10e6, 15e6):                                   # text without any idle: no line to sync on, the first character is the phase
        j = decode(window(UART_TG, t0, UP), None, UP)
        s = "".join(chr(e["v"]) for e in of(j, "BYTE"))
        assert j["idle_hi"] == 1 and j["nbits"] == 8 and len(s) > 85, (t0, s[:30])
        assert s[2:] in LINES, (t0, s)
        assert not [e for e in of(j, "BYTE") if e["flags"] & (FL_FRM | FL_PAR)]


def test_dmx_decoder_reports_the_frame_length_the_tail_and_the_runs_without_a_break(decode):
    tg, vals, starts = dmx_long(40, frames=3, gap_us=100)
    j = decode(dmx_window(tg, starts[0] - 20000.0), None, 1000, 12)
    assert j["dmx_frame"] == 40 and j["dmx_tail"] == 0 and j["dmx_float"] == 0   # break, 40 slots, the next break: a complete frame
    j = decode(dmx_window(tg, starts[1] - 15 * 44000.0 - 30000.0), None, 1000, 12)
    assert 12 <= j["dmx_tail"] <= 14                                            # slots in front of the first break are floating events (100 us idle before the break)
    fl = [e for e in j["events"] if e["kind"] == EK["DMX_SLOT"] and e["idx"] == 0xFFFF]
    assert len(fl) == j["dmx_tail"] and [e["v"] for e in fl] == vals[40 - len(fl):40]
    j = decode(dmx_window(tg, starts[0] + 112000.0 + 10 * 44000.0), None, 1000, 12)      # slots 10..40, the break, then frame 2
    assert 30 <= j["dmx_tail"] <= 32 and j["dmx_float"] == 0 and j["ok"] and j["dmx_frame"] > 0
    tg1 = [t for t in tg if t < starts[1] - 1]                                            # only frame 1: no break in this record
    j = decode(dmx_window(tg1, starts[0] + 112000.0 + 5 * 44000.0), None, 1000, 12)
    assert j["dmx_tail"] == 0 and 30 <= j["dmx_float"] <= 36 and j["ok"]


# Timeline, cost, hint band
def stats(c):
    r = c.request(0x43, 0x6e, bytes([10]))
    assert r[0] == 0
    st, dec, dmax, draw, dwmax = struct.unpack_from("<BIIII", r, 1)
    n, gaps, recs, joins = struct.unpack_from("<HHII", r, 18)
    hx, hy, hw, hh = struct.unpack_from("<HHHH", r, 30)
    return dict(state=st, dec=dec, dec_max=dmax, draw=draw, draw_max=dwmax, n=n, gaps=gaps, recs=recs, joins=joins, hint=(hx, hy, hw, hh))


def test_cost_and_hint_band_are_reported(spawn, monkeypatch):
    gen, tb, period, _ = SIM["uart"]
    a, b = gen()
    c, d = sim(spawn, monkeypatch, "uart", tb, a, b, period)
    assert wait_for(lambda: state(d).get("state") == "active", timeout=20)
    st = wait_for(lambda: (s := stats(c))["draw"] > 0 and s)
    assert st and st["state"] == 3 and 0 < st["dec"] < 20000 and st["draw"] < 30000 and st["draw_max"] < 30000      # frame budget: a redraw stays below 30 ms (host)
    assert st["recs"] >= 3 and st["n"] >= 11
    x, y, w, h = st["hint"]
    assert w > 80 and h > 10 and 20 <= x and x + w <= 660 and 30 <= y <= 60       # the band lies inside the view, in its header
    fb = c.screenshot()
    band = fb[y:y + h, x:x + w]
    assert (band == band[0, 0]).mean() > 0.95, "the view keeps its hint band empty"


def test_timeline_shows_the_dimmed_curve_under_the_data_and_zooms_to_the_bits(spawn, monkeypatch):
    gen, tb, period, _ = SIM["uart"]
    a, b = gen()
    c, d = sim(spawn, monkeypatch, "uart", tb, a, b, period)
    assert wait_for(lambda: state(d).get("state") == "active" and state(d).get("layout") == "0", timeout=20)
    time.sleep(0.5)
    fb0 = c.screenshot()
    plot = fb0[60:430, 20:650].astype(np.uint32)
    r, g, bl = (plot >> 11) & 31, (plot >> 5) & 63, plot & 31
    bg = plot[2, 2]
    assert (plot != bg).mean() > 0.05                                        # the curve fills the whole area, not a strip
    assert ((plot != bg) & (np.arange(plot.shape[0])[:, None] < plot.shape[0] // 4)).any()
    c.ui_key(K["FN-MRIGHT"])                                                 # select the first byte
    assert wait_for(lambda: state(d).get("cur") == "0")
    click(c); click(c)                                                       # knob menu at ZOOM, select it
    for _ in range(20):
        c.ui_key(K["FN-MRIGHT"])
    assert wait_for(lambda: int(state(d).get("zoom", 0)) >= 21)
    time.sleep(0.4)
    fb1 = c.screenshot()
    assert not np.array_equal(fb0[60:430, 20:400], fb1[60:430, 20:400])
    assert state(d)["state"] == "active"


def test_table_layout_shows_the_stream_over_many_records(spawn, monkeypatch):
    gen, tb, period, _ = SIM["uart"]
    a, b = gen()
    monkeypatch.setenv("OTD_HINT_MS", "250")
    c, d = spawn(files={"r1.raw": np.asarray(a, dtype=np.int8).tobytes(), "settings.cfg": "bvy=1\n"}, args=("-t", str(tb), "-1", f"file:r1.raw:{period}", "-2", "dc"))
    assert wait_for(lambda: state(d).get("state") == "active" and state(d).get("layout") == "1", timeout=25)
    st = wait_for(lambda: int(state(d).get("sn", 0)) > 3 * int(state(d)["ev"]) and state(d), timeout=25)
    assert st, state(d)                                                      # the stream is longer than the record: the table shows it
    assert int(st["sgaps"]) >= 2                                             # records of a repeating message are separated by gap markers


# decoded views (layout 2)
CAN_P = 400                                                      # ns per sample, CAN 500 kbit/s: 5 samples per bit


def gridcfg(dmx=0, num=1, ws=0, opt=0):
    """the settings key bvz: DMX grid size (bits 0..1), DMX numbers (bit 2), WS2812 zigzag / corner (bits 3..5), WS2812 matrix (bits 6..9)"""
    return f"bvz={dmx | num << 2 | opt << 3 | ws << 6}\n"


def can_rec(frames, seed=1, idle=30):
    return syn.can_record(frames, 500000, CAN_P, r=syn.rng(seed), idle_bits=idle)


def can_len(f):                                                  # bits a frame takes in can_record (stuffing, CRC, ACK, EOF)
    return len(syn.can_frame_bits(f[0], f[1], **(f[2] if len(f) > 2 else {})))


def node_map(j):
    return {(n["id"], n["ext"]): n for n in j["nodes"]}


def test_node_table_counts_period_stable_and_changing_bytes_and_the_diff(stream):
    fr = [(0x100, [1, 2, 3, 4]), (0x200, [9, 9]), (0x100, [2, 2, 3, 4]), (0x200, [9, 9]), (0x100, [3, 2, 3, 5])]
    j = stream([(can_rec(fr), None, 100.0)], CAN_P, kind=11)
    n = node_map(j)
    assert sorted(i for i, _ in n) == [0x100, 0x200] and j["frames"] == 5
    a, b = n[(0x100, 0)], n[(0x200, 0)]
    assert a["cnt"] == 3 and b["cnt"] == 2 and a["data"] == [3, 2, 3, 5] and b["data"] == [9, 9]
    want = sorted([(can_len(fr[0]) + can_len(fr[1])) * 2000, (can_len(fr[2]) + can_len(fr[3])) * 2000])
    assert a["npair"] == 2 and abs(a["pmin"] - want[0]) <= 2 * CAN_P and abs(a["pmax"] - want[1]) <= 2 * CAN_P, (a, want)
    assert b["npair"] == 1 and abs(b["pmin"] - (can_len(fr[1]) + can_len(fr[2])) * 2000) <= 2 * CAN_P
    assert a["ever"] == 0b1001 and a["chg"] == 0b1001            # byte 0 and byte 3 varied, both changed in the newest frame; bytes 1 and 2 are stable
    assert b["ever"] == 0 and b["chg"] == 0
    assert not a["irr"] and not a["cross"] and j["epoch"] == 0


def test_node_table_marks_an_irregular_identifier_and_keeps_extended_ids_apart(stream):
    x = (0x300, [7, 7])
    fr = [(0x100, [1]), x, (0x100, [1]), x, x, (0x100, [1]), x, x, x, (0x100, [1]), (0x100, [1, 2], {"ext": True})]
    n = node_map(stream([(can_rec(fr), None, 100.0)], CAN_P, kind=11))
    a = n[(0x100, 0)]
    assert a["cnt"] == 4 and a["npair"] == 3 and a["irr"], a        # 1, 2 and 3 other frames in between: not a period
    assert (0x100, 1) in n and n[(0x100, 1)]["cnt"] == 1 and n[(0x100, 1)]["data"] == [1, 2]


def test_node_table_counts_over_a_gap_but_measures_periods_inside_one_stretch(stream):
    fr = [(0x100, [1, 1]), (0x200, [5]), (0x100, [2, 1]), (0x200, [5]), (0x100, [3, 1])]
    recs = [(can_rec(fr, 1), None, 100.0), (can_rec(fr, 2), None, 300.0)]      # 200 ms apart: records that do not overlap
    j = stream(recs, CAN_P, kind=11)
    a = node_map(j)[(0x100, 0)]
    assert a["cnt"] == 6 and j["epoch"] >= 1 and a["cross"], (a, j["gaps"])
    assert a["npair"] == 4, "the interval across the gap is not an interval"
    assert a["pmax"] < 2_000_000, a


def test_node_table_does_not_count_a_bad_crc_or_a_frame_the_record_cut(stream):
    fr = [(0x100, [1, 2]), (0x100, [9, 9], {"bad_crc": True}), (0x100, [1, 2])]
    n = node_map(stream([(can_rec(fr), None, 100.0)], CAN_P, kind=11))[(0x100, 0)]
    assert n["cnt"] == 2 and n["errs"] == 1 and n["data"] == [1, 2] and n["ever"] == 0
    many = [(0x100 + (i % 3), [i & 255] + [0] * 7) for i in range(30)]      # 30 frames do not fit one record (7 do): the next one is cut
    j = stream([(can_rec(many, 3, idle=5), None, 100.0), (can_rec([(0x100, [1, 2])], 4), None, 400.0)], CAN_P, kind=11)
    assert j["bad"] == 1 and j["frames"] == 6 + 1, (j["bad"], j["frames"])      # the cut frame is told apart from the frames and not counted


# WS2812 / SK6812
def ws_bits(wire_bytes):
    return [(b >> (7 - i)) & 1 for b in wire_bytes for i in range(8)]


def ws_toggles(leds, order, four, t0_ns, reset_us=300.0, frames=1):
    """leds: (r, g, b[, w]); the wire carries the colours in `order` (+ the white byte)"""
    ch = {"R": 0, "G": 1, "B": 2}
    tg, t = [], t0_ns
    for _ in range(frames):
        for led in leds:
            wire = [led[ch[c]] for c in order] + ([led[3]] if four else [])
            for bit in ws_bits(wire):
                tg += [t, t + (800.0 if bit else 400.0)]
                t += 1250.0
        t += reset_us * 1000.0
    return tg, t


def ws_window(tg, t0_ns, period, seed=5):
    return syn.to_adc(syn.toggles_render(False, tg, 0, 60, period, t0_ns, rise_ns=min(1.2 * period, 25.0)), syn.rng(seed), 0.8)


WS_ORDERS = ["GRB", "RGB", "BRG", "GBR", "RBG", "BGR"]
WS_LEDS = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (0, 255, 255), (255, 0, 255), (255, 255, 255), (100, 50, 20),
           (200, 0, 100), (20, 90, 255), (0, 0, 0), (128, 128, 0), (0, 128, 128), (60, 60, 60), (255, 128, 0), (10, 10, 10)]


@pytest.fixture
def decode_ws(harness, tmp_path):
    def run(x, period_ns, order=0, length=0):
        p1 = tmp_path / "w.raw"
        np.asarray(x, dtype=np.int8).tofile(p1)
        env = dict(__import__("os").environ, BV_WS=str(order), BV_WSLEN=str(length), BV_LOOPS="1")
        j = json.loads(subprocess.run([str(harness), str(int(period_ns)), str(p1), str(p1), "15"], capture_output=True, text=True, check=True, env=env).stdout)
        j["events"] = [dict(zip(("kind", "s", "e", "v", "flags", "msg", "idx", "lane", "nb"), e)) for e in j.pop("ev", [])]
        j["ws"] = {i: v for i, v in j["ws"]}
        return j
    return run


@pytest.mark.parametrize("order", range(6))
@pytest.mark.parametrize("four", [False, True])
def test_ws2812_byte_orders_with_three_and_four_bytes_per_led(decode_ws, order, four):
    nl = 6 if four else 10                                           # a record of 406 us holds 8 LEDs of 4 bytes (13 of 3 bytes)
    leds = [led + (30 * (i % 3),) for i, led in enumerate(WS_LEDS[:nl])] if four else WS_LEDS[:nl]
    tg, _ = ws_toggles(leds, WS_ORDERS[order], four, 60000.0)
    j = decode_ws(ws_window(tg, 0.0, 100), 100, order + (6 if four else 0))
    got = of(j, "WS_PIX")
    assert len(got) >= nl - 1 and all(e["nb"] == (32 if four else 24) for e in got), len(got)
    for e, led in zip(got, leds):
        assert e["v"] & 0xFFFFFF == led[0] << 16 | led[1] << 8 | led[2], (hex(e["v"]), led)
        assert e["v"] >> 24 == (led[3] if four else 0)
    assert recon_error(j) < 0.06, j["recon"]


def test_ws2812_complete_frame_gives_the_length_and_tail_and_run_are_told_apart(decode_ws):
    tg, tend = ws_toggles(WS_LEDS[:8], "GRB", False, 100000.0, reset_us=200.0, frames=3)
    j = decode_ws(ws_window(tg, 0.0, 200), 200)                       # 8 LEDs = 240 us: the first frame sits inside the record with a reset in front and behind
    assert j["ws_frame"] == 8 and j["ws_tail"] == 0 and [e["idx"] for e in of(j, "WS_PIX")][:8] == list(range(8))
    assert j["ws"][2] == (0 << 16 | 0 << 8 | 255) and len(j["ws"]) >= 8
    big, _ = ws_toggles((WS_LEDS * 4)[:40], "GRB", False, 100000.0, reset_us=300.0, frames=3)
    frame = 40 * 30000.0 + 300000.0
    want = (WS_LEDS * 4)[:40]
    right = lambda j: all(v & 0xFFFFFF == want[i][0] << 16 | want[i][1] << 8 | want[i][2] for i, v in j["ws"].items())
    cut = ws_window(big, 100000.0 + 40 * 30000.0 - 150000.0, 100)     # the last 150 us of frame 1 (5 LEDs), then the reset: a tail, numbered backwards from the length
    j = decode_ws(cut, 100, length=40)
    assert j["ws_tail"] >= 4 and j["ws_float"] == 0 and j["ws_frame"] == 0 and 39 in j["ws"] and 0 not in j["ws"] and right(j)
    assert min(j["ws"]) == 40 - j["ws_tail"]
    j = decode_ws(cut, 100)                                           # the length is not known: the tail is not numbered
    assert j["ws_tail"] >= 4 and not j["ws"]
    head = ws_window(big, frame, 100)                                 # starts 100 us before the end of the reset: the first 10 LEDs of frame 2 behind it, numbered from 0
    j = decode_ws(head, 100, length=40)
    assert 0 in j["ws"] and 9 in j["ws"] and right(j) and [e["idx"] for e in of(j, "WS_PIX")][:10] == list(range(10))
    mid = ws_window(big, 100000.0 + 10 * 30000.0, 100)                # inside the frame, no reset: a run that is not placed
    j = decode_ws(mid, 100, length=40)
    assert j["ws_float"] >= 8 and not j["ws"] and j["ws_frame"] == 0


def ws_many(n, count):
    want = (WS_LEDS * 4)[:n]
    big, _ = ws_toggles(want, "GRB", False, 100000.0, reset_us=300.0, frames=40)
    frame = n * 30000.0 + 300000.0
    recs = [(ws_window(big, 100000.0 + k * 90000.0 + (k // 14) * 17000.0 + (k % 7) * 3000.0, 100, seed=k), None, 100.0 + 20 * k) for k in range(count)]
    return want, recs


def test_ws2812_frame_is_assembled_over_many_records_from_the_heads_and_tails(stream):
    want, recs = ws_many(20, 90)
    ok = lambda j: [i for i, v in j["ws"].items() if v & 0xFFFFFF != want[i][0] << 16 | want[i][1] << 8 | want[i][2]]
    j = stream(recs, 100, kind=15, dlen=20)                             # the length is given (matrix size): the tail in front of a reset is numbered backwards from it
    assert j["ws_known"] == 20 and j["ws_placed"] >= 1 and not ok(j), (j["ws_known"], ok(j))
    j = stream(recs, 100, kind=15, dlen=0)                              # not given: the length is learned from a frame that is complete in a record, or only the heads are numbered
    assert j["ws_known"] >= 10 and not ok(j)
    want, recs = ws_many(40, 90)                                        # a record holds 13 LEDs: the middle of a 40 LED frame is never seen, and what is seen is right
    j = stream(recs, 100, kind=15, dlen=40)
    assert 20 <= j["ws_known"] < 40 and not ok(j), j["ws_known"]


# helpers of busnode.c
@pytest.fixture(scope="module")
def node_host():
    r = subprocess.run(["make", "-C", str(OTD_DIR), "busnode_host"], capture_output=True, text=True)
    if r.returncode:
        pytest.skip("cannot build busnode_host: " + r.stderr[-300:])
    return OTD_DIR / "busnode_host"


def nrun(node_host, *args):
    return json.loads(subprocess.run([str(node_host), *map(str, args)], capture_output=True, text=True, check=True).stdout)


def test_uart_text_breaks_lines_at_line_ends_marks_control_characters_and_gaps(node_host):
    t = lambda *tok, w=200: nrun(node_host, "text", w, 10, 24, *tok)
    hx = lambda s: [f"{b:02x}" for b in s.encode()]
    j = t(*hx("Hi\r\nYo\n!"))
    kinds = [(k["kind"] if isinstance(k, dict) else k[1], k[4]) for k in j["tok"]]
    assert j["lines"] == 3 and [k[1] for k in j["tok"]] == [0, 0, 1, 1, 0, 0, 1, 0]
    assert [ln for _, ln in kinds] == [0, 0, 0, 0, 1, 1, 1, 2], kinds          # CR LF end the line after the LF; a lone LF ends it too
    j = t(*hx("a\rb"))
    assert j["lines"] == 2 and [k[4] for k in j["tok"]] == [0, 0, 1], "a lone CR ends the line"
    j = t("41", "gap", "42", "perr43", "ferr44", "07", "09", "80")
    assert [k[1] for k in j["tok"]] == [0, 2, 0, 3, 3, 1, 1, 1] and j["lines"] == 1
    j = t(*hx("x" * 30), w=100)                                                 # 10 px per character, 100 px wide: 10 per line
    assert j["lines"] == 3 and all(k[2] + k[3] <= 100 for k in j["tok"])
    assert t(w=100)["lines"] == 1 and t(w=100)["tok"] == []


@pytest.mark.parametrize("opt", range(8))
def test_matrix_mapping_every_led_has_one_cell_zigzag_and_corner(node_host, opt):
    cols, rows = 5, 3
    cells = nrun(node_host, "ws", cols, rows, opt)["cells"]
    ok = cells[:cols * rows]
    assert all(c[0] for c in ok) and not cells[cols * rows][0] and not cells[cols * rows + 1][0]
    assert sorted((x, y) for _, x, y in ok) == sorted((x, y) for x in range(cols) for y in range(rows))
    zig, right, bottom = opt & 1, (opt >> 1) & 1, (opt >> 2) & 1
    for i, (_, x, y) in enumerate(ok):
        r, c = divmod(i, cols)
        if zig and r % 2: c = cols - 1 - c
        if right: c = cols - 1 - c
        if bottom: r = rows - 1 - r
        assert (x, y) == (c, r), (i, opt)


def test_dmx_grid_sizes_and_the_value_colours(node_host):
    assert [tuple(nrun(node_host, "dmx", g).values()) for g in range(4)] == [(32, 16), (16, 16), (16, 32), (8, 64)]
    ramp = nrun(node_host, "ramp")["ramp"]
    assert len(ramp) == 256 and ramp[255] == 0xFFFFFF and ramp[0] != ramp[1]
    lum = [(c >> 16 & 255) + (c >> 8 & 255) + (c & 255) for c in ramp]
    assert lum[255] == max(lum) and lum[0] == min(lum[:40])


# the views on the screen (pixels of the screenshot)
def rgb(fb):
    fb = fb.astype(np.int32)
    return np.stack([(fb >> 11 & 31) << 3 | 4, (fb >> 5 & 63) << 2 | 2, (fb & 31) << 3 | 4], -1)


def grid_of(d, timeout=15):
    def read():
        try:
            v = [int(x) for x in (d / "busview.grid").read_text().split()]
        except (FileNotFoundError, ValueError):
            return None
        return v if len(v) == 6 else None
    return wait_for(read, timeout=timeout)


def cell_px(fb, g, c, r):
    x, y, cw, ch = g[0], g[1], g[2], g[3]
    return rgb(fb)[y + r * ch + ch // 2, x + c * cw + cw // 2]


def near(a, b, tol=12):
    return all(abs(int(p) - int(q)) <= tol for p, q in zip(a, b))


def ws_screen(spawn, monkeypatch, leds, cfg, wire="GRB", four=False):
    tg, _ = ws_toggles(leds, wire, four, 100000.0)
    rec = ws_window(tg, 0.0, 200)
    monkeypatch.setenv("OTD_HINT_MS", "250")
    files = {"r1.raw": np.asarray(rec, dtype=np.int8).tobytes(), "settings.cfg": "sound=0\nhint=0\ntourbadge=0\nintgtoast=0\n" + cfg}
    c, d = spawn(files=files, args=("-t", "13", "-1", "file:r1.raw:200", "-2", "dc"))
    assert wait_for(lambda: state(d).get("state") == "active" and int(state(d).get("wsn", 0)) >= len(leds), timeout=30), state(d)
    g = grid_of(d)
    assert g, "the matrix reported no grid"
    time.sleep(0.6)
    return c, d, g


def expect_rgb(led):
    r, gg, b = led[0], led[1], led[2]
    w = led[3] if len(led) > 3 else 0
    return (min(255, r + w), min(255, gg + w), min(255, b + w))


@pytest.mark.parametrize("order", range(6))
def test_ws2812_matrix_shows_the_true_colours_for_every_byte_order(spawn, monkeypatch, order):
    leds = WS_LEDS
    c, d, g = ws_screen(spawn, monkeypatch, leds, f"bvy=2\n{gridcfg(ws=1)}bvw={order}\n", wire=WS_ORDERS[order])     # 4 x 4 matrix, rows from the top left
    fb = c.screenshot()
    assert g[4] == 4 and g[5] == 4
    for i, led in enumerate(leds):
        px = cell_px(fb, g, i % 4, i // 4)
        want = expect_rgb(led) if led != (0, 0, 0) else (None,)
        if led == (0, 0, 0):
            assert max(px) < 60, (i, px)                            # a LED that is off: dark, not dimmed like one that was not seen
        else:
            assert near(px, want), (order, i, px, want)
    wrong = (order + 1) % 6                                         # the same record read in another byte order gives other colours
    c2, d2, g2 = ws_screen(spawn, monkeypatch, leds, f"bvy=2\n{gridcfg(ws=1)}bvw={wrong}\n", wire=WS_ORDERS[order])
    px = cell_px(c2.screenshot(), g2, 0, 0)
    assert not near(px, expect_rgb(leds[0]), 40), "another byte order gives other colours"


def test_ws2812_four_bytes_per_led_add_the_white_channel(spawn, monkeypatch):
    leds = [(200, 0, 0, 0), (0, 100, 0, 50), (0, 0, 60, 100), (10, 10, 10, 200)] + [(0, 0, 0, 0)] * 12
    c, d, g = ws_screen(spawn, monkeypatch, leds, "bvy=2\n" + gridcfg(ws=1) + "bvw=6\n", wire="GRB", four=True)
    fb = c.screenshot()
    for i in range(4):
        assert near(cell_px(fb, g, i, 0), expect_rgb(leds[i])), (i, cell_px(fb, g, i, 0), expect_rgb(leds[i]))


@pytest.mark.parametrize("opt", range(8))
def test_ws2812_matrix_layouts_zigzag_and_start_corner_in_the_pixels(spawn, monkeypatch, opt):
    leds = WS_LEDS
    c, d, g = ws_screen(spawn, monkeypatch, leds, f"bvy=2\n{gridcfg(ws=1, opt=opt)}")
    fb = c.screenshot()
    cells = nrun_cells(opt)
    for i, led in enumerate(leds):
        x, y = cells[i]
        if led == (0, 0, 0):
            continue
        assert near(cell_px(fb, g, x, y), expect_rgb(led)), (opt, i, (x, y))


def nrun_cells(opt, cols=4, rows=4):
    out = []
    for i in range(cols * rows):
        r, c = divmod(i, cols)
        if opt & 1 and r % 2: c = cols - 1 - c
        if opt >> 1 & 1: c = cols - 1 - c
        if opt >> 2 & 1: r = rows - 1 - r
        out.append((c, r))
    return out


def test_ws2812_strip_shows_the_leds_in_a_row_with_the_length_from_the_frame(spawn, monkeypatch):
    leds = WS_LEDS[:12]
    c, d, g = ws_screen(spawn, monkeypatch, leds, "bvy=2\n")
    fb = c.screenshot()
    assert g[4] >= 12 and g[5] == 1
    for i, led in enumerate(leds):
        if led != (0, 0, 0):
            assert near(cell_px(fb, g, i, 0), expect_rgb(led)), i
    assert wait_for(lambda: state(d).get("wslen") == "12", timeout=10), state(d)                   # the length of a complete frame


# DMX grid
def ramp_py(v):
    st = [(0, 26, 36, 70), (32, 0, 80, 210), (96, 0, 190, 200), (144, 60, 210, 60), (200, 245, 220, 0), (255, 255, 255, 255)]
    for k in range(1, 6):
        if v <= st[k][0]:
            f = (v - st[k - 1][0]) * 256 // (st[k][0] - st[k - 1][0])
            return tuple(st[k - 1][q] + (st[k][q] - st[k - 1][q]) * f // 256 for q in (1, 2, 3))
    return (255, 255, 255)


def dmx_screen(spawn, monkeypatch, cfg, n=80):
    slots = [(i * 37 + 11) % 256 for i in range(n)]
    rec = syn.dmx_record(slots, 1000, lead_idle_us=200)
    monkeypatch.setenv("OTD_HINT_MS", "250")
    files = {"r1.raw": np.asarray(rec, dtype=np.int8).tobytes(), "settings.cfg": "sound=0\nhint=0\ntourbadge=0\nintgtoast=0\n" + cfg}
    c, d = spawn(files=files, args=("-t", "15", "-1", "file:r1.raw:1000", "-2", "dc"))
    assert wait_for(lambda: state(d).get("state") == "active", timeout=30), state(d)
    g = grid_of(d)
    assert g
    time.sleep(0.8)
    return c, d, g, slots


@pytest.mark.parametrize("grid,cols,rows", [(0, 32, 16), (1, 16, 16), (2, 16, 32), (3, 8, 64)])
def test_dmx_grid_places_every_slot_in_its_cell_and_colours_it_by_value(spawn, monkeypatch, grid, cols, rows):
    c, d, g, slots = dmx_screen(spawn, monkeypatch, f"bvy=2\n{gridcfg(dmx=grid, num=0)}")
    assert (g[4], g[5]) == (cols, rows)
    fb = c.screenshot()
    for s in (1, 2, 17, 40, 63, 79):
        want = ramp_py(slots[s - 1])
        assert near(cell_px(fb, g, (s - 1) % cols, (s - 1) // cols), want, 14), (s, slots[s - 1])
    seen = cell_px(fb, g, 5, 0)
    unseen = cell_px(fb, g, (199 - 1) % cols, (199 - 1) // cols) if 199 <= cols * rows else cell_px(fb, g, cols - 1, rows - 1)
    assert int(unseen.sum()) < int(seen.sum()) and int(unseen.sum()) < 150, "slots that were not seen are dimmed"


def test_dmx_grid_numbers_are_switchable_and_the_cell_shows_the_value(spawn, monkeypatch):
    c, d, g, slots = dmx_screen(spawn, monkeypatch, "bvy=2\n" + gridcfg(num=1))
    fb = rgb(c.screenshot())
    cell = lambda arr, s: arr[g[1] + (s - 1) // g[4] * g[3]: g[1] + ((s - 1) // g[4] + 1) * g[3] - 1, g[0] + (s - 1) % g[4] * g[2]: g[0] + ((s - 1) % g[4] + 1) * g[2] - 1]
    assert len({tuple(p) for p in cell(fb, 3).reshape(-1, 3)}) > 2, "the value is written in the cell"
    c2, d2, g2, _ = dmx_screen(spawn, monkeypatch, "bvy=2\n" + gridcfg(num=0))
    fb2 = rgb(c2.screenshot())
    cell2 = fb2[g2[1] + 0: g2[1] + g2[3] - 1, g2[0] + 2 * g2[2]: g2[0] + 3 * g2[2] - 1]
    assert len({tuple(p) for p in cell2.reshape(-1, 3)}) <= 2, "without numbers a cell has one colour"


def test_dmx_cursor_steps_over_the_seen_slots_and_names_channel_and_value(spawn, monkeypatch):
    c, d, g, slots = dmx_screen(spawn, monkeypatch, "bvy=2\n")
    c.ui_key(K["FN-MRIGHT"])
    assert wait_for(lambda: state(d).get("scur") == "1"), state(d)         # the first slot (the start code is no cell)
    for _ in range(4):
        c.ui_key(K["FN-MRIGHT"])
    assert wait_for(lambda: state(d).get("scur") == "5")
    time.sleep(0.5)
    fb = rgb(c.screenshot())
    outline = fb[g[1] - 2, g[0] + 4 * g[2]: g[0] + 5 * g[2]]               # the 2 px line above the fifth cell
    assert (outline > 180).all(), "the cell of the cursor is outlined"
    c.ui_key(K["FN-MLEFT"])
    assert wait_for(lambda: state(d).get("scur") == "4")


# CAN node table in the simulation, V0, filter
def test_node_table_in_the_simulation_lists_the_identifiers_and_v0_steps_the_rows(spawn, monkeypatch):
    monkeypatch.setenv("OTD_HINT_MS", "250")
    c, d = spawn(files={"settings.cfg": "sound=0\nhint=0\ntourbadge=0\nbvy=2\n"}, args=("-t", "14", "-1", "cannodes", "-2", "same"))
    st = wait_for(lambda: (s := state(d)).get("state") == "active" and int(s.get("nodes", 0)) >= 6 and int(s.get("nframes", 0)) >= 60 and s, timeout=40)
    assert st, state(d)
    assert st["bus"] == "11" and st["layout"] == "2"
    time.sleep(0.5)
    fb0 = rgb(c.screenshot())
    amber = np.array([220, 144, 12])                                     # a byte that changed in the newest frame (COL_WAIT)
    assert ((np.abs(fb0[60:300, 20:650] - amber) < 45).all(axis=-1)).sum() > 200, "changed bytes are amber"
    c.ui_key(K["FN-MRIGHT"])
    assert wait_for(lambda: state(d).get("ncur") == str(0x0C0)), state(d)
    c.ui_key(K["FN-MRIGHT"])
    assert wait_for(lambda: state(d).get("ncur") == str(0x1A0))
    c.ui_key(K["FN-MLEFT"])
    assert wait_for(lambda: state(d).get("ncur") == str(0x0C0))
    for _ in range(12):                                                  # past the last row: no selection (the next turn starts at the top again)
        c.ui_key(K["FN-MRIGHT"])
        if wait_for(lambda: state(d).get("ncur") == "-", timeout=0.4):
            break
    assert state(d).get("ncur") == "-"
    n0 = int(state(d)["nframes"])
    time.sleep(1.5)
    assert int(state(d)["nframes"]) > n0, "the table keeps counting"


def test_node_table_id_filter_keeps_one_row(spawn, monkeypatch):
    monkeypatch.setenv("OTD_HINT_MS", "250")
    c, d = spawn(files={"settings.cfg": "sound=0\nhint=0\ntourbadge=0\nbvy=2\n"}, args=("-t", "14", "-1", "cannodes", "-2", "same"))
    assert wait_for(lambda: state(d).get("state") == "active" and int(state(d).get("nodes", 0)) >= 6, timeout=40)
    time.sleep(0.5)
    fb0 = rgb(c.screenshot())
    c.ui_key(K["MENU-DISPLAY"]); c.ui_key(K["MENU-DISPLAY"])
    assert wait_for(lambda: c.status()["menu_page"] == PG_BUS)
    c.ui_key(K["FN-6"])                                                  # ID FILTER: the first identifier of the table
    time.sleep(0.8)
    fb1 = rgb(c.screenshot())
    rows0 = int(((np.abs(fb0[100:300, 20:90] - np.array([220, 144, 12])) < 45).all(axis=-1)).any(axis=1).sum())
    rows1 = int(((np.abs(fb1[100:300, 20:90] - np.array([220, 144, 12])) < 45).all(axis=-1)).any(axis=1).sum())
    assert rows1 < rows0 and rows1 > 0, (rows0, rows1)                   # one ID chip row is left of six


def test_uart_text_layout_in_the_simulation_shows_control_marks(spawn, monkeypatch):
    monkeypatch.setenv("OTD_HINT_MS", "250")
    c, d = spawn(files={"settings.cfg": "sound=0\nhint=0\ntourbadge=0\nbvy=2\n"}, args=("-t", "19", "-1", "uarttext", "-2", "same"))
    assert wait_for(lambda: state(d).get("state") == "active" and state(d).get("layout") == "2" and int(state(d).get("sn", 0)) > 100, timeout=40), state(d)
    time.sleep(0.8)
    fb = rgb(c.screenshot())
    text_px = (fb[60:400, 20:650] > 200).all(axis=-1).sum()
    assert text_px > 1500, "text is drawn"
    amber = ((np.abs(fb[60:400, 20:650] - np.array([220, 144, 12])) < 60).all(axis=-1)).sum()
    assert amber > 100, "CR LF TAB BEL are marked"


# sources of the host simulation, sanitizer
SIM_SRC = [                                   # (name, time base, CH1, CH2, bus kind, settings)
    ("cannodes", 14, "cannodes", "same", 11, "bvy=2\n"),
    ("canfdnodes", 12, "canfdnodes", "same", 19, "bvy=2\n"),
    ("spi", 13, "spiclk", "spi", 14, "bvy=1\n"),
    ("onewire", 16, "onewire", "same", 16, "bvy=1\n"),
    ("dmx", 15, "dmx", "same", 12, "bvy=2\nbvn=1\n"),
    ("ws2812", 13, "ws2812:20", "same", 15, "bvy=2\n"),
    ("ws2812m", 13, "ws2812:32:30:30:8", "same", 15, "bvy=2\n" + gridcfg(ws=2, opt=1)),
    ("uarttext", 19, "uarttext", "same", 10, "bvy=2\n"),
]


@pytest.mark.parametrize("name,tb,a,b,kind,cfg", SIM_SRC, ids=[x[0] for x in SIM_SRC])
def test_simulation_sources_of_the_decoded_views_become_sure_and_draw(spawn, monkeypatch, name, tb, a, b, kind, cfg):
    if name != "dmx":                                                    # the fast hint clock (250 ms) gives the cards of a 22 ms DMX frame in records of 4 ms no time to settle
        monkeypatch.setenv("OTD_HINT_MS", "250")
    c, d = spawn(files={"settings.cfg": "sound=0\nhint=0\ntourbadge=0\nintgtoast=0\n" + cfg}, args=("-t", str(tb), "-1", a, "-2", b))
    st = wait_for(lambda: (s := state(d)).get("state") == "active" and int(s.get("ev", 0)) >= 3 and int(s.get("nrec", 0)) >= 8 and s, timeout=90)   # DMX universes of 22 ms in records of 4 ms: the recognition lets the view go now and then, it opens again
    assert st, state(d)
    assert int(st["bus"]) == kind and int(st["cost"]) < 20000
    time.sleep(0.2)
    fb = c.screenshot()
    assert state(d).get("state") != "active" or (fb[60:300, 20:650] != fb[60, 20]).mean() > 0.02, "the view draws"


def test_decoded_views_run_clean_under_the_sanitizer(tmp_path):
    asan = OTD_DIR / "otd_host_asan"
    r = subprocess.run(["make", "-C", str(OTD_DIR), "otd_host_asan"], capture_output=True, text=True)
    if r.returncode or not asan.exists():
        pytest.skip("cannot build otd_host_asan")
    from test_otd_host import Client
    env = dict(__import__("os").environ, ASAN_OPTIONS="detect_leaks=0", OTD_HINT_MS="250")
    for name, tb, a, b, kind, cfg in SIM_SRC:
        d = tmp_path / f"asan_{name}"
        d.mkdir()
        (d / "settings.cfg").write_text("sound=0\nhint=0\ntourbadge=0\nintgtoast=0\n" + cfg)
        e = dict(env)
        if name == "dmx":
            e.pop("OTD_HINT_MS")
        p = subprocess.Popen([str(asan), "-a", str(ASSETS), "-l", "otd.sock", "-t", str(tb), "-1", a, "-2", b], cwd=d, env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        c = Client(d / "otd.sock")
        try:
            assert wait_for(lambda: state(d).get("state") == "active" and int(state(d).get("nrec", 0)) >= 6, timeout=60), (name, state(d))
            for _ in range(3):                                        # cursor steps, layouts, menu entries of the page Bus on the sanitizer build
                c.ui_key(K["FN-MRIGHT"]); c.ui_key(K["FN-MLEFT"])
            for lay in range(3):
                c.ui_key(K["MENU-DISPLAY"]); c.ui_key(K["MENU-DISPLAY"])
                time.sleep(0.2)
                for _ in range(16):
                    c.ui_key(K["FN-MRIGHT"])
                click(c)
                c.ui_key(K["MENU-DISPLAY"])
                time.sleep(0.3)
            c.screenshot()
        finally:
            try:
                c.request(0x43, 0x7e)
            except Exception:
                pass
            try:
                out = p.communicate(timeout=20)[0].decode(errors="replace")
            except subprocess.TimeoutExpired:
                p.kill()
                out = p.communicate()[0].decode(errors="replace")
            c.close()
        assert "ERROR: AddressSanitizer" not in out and "runtime error" not in out, (name, out[-800:])


def test_fuzz_with_the_records_of_the_decoded_views(tmp_path):
    r = subprocess.run(["make", "-C", str(OTD_DIR), "fuzz_busview_asan"], capture_output=True, text=True)
    if r.returncode:
        pytest.skip("cannot build fuzz_busview_asan")
    files = []
    tg, _ = ws_toggles(WS_LEDS, "GRB", False, 100000.0, frames=2)
    recs = {
        "ws": ws_window(tg, 0.0, 200), "ws4": ws_window(ws_toggles([led + (50,) for led in WS_LEDS[:6]], "RGB", True, 60000.0, frames=2)[0], 0.0, 100),
        "can": can_rec([(0x100 + i % 4, [i, 2, 3, 4]) for i in range(10)]),
        "uart": syn.uart_record("Hello\r\nWorld\t\x07!", 9600, 20000),
        "dmx": syn.dmx_record([(i * 37) % 256 for i in range(80)], 1000, lead_idle_us=200),
    }
    for k, v in recs.items():
        f = tmp_path / f"{k}.raw"
        np.asarray(v, dtype=np.int8).tofile(f)
        files.append(str(f))
    for seed in (1, 2, 3):
        r = subprocess.run([str(OTD_DIR / "fuzz_busview_asan"), str(seed), "250", *files], capture_output=True, text=True, env=dict(__import__("os").environ, ASAN_OPTIONS="detect_leaks=0"))
        assert r.returncode == 0, r.stderr[-1500:]


def test_view_settings_are_loaded_and_written_back(spawn, monkeypatch):
    monkeypatch.setenv("OTD_SETTINGS_MS", "10")
    cfg = "sound=0\nhint=0\ntourbadge=0\nbvy=2\n" + gridcfg(dmx=2, num=0, ws=3, opt=5) + "bvw=9\nbvr=0\n"
    c, d = spawn(files={"settings.cfg": cfg}, args=("-t", "13", "-1", "ws2812:20", "-2", "same"))
    assert wait_for(lambda: state(d).get("state") == "active" and state(d).get("layout") == "2", timeout=30), state(d)
    c.ui_key(K["MENU-DISPLAY"]); c.ui_key(K["MENU-DISPLAY"])
    assert wait_for(lambda: c.status()["menu_page"] == PG_BUS)
    c.ui_key(K["FN-2"])                                                  # RADIX: any change writes the file
    txt = wait_for(lambda: (t := (d / "settings.cfg").read_text()) if "bvr=1" in (d / "settings.cfg").read_text() else None, timeout=15)
    assert txt, "settings written"
    for kv in ("bvy=2", gridcfg(dmx=2, num=0, ws=3, opt=5).strip(), "bvw=9"):
        assert kv in txt.split(), (kv, txt)
    assert len(txt) < 3072 - 768
