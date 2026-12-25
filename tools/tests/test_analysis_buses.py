"""Bus detection and decoders on synthetic records (8-bit, noise, spikes), including partial telegrams."""
import numpy as np
import pytest

import analysis_synth as S
from analysis import buses
from analysis import can as canmod
from analysis import dmx as dmxmod
from analysis import i2c as i2cmod
from analysis import onewire as owmod
from analysis import spi as spimod
from analysis import uart as uartmod
from analysis import ws2812 as wsmod


def best(res, source):
    lst = res[source]
    assert lst, f"nothing detected on {source}"
    return lst[0]


# UART
@pytest.mark.parametrize("period", [500.0, 2000.0])
def test_uart_115200_text(period):
    x = S.uart_record("Hello, World!\r\n", 115200, period, r=S.rng(1))
    r = uartmod.decode_uart(x, period)
    assert r is not None
    assert r.text == "Hello, World!\\r\\n"
    assert r.params["baud"] == 115200 and r.params["format"] == "8N1"
    assert r.confidence > 0.9
    assert not r.partial


@pytest.mark.parametrize("baud,period", [(9600, 20000.0), (57600, 2000.0), (19200, 10000.0)])
def test_uart_other_rates(baud, period):
    x = S.uart_record("OpenTrace", baud, period, r=S.rng(2))
    r = uartmod.decode_uart(x, period)
    assert r is not None and r.text == "OpenTrace" and r.params["baud"] == baud


def test_uart_formats():
    for kw, fmt in ((dict(parity="E"), "8E1"), (dict(parity="O"), "8O1"), (dict(stop=2), "8N2"), (dict(nbits=7, parity="E"), "7E1")):
        x = S.uart_record("Test123", 115200, 1000.0, r=S.rng(3), **kw)
        r = uartmod.decode_uart(x, 1000.0)
        assert r is not None, fmt
        assert r.params["format"] == fmt, (fmt, r)
        assert r.text == "Test123"


def test_uart_rs232_inverted_levels():
    x = S.uart_record("Hi!", 9600, 20000.0, r=S.rng(4), invert=True, lo=-60, hi=60)
    r = uartmod.decode_uart(x, 20000.0)
    assert r.text == "Hi!"
    assert "RS-232" in r.variant and r.params["idle_low"]


def test_uart_fast_baud_at_100msps():
    # 1 Mbaud is 100 samples per bit at 100 MS/s: 4064 samples cover about 40 bits = 4 characters
    x = S.uart_record("ABCDEF", 1_000_000, 10.0, r=S.rng(5), t0_ns=1000.0, idle_before=3)
    r = uartmod.decode_uart(x, 10.0)
    assert r is not None
    assert r.partial
    assert r.text.startswith("ABC")
    assert r.params["baud"] == 1_000_000


def test_uart_115200_at_100msps_is_reported_as_partial_not_invented():
    x = S.uart_record("Hello", 115200, 10.0, r=S.rng(6), t0_ns=-20e3)
    res = uartmod.decode_uart(x, 10.0)
    # 40 us hold 4.7 bit times: no complete character, whatever comes back must be partial and low confidence
    if res is not None:
        assert res.partial
        assert res.confidence < 0.4
        assert res.text == ""


def test_uart_record_cut_in_the_middle():
    # trigger on a character in the middle of a stream: the record starts inside a character
    msg = "The quick brown fox jumps over the lazy dog. " * 3
    x = S.uart_record(msg, 115200, 2000.0, r=S.rng(7), idle_before=3)
    r = uartmod.decode_uart(x, 2000.0)
    assert r.partial
    assert r.text.startswith("The quick") and r.text in msg
    x2 = S.uart_record(msg, 115200, 2000.0, r=S.rng(7), idle_before=3, lead_bits=100)
    r2 = uartmod.decode_uart(x2, 2000.0)
    assert r2.partial
    assert r2.confidence > 0.6
    assert r2.text and r2.text in msg


def test_uart_not_confused_with_square_wave():
    tg = [i * 8680.0 for i in range(1, 400)]
    x = S.to_adc(S.toggles_render(False, tg, -40, 40, 1000.0), S.rng(8))
    res = buses.detect_buses(x, None, 1000.0)
    for r in res["ch1"]:
        if r.protocol == "UART":
            assert r.confidence < 0.4


# CAN
@pytest.mark.parametrize("rate,period", [(125000, 1000.0), (250000, 400.0), (500000, 200.0), (1000000, 100.0)])
def test_can_rates(rate, period):
    frames = [(0x1A3, bytes([1, 2, 3, 0xFF, 0x55, 0xAA, 0x10, 0x00])), (0x7FF, b"\x01")]
    x = S.can_record(frames, rate, period, t0_ns=60 * 1e9 / rate, r=S.rng(1))
    r = canmod.decode_can(x, period)
    assert r is not None
    assert r.protocol == "CAN"
    assert r.params["bitrate"] == rate
    assert r.confidence > 0.9
    ok = [f for f in r.frames if f.ok]
    assert len(ok) == 2
    assert ok[0].ident == 0x1A3 and ok[0].data == bytes([1, 2, 3, 0xFF, 0x55, 0xAA, 0x10, 0x00])
    assert ok[0].ack and ok[0].crc_ok and ok[0].crc_rx == ok[0].crc_calc
    assert ok[0].stuff_bits > 0
    assert any(f"CRC ok at {S_rate}" in s for s in r.reasons for S_rate in [{125000: "125 kbit/s", 250000: "250 kbit/s",
                                                                            500000: "500 kbit/s", 1000000: "1 Mbit/s"}[rate]])
    assert not r.partial


def test_can_extended_rtr_and_noack():
    frames = [(0x1ABCDEF, bytes([1, 2, 3]), dict(ext=True)), (0x123, b"", dict(rtr=True)), (0x55, b"\xAA", dict(ack=False))]
    x = S.can_record(frames, 500000, 200.0, t0_ns=30000, r=S.rng(2))
    r = canmod.decode_can(x, 200.0)
    ok = [f for f in r.frames if f.ok]
    assert len(ok) == 3
    assert ok[0].extended and ok[0].ident == 0x1ABCDEF
    assert ok[1].rtr and ok[1].data == b""
    assert ok[2].ack is False


def test_can_bad_crc_is_flagged():
    x = S.can_record([(0x1A3, bytes(range(8)), dict(bad_crc=True))], 500000, 200.0, t0_ns=30000, r=S.rng(3))
    r = canmod.decode_can(x, 200.0)
    assert r is not None and r.confidence < 0.5
    f = r.frames[0]
    assert f.ident == 0x1A3 and not f.crc_ok and f.crc_rx != f.crc_calc


def test_can_partial_frame():
    # record ends in the middle of the data field
    x = S.can_record([(0x1A3, bytes(range(8)))], 500000, 200.0, t0_ns=30000, r=S.rng(4))
    cut = x[:int((30000 + 70 * 2000) / 200.0)]
    r = canmod.decode_can(cut, 200.0)
    assert r is not None and r.partial
    assert r.frames[0].ident == 0x1A3 and not r.frames[0].complete
    assert r.confidence < 0.5


def test_can_differential_pair_and_autodetect():
    h, l = S.can_record([(0x1A3, bytes([9, 8, 7]))], 500000, 200.0, t0_ns=40000, r=S.rng(5), differential=True)
    res = buses.detect_buses(h, l, 200.0)
    top = best(res, "pair")
    assert top.protocol == "CAN" and top.params["bitrate"] == 500000 and top.frames[0].ident == 0x1A3
    # single wire RX on CH1
    x = S.can_record([(0x1A3, bytes([9, 8, 7]))], 500000, 200.0, t0_ns=40000, r=S.rng(5))
    res = buses.detect_buses(x, None, 200.0)
    assert best(res, "ch1").protocol == "CAN"


# WS2812
PIX = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (16, 32, 64), (255, 255, 255), (1, 2, 3)]


@pytest.mark.parametrize("period", [10.0, 50.0, 100.0])
def test_ws2812_pixels(period):
    lead = 60000.0 if period > 10 else 4000.0      # at 100 MS/s the record is only 40 us: reset gap not visible
    x = S.ws2812_record(PIX, period, lead_ns=lead, r=S.rng(1))
    r = wsmod.decode_ws2812(x, period)
    assert r is not None and r.protocol == "WS2812"
    px = r.params["pixels"]
    if period == 10.0:
        assert r.partial                        # 40 us hold only about 1 LED
    else:
        assert px[:len(PIX)] == PIX[:len(px)]
        assert len(px) >= 6 or r.partial
    assert r.confidence > 0.8
    assert abs(r.params["bit_period_ns"] - 1250) < 40


def test_ws2812_full_frame_not_partial():
    x = S.ws2812_record(PIX[:4], 100.0, lead_ns=60000.0, r=S.rng(2))
    r = wsmod.decode_ws2812(x, 100.0)
    assert r.params["pixels"] == PIX[:4]
    assert not r.partial
    assert r.frames[0].aligned and r.frames[0].complete


def test_ws2812_two_frames_and_autodetect():
    x = S.ws2812_record(PIX[:3], 100.0, lead_ns=20000.0, r=S.rng(3), frames=2)
    res = buses.detect_buses(x, None, 100.0)
    top = best(res, "ch1")
    assert top.protocol == "WS2812"
    assert len(top.frames) == 2 and top.frames[0].pixels == PIX[:3]


def test_ws2812_order_rgb():
    x = S.ws2812_record(PIX[:3], 100.0, lead_ns=60000.0, r=S.rng(4), order="RGB")
    r = wsmod.decode_ws2812(x, 100.0, order="RGB")
    assert r.params["pixels"] == PIX[:3]


# DMX512
def test_dmx_frame():
    slots = [(i * 7) % 256 for i in range(1, 120)]
    x = S.dmx_record(slots, 1000.0, t0_ns=100e3, r=S.rng(1))
    r = dmxmod.decode_dmx(x, 1000.0)
    assert r is not None and r.protocol == "DMX512"
    assert r.params["start_code"] == 0
    assert r.params["slots"] == slots[:len(r.params["slots"])] and len(r.params["slots"]) > 80
    assert 95 < r.params["break_us"] < 105 and 10 < r.params["mab_us"] < 14
    assert r.partial                              # a full universe does not fit
    assert r.confidence > 0.9


def test_dmx_wins_over_uart_and_differential():
    slots = list(range(1, 60))
    a, b = S.dmx_record(slots, 500.0, t0_ns=100e3, r=S.rng(2), differential=True)
    res = buses.detect_buses(a, b, 500.0)
    allr = buses.flat(res)
    assert allr[0].protocol == "DMX512"
    uart = [r for r in allr if r.protocol == "UART"]
    assert all(u.confidence < allr[0].confidence for u in uart)


def test_dmx_start_code_rdm_and_short_break_flag():
    x = S.dmx_record([1, 2, 3, 4], 1000.0, t0_ns=100e3, r=S.rng(3), start_code=0xCC, break_us=60)
    r = dmxmod.decode_dmx(x, 1000.0)
    assert r.params["start_code"] == 0xCC
    assert any("out of spec" in s for s in r.reasons)


# I2C
TX = [(0x3C, 0, [0x00, 0xAF], True, [True, True]), (0x68, 1, [0x0A, 0x1C], True, [True, False])]


@pytest.mark.parametrize("hz,period", [(100e3, 1000.0), (400e3, 200.0)])
@pytest.mark.parametrize("swap", [False, True])
def test_i2c(hz, period, swap):
    sda, scl = S.i2c_record(TX, hz, period, t0_ns=20000, r=S.rng(1))
    a, b = (scl, sda) if swap else (sda, scl)
    r = i2cmod.decode_i2c(a, b, period)
    assert r is not None and r.protocol == "I2C"
    t = r.frames
    assert (t[0].addr, t[0].rw, t[0].addr_ack) == (0x3C, 0, True)
    assert [d for d, _ in t[0].data] == [0x00, 0xAF]
    assert (t[1].addr, t[1].rw) == (0x68, 1)
    assert [d for d, _ in t[1].data] == [0x0A, 0x1C]
    assert [k for _, k in t[1].data] == [True, False]
    assert abs(r.params["scl_hz"] - hz) / hz < 0.05
    assert r.confidence > 0.8
    assert "SDA" in r.params["order"]


def test_i2c_nak_and_autodetect_over_spi_uart():
    tx = [(0x50, 0, [1], False, [])]
    sda, scl = S.i2c_record(tx + TX, 100e3, 1000.0, t0_ns=20000, r=S.rng(2))
    res = buses.detect_buses(sda, scl, 1000.0)
    top = buses.flat(res)[0]
    assert top.protocol == "I2C"
    assert top.frames[0].addr_ack is False
    assert top.params["addresses"] == [0x3C, 0x50, 0x68]


def test_i2c_partial_record():
    sda, scl = S.i2c_record(TX, 100e3, 1000.0, t0_ns=20000, r=S.rng(3))
    n_cut = int(20000 / 1000 + 160)           # ends in the middle of the first transaction
    sda[n_cut:] = 60
    scl[n_cut:] = 60
    r = i2cmod.decode_i2c(sda, scl, 1000.0)
    assert r is not None and r.partial


# SPI
@pytest.mark.parametrize("mode", [0, 1, 2, 3])
@pytest.mark.parametrize("swap", [False, True])
def test_spi_modes(mode, swap):
    words = [0x9F, 0x00, 0xA5, 0x3C]
    clk, dat = S.spi_record(words, 1e6, 100.0, mode=mode, t0_ns=20000, r=S.rng(mode + 1))
    a, b = (dat, clk) if swap else (clk, dat)
    r = spimod.decode_spi(a, b, 100.0)
    assert r is not None and r.protocol == "SPI"
    assert r.params["mode"] == mode, r
    got = b"".join(bu.data for bu in r.frames)
    assert got == bytes(words)
    assert abs(r.params["clock_hz"] - 1e6) / 1e6 < 0.05
    assert r.confidence > 0.8


def test_spi_16bit_word_and_autodetect():
    clk, dat = S.spi_record([0xABCD, 0x1234], 2e6, 50.0, mode=0, t0_ns=10000, bits_per_word=16, r=S.rng(1))
    res = buses.detect_buses(clk, dat, 50.0)
    top = buses.flat(res)[0]
    assert top.protocol == "SPI"
    assert b"".join(b.data for b in top.frames) == bytes([0xAB, 0xCD, 0x12, 0x34])


# 1-Wire
def test_onewire():
    x = S.onewire_record([0xCC, 0x44, 0x28], 2000.0, t0_ns=50000, r=S.rng(1))
    r = owmod.decode_onewire(x, 2000.0)
    assert r is not None and r.protocol == "1-Wire"
    assert r.params["bytes"] == [0xCC, 0x44, 0x28]
    assert "SKIP ROM" in r.text
    assert r.confidence > 0.8


# no confusion between the buses
def top_of(x, y, period):
    return buses.flat(buses.detect_buses(x, y, period))[0]


def test_ranking_picks_the_right_protocol():
    assert top_of(S.uart_record("Hello", 115200, 2000.0, r=S.rng(1)), None, 2000.0).protocol == "UART"
    assert top_of(S.can_record([(0x1A3, b"\x01\x02")], 500000, 200.0, t0_ns=30000, r=S.rng(1)), None, 200.0).protocol == "CAN"
    assert top_of(S.ws2812_record(PIX, 100.0, r=S.rng(1)), None, 100.0).protocol == "WS2812"
    assert top_of(S.dmx_record([1, 2, 3, 4, 5], 1000.0, t0_ns=100e3, r=S.rng(1)), None, 1000.0).protocol == "DMX512"
    sda, scl = S.i2c_record(TX, 100e3, 1000.0, t0_ns=20000, r=S.rng(1))
    assert top_of(sda, scl, 1000.0).protocol == "I2C"
    clk, dat = S.spi_record([0x9F, 0x00, 0xA5], 1e6, 100.0, mode=0, t0_ns=20000, r=S.rng(1))
    assert top_of(clk, dat, 100.0).protocol == "SPI"


def test_plain_sine_and_noise_have_no_bus():
    r = S.rng(1)
    for x in (S.to_adc(S.sine(10e3, 50, 1000.0), r), S.to_adc(r.normal(0, 15, S.N), r), S.to_adc(np.zeros(S.N), r)):
        for lst in buses.detect_buses(x, None, 1000.0).values():
            assert not [q for q in lst if q.confidence >= 0.4]
