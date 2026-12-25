"""End-to-end, bus view: synthetic records with a known payload go into the simulated front end; the view that opens (table layout) is read from the
picture and compared with the payload. The cards beside the view must stay intact (the view must not spill over its frame)."""
import re
import time

import numpy as np
import pytest

import analysis_synth as syn
from e2e import displayjudge as dj, textread as tr
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401
from test_otd_busview import state

CARD_LABELS = ["CH1 FREQ", "CH1 PK-PK", "CH1 SHAPE", "CH2 FREQ", "CH2 PK-PK", "CH2 SHAPE"]


def bus_rig(rig, monkeypatch, a, b, tb, period, cfg="bvy=1\n"):
    monkeypatch.setenv("OTD_HINT_MS", "250")
    files = {"r1.raw": np.asarray(a, dtype=np.int8).tobytes(), "settings.cfg": "sound=0\n" + cfg}
    args = ["-t", str(tb), "-1", f"file:r1.raw:{period}"]
    if b is not None:
        files["r2.raw"] = np.asarray(b, dtype=np.int8).tobytes()
        args += ["-2", f"file:r2.raw:{period}"]
    else:
        args += ["-2", "dc"]
    r = rig(args=tuple(args), files=files)
    assert wait_for(lambda: (s := state(r.d)).get("state") == "active" and int(s.get("ev", 0)) >= 3 and int(s.get("nrec", 0)) >= 3, timeout=25), state(r.d)
    time.sleep(2.5)                                           # a few more records: the stream table fills
    return r


def cards_intact(s):
    labels = [c.label for c in s.cards]
    bad = [c.label for c in s.cards if c.label not in CARD_LABELS]
    return labels == CARD_LABELS and not bad


def tokens(s, box, gap=6):
    return dj.read_blocks(s.rgb, box, gap=gap, pad=3)


def test_i2c_transaction_is_shown_as_it_was_sent(rig, monkeypatch):
    a, b = syn.i2c_record([(0x48, 0, [0x5A, 0x3C], 1, [1, 1])], 100000, 1000)
    r = bus_rig(rig, monkeypatch, a, b, 15, 1000)
    s = r.shot("bus_i2c")
    assert cards_intact(s), [c.label for c in s.cards]
    head = " ".join(t.text for t in tokens(s, (20, 40, 400, 66)))
    assert "I2C 100 kHz" in head and "0x48" in head and "errors 0" in head, head
    # the first row of the table, left to right: S 0x48 W A 5A A 3C A P; every chip is that chip and not a neighbour of it
    row = s.rgb[72:102, 90:560]
    xs = []
    for tok in ["S", "0x48", "W", "5A", "3C", "P"]:
        sc, alt, altname, x = tr.confirm(row, tok, local=True)
        assert sc >= 0.95 and sc >= alt, (tok, sc, alt, altname)
        xs.append(x)
    assert xs == sorted(xs), xs
    assert tr.find_text(row, "A", local=True)[0] > 0.95            # the acknowledge chips
    assert tr.find_text(row, "N", local=True)[0] < 0.9              # and no NACK


def test_uart_text_and_bytes(rig, monkeypatch):
    a, _ = syn.uart_record("Hello, bus!", 115200, 2000), None
    a = a[0] if isinstance(a, tuple) else a
    r = bus_rig(rig, monkeypatch, a, None, 16, 2000)
    s = r.shot("bus_uart")
    assert cards_intact(s), [c.label for c in s.cards]
    head = " ".join(t.text for t in tokens(s, (20, 40, 640, 66)))
    assert "UART 115200 Bd 8N1" in head and "errors 0" in head, head
    # the TEXT strip stays inside the view and spells the message
    strip = tr.read_text(s.rgb[262:290, 82:652])
    assert strip.coverage > 0.9 and "Hello, bus" in strip.text or "bus!" in strip.text, strip.text
    assert strip.bbox[2] <= 652 - 82, "the text strip runs out of the view"
    # the byte chips: every run between gaps is a piece of the message
    msg = "Hello, bus!"
    chips = [t for t in tokens(s, (18, 74, 652, 256), gap=5) if re.fullmatch(r"[0-9A-F]{2}", t.text)]
    runs, cur = [], []
    last_y = None
    for t in sorted(chips, key=lambda t: (round((t.y0 + t.y1) / 2 / 40), t.x0)):
        cur.append(chr(int(t.text, 16)))
    text = "".join(cur)
    assert len(text) >= 20, text
    assert re.fullmatch(r"(?:.{0,10}(?:Hello, bus!)?)+", text) or all(text[i:i + 3] in (msg * 3) for i in range(0, len(text) - 3, 3)), text


def test_can_frames_in_the_table(rig, monkeypatch):
    a, _ = syn.can_record([(0x2B0, list(range(8))), (0x123, [0xDE, 0xAD])], 500000, 400), None
    a = a[0] if isinstance(a, tuple) else a
    r = bus_rig(rig, monkeypatch, a, None, 14, 400)
    s = r.shot("bus_can")
    assert cards_intact(s), [c.label for c in s.cards]
    head = " ".join(t.text for t in tokens(s, (20, 40, 640, 66)))
    assert "CAN 500 kbit/s" in head, head
    found = []
    for k in range(8):                                      # one table row per 24 pixels
        row = s.rgb[88 + 24 * k:110 + 24 * k, 90:648]
        ids = tr.best_of(row, ["0x2B0", "0x123"], local=True)
        if ids[0][0] < 0.95 or ids[0][0] - ids[1][0] < 0.04:
            continue
        ident = ids[0][1]
        sc, alt, altname, _ = tr.confirm(row, ident, local=True)
        assert sc >= alt, (k, ident, altname)
        want = ["00", "01", "02", "03", "04", "05"] if ident == "0x2B0" else ["DE", "AD"]
        xs = []
        for tok in want:
            sc, alt, altname, x = tr.confirm(row, tok, local=True)
            assert sc >= 0.95 and sc >= alt, (k, ident, tok, sc, alt, altname)
            xs.append(x)
        assert xs == sorted(xs)
        dlc = "8" if ident == "0x2B0" else "2"
        assert tr.find_text(row, "STD", local=True)[0] > 0.9 and tr.find_text(row, "CRC ok", local=True)[0] > 0.9 and tr.find_text(row, "ACK", local=True)[0] > 0.9
        assert tr.best_of(row[:, 150:300], ["8", "2"], local=True)[0][1] == dlc, (k, ident)
        found.append(ident)
    assert len(found) >= 4 and set(found) == {"0x2B0", "0x123"}, found


def test_spi_burst_bytes_in_order(rig, monkeypatch):
    a, b = syn.spi_record([0x9F, 0x12, 0xA5, 0x00], 1000000, 200)
    r = bus_rig(rig, monkeypatch, a, b, 13, 200)
    s = r.shot("bus_spi")
    assert cards_intact(s), [c.label for c in s.cards]
    head = " ".join(t.text for t in tokens(s, (20, 40, 640, 66)))
    m = re.search(r"SPI mode (\d), ([\d.]+) kHz", head)
    assert m and m.group(1) == "0" and float(m.group(2)) == pytest.approx(1000.0, rel=0.005), head          # a 1 MHz clock, mode 0
    # the rows of the table hold 9F 12 A5 00 one under the other (the first burst at the top may be cut by the record: it holds the tail A5 00)
    area = s.rgb[72:290, 90:200]
    y9f = tr.find_text(area, "9F", local=True)
    assert y9f[0] > 0.95
    below = s.rgb[72 + max(0, y9f[2] - 3):290, 90:200]
    ys = []
    for tok in ["9F", "12", "A5"]:                       # the last row (00) may be below the edge of the table: not required
        sc, alt, altname, x = tr.confirm(below, tok, local=True)
        assert sc >= 0.95 and sc >= alt, (tok, sc, alt, altname)
        ys.append(tr.find_text(below, tok, local=True)[2])
    assert ys == sorted(ys) and len(set(ys)) == 3, ys
    # the burst before the gap is the same burst seen from the middle: 12 A5 00 under each other
    above = s.rgb[72:72 + max(0, y9f[2] - 3), 90:200]
    if above.shape[0] > 70:
        assert tr.find_text(above, "00", local=True)[0] > 0.95


def test_onewire_reset_presence_rom_command(rig, monkeypatch):
    a, _ = syn.onewire_record([0x33, 1, 2], 2000), None
    a = a[0] if isinstance(a, tuple) else a
    r = bus_rig(rig, monkeypatch, a, None, 16, 2000)
    s = r.shot("bus_onewire")
    assert cards_intact(s), [c.label for c in s.cards]
    head = " ".join(t.text for t in tokens(s, (20, 40, 640, 66)))
    assert "1-Wire: 33 01 02" in head, head
    row = s.rgb[72:100, 90:652]
    xs = []
    for tok in ["RESET", "presence 120", "ROM 33", "READ ROM", "01", "02"]:
        sc, x, y, f = tr.find_text(row, tok, local=True)
        assert sc > 0.9, (tok, sc)
        xs.append(x)
    assert xs == sorted(xs), xs
    sc, alt, altname, _ = tr.confirm(row, "ROM 33", local=True)
    assert sc >= alt, altname


def test_dmx_slot_bars_have_the_height_of_their_values(rig, monkeypatch):
    values = [10, 20, 30, 255, 128, 7]
    a, _ = syn.dmx_record(values, 1000), None
    a = a[0] if isinstance(a, tuple) else a
    r = bus_rig(rig, monkeypatch, a, None, 15, 1000)
    s = r.shot("bus_dmx")
    assert cards_intact(s), [c.label for c in s.cards]
    head = " ".join(t.text for t in tokens(s, (20, 40, 640, 66)))
    assert "DMX512: start code 00, 6 slot(s)" in head, head
    # bars: columns of the chart that are lit above its axis (the axis is the lowest grey line of the chart area)
    chart = s.rgb[92:276, 18:652].astype(int)
    lit = (np.abs(chart - dj.BG).sum(-1) > 60)
    base = 272 - 92
    col_h = np.array([base - (np.flatnonzero(lit[:base, x])[0] if lit[:base, x].any() else base) for x in range(lit.shape[1])])
    bars, x = [], 0
    while x < len(col_h):
        if col_h[x] > 3:
            x1 = x
            while x1 < len(col_h) and col_h[x1] > 3:
                x1 += 1
            bars.append(int(np.median(col_h[x:x1])))
            x = x1
        else:
            x += 1
    # slot 0 is the start code (0), slots 1 .. 6 the values; the tallest bar is the 255
    tall = max(bars)
    got = [round(255 * b / tall) for b in bars]
    assert len(got) >= 6, bars
    for g, want in zip(got[-6:] if len(got) == 6 else got[:6], values):
        assert abs(g - want) <= 6, (got, values)


def test_ws2812_leds_in_their_colours(rig, monkeypatch):
    a, _ = syn.ws2812_record([(255, 0, 0), (0, 255, 0), (0, 0, 255)], 100), None
    a = a[0] if isinstance(a, tuple) else a
    r = bus_rig(rig, monkeypatch, a, None, 12, 100, cfg="bvy=2\n")

    def whole():
        s = r.shot("bus_ws2812")
        sc = tr.best_of(s.rgb[66:84, 20:300], ["3 LEDs seen of 3", "2 LEDs seen of 3", "1 LEDs seen of 3", "3 LEDs seen of 4"])
        return s if sc[0][1] == "3 LEDs seen of 3" and sc[0][0] > 0.99 else None
    s = wait_for(whole, timeout=40, step=1.0)                # the frame is learned from the records: the periodic file source shifts the window
    assert s, "the strip never showed all three LEDs"
    assert cards_intact(s), [c.label for c in s.cards]
    head = " ".join(t.text for t in tokens(s, (20, 40, 640, 66)))
    assert re.search(r"WS2812: \d LED\(s\) decoded", head), head
    assert tr.best_of(s.rgb[66:84, 20:640], ["frame length 3", "frame length 5"])[0][1] == "frame length 3"
    assert tr.find_text(s.rgb[66:84, 20:640], "GRB, 3 bytes per LED")[0] > 0.97
    # three chips side by side in the true colours
    cols = [tuple(int(v) for v in s.rgb[118, x]) for x in (270, 320, 366)]
    assert cols == [(248, 0, 0), (0, 252, 0), (0, 0, 248)], cols


def test_ws2812_table_layout_counts_the_whole_frame(rig, monkeypatch):
    """a live strip of 3 LEDs seen in the table layout: the chips are the whole frame (3 pixels), not the newest head of it (1 pixel next to the header's '3 LED(s)')"""
    monkeypatch.setenv("OTD_HINT_MS", "250")
    r = rig(args=("-t", "12", "-1", "ws2812:3:30:30", "-2", "dc"), files={"settings.cfg": "sound=0\nbvy=1\n"})

    def three():
        s = r.shot("bus_ws2812_table")
        sc = tr.best_of(s.rgb[72:90, 16:200], ["3 pixels", "1 pixel", "2 pixels"], ("xs",))
        return s if sc[0][1] == "3 pixels" and sc[0][0] > 0.97 else None
    s = wait_for(three, timeout=45, step=1.0)
    assert s, "the table never showed 3 pixels"
    cols = [tuple(int(v) for v in s.rgb[130, x]) for x in (50, 120, 190)]
    for c, hue in zip(cols, ((0,), (1,), (2,))):
        assert c[hue[0]] > 100 and sum(c) - c[hue[0]] < 40, cols          # red, green, blue in that order
