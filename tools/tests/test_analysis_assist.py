"""Insight cards and the automatic timebase suggestion."""
import numpy as np
import pytest

import analysis_synth as S
from analysis import analyze, assist, signal as sg


def cards(c1, c2, period, **kw):
    cap = assist.analyze_capture(c1, c2, period, **kw)
    return cap, assist.build_insights(cap)


def by_id(ins, suffix):
    out = [i for i in ins if i.id.endswith(suffix)]
    assert out, [i.id for i in ins]
    return out[0]


def test_timebase_table_matches_firmware_formula():
    # docs/ui/ui_concept.md 11.1 and tools/tbtrig.py
    expect = {9: 10, 10: 20, 11: 40, 12: 100, 13: 200, 14: 400, 15: 1000, 16: 2000, 17: 4000, 18: 10000,
              19: 20000, 20: 40000, 21: 100000, 22: 200000}
    for i, p in expect.items():
        assert assist.tb_sample_period_ns(i) == p, i


def test_ringing_card_has_trigger_and_zoom():
    period = 10.0
    tg = []
    for k in range(40):
        tg += [1000 + k * 4000.0, 3000 + k * 4000.0]
    v = S.add_ringing(S.toggles_render(False, tg, -50, 50, period), tg, False, 100, period, 0.0, 8.2e6, 0.38)
    cap, ins = cards(S.to_adc(v, S.rng(1)), None, period, index=9)
    c = by_id(ins, "ringing")
    assert "8.2" in c.title and "MHz" in c.title and ("38" in c.title or "39" in c.title or "40" in c.title or "37" in c.title)
    assert "overshoot" in c.title
    a = c.action
    assert a["trigger"]["mode"] == "edge" and a["trigger"]["source"] == "CH1"
    assert a["trigger"]["slope"] in ("rise", "fall")
    assert abs(a["trigger"]["level_counts"]) <= 3
    assert a["timebase_index"] == 9                      # keeps 100 MS/s: 12 samples per cycle
    z = a["zoom"]
    assert 2000 <= z["start"] <= 2022 and 16 <= z["length"] <= 120
    assert c.severity == "warn"
    d = c.to_dict()
    assert d["titel"] == c.title and d["zeilen"] == c.lines and d["aktion"] == c.action


def test_stable_frequency_card_and_timebase():
    x = S.to_adc(S.sine(10e3, 50, 400.0), S.rng(2))      # 400 ns/sample: 1.6 ms = 16 periods
    cap, ins = cards(x, None, 400.0, index=14)
    c = by_id(ins, "sine")
    assert "stable frequency 10.000 kHz" in c.title
    tb = c.action["timebase_index"]
    p = assist.tb_sample_period_ns(tb)
    assert 2 <= 4064 * p / 1e5 <= 5, (tb, p)
    assert c.severity == "good"


def test_uart_card():
    x = S.uart_record("Hello", 115200, 2000.0, r=S.rng(1))
    cap, ins = cards(x, None, 2000.0, index=16)
    c = ins[0]
    assert c.title == 'UART 115200 Bd 8N1: "Hello"'
    assert c.action["trigger"]["slope"] == "fall"
    tb = c.action["timebase_index"]
    assert 8680 / assist.tb_sample_period_ns(tb) >= 8
    assert 8680 / assist.tb_sample_period_ns(tb + 1) < 8


def test_can_card():
    x = S.can_record([(0x1A3, bytes([1, 2]))], 500000, 200.0, t0_ns=40000, r=S.rng(1))
    cap, ins = cards(x, None, 200.0, index=13)
    c = ins[0]
    assert c.title == "CAN 500 kbit/s ID 0x1A3"
    assert c.severity == "good"
    assert any("CRC ok at 500 kbit/s" in l for l in c.lines)
    assert assist.tb_sample_period_ns(c.action["timebase_index"]) <= 250


def test_i2c_and_spi_cards_trigger_on_the_right_channel():
    tx = [(0x3C, 0, [0x00, 0xAF], True, [True, True])]
    sda, scl = S.i2c_record(tx, 100e3, 1000.0, t0_ns=20000, r=S.rng(1))
    cap, ins = cards(scl, sda, 1000.0, index=15)          # swapped on purpose: CH1 = SCL
    c = ins[0]
    assert c.title.startswith("I2C 100 kHz") and "0x3C" in c.title
    assert c.action["trigger"]["source"] == "CH2" and c.action["trigger"]["slope"] == "fall"
    clk, dat = S.spi_record([0x9F, 0x00], 1e6, 100.0, mode=0, t0_ns=20000, r=S.rng(1))
    cap, ins = cards(clk, dat, 100.0, index=12)
    assert ins[0].title.startswith("SPI mode 0")
    assert ins[0].action["trigger"]["source"] == "CH1"


def test_ws2812_card_and_no_duplicate_signal_cards():
    x = S.ws2812_record([(255, 0, 0), (0, 255, 0)], 100.0, r=S.rng(1))
    cap, ins = cards(x, None, 100.0, index=12)
    assert ins[0].title.startswith("WS2812: 2 LED")
    assert not [i for i in ins if i.id.endswith(("burst", "pulse_coded", "digital"))]


def test_glitch_card_is_info_for_spikes():
    x = S.to_adc(S.sine(10e3, 50, 1000.0), S.rng(3), spike_rate=1 / 500.0)
    cap, ins = cards(x, None, 1000.0)
    g = by_id(ins, "glitches")
    assert g.severity == "info" and "outlier" in g.title


def test_dc_and_clipping_cards():
    cap, ins = cards(S.to_adc(np.full(S.N, 25.0), S.rng(1), spike_rate=0), None, 1000.0)
    assert ins[0].id == "ch1.dc" and "DC level" in ins[0].title
    x = np.clip(S.to_adc(S.sine(1e3, 300, 10000.0), S.rng(2), spike_rate=0).astype(int), -127, 127).astype(np.int8)
    cap, ins = cards(x, None, 10000.0)
    assert by_id(ins, "clipping").severity == "warn"


def test_every_card_serialises():
    import json
    x = S.uart_record("Hello", 115200, 2000.0, r=S.rng(1))
    cap, ins = cards(x, x, 2000.0)
    json.dumps([i.to_dict() for i in ins], default=float)


# suggest_timebase
@pytest.mark.parametrize("f", [50.0, 1e3, 10e3, 100e3])
def test_suggest_periods_visible(f):
    tb = assist.suggest_timebase({"period_ns": 1e9 / f})
    assert tb is not None
    assert 2 <= tb.periods_visible <= 5, tb
    assert tb.resolved


def test_suggest_fast_signal_is_limited_honestly():
    tb = assist.suggest_timebase({"period_ns": 400.0})      # 2.5 MHz: fastest record already holds 100 periods
    assert tb.index == 9 and tb.periods_visible > 5
    tb = assist.suggest_timebase({"period_ns": 20.0})       # 50 MHz: 2 samples per period
    assert tb.index == 9 and not tb.resolved


def test_suggest_from_signal_info():
    x = S.to_adc(S.sine(100e3, 50, 100.0), S.rng(1))
    info = analyze(x, 100.0)                              # 40 periods at 100 ns: a faster timebase shows fewer
    tb = assist.suggest_timebase(info)
    assert 2 <= tb.periods_visible <= 5 and tb.index == 9
    assert tb.sample_period_ns == assist.tb_sample_period_ns(tb.index)


def test_suggest_bit_and_packet():
    tb = assist.suggest_timebase({"bit_ns": 8680.0})
    assert 8680 / tb.sample_period_ns >= 8 and tb.index == 15           # 1 us per sample
    tb = assist.suggest_timebase({"bit_ns": 8680.0, "packet_ns": 2.2e6})
    assert tb.index == 16 and not tb.fits is False or tb.fits
    tb = assist.suggest_timebase({"packet_ns": 300e3})
    assert tb.fits and 4064 * tb.sample_period_ns >= 360e3
    assert 4064 * assist.tb_sample_period_ns(tb.index - 1) < 360e3        # fastest that fits
    tb = assist.suggest_timebase({"bit_ns": 20.0})
    assert tb.index == 9 and tb.samples_per_bit == 2.0 and not tb.resolved
    assert assist.suggest_timebase({}) is None


def test_suggest_ringing_keeps_or_speeds_up():
    tb = assist.suggest_timebase({"feature_ns": 122.0, "window_ns": 300.0}, current_index=12)
    assert tb.index == 10 or tb.index == 9
    tb = assist.suggest_timebase({"feature_ns": 5000.0}, current_index=12)
    assert tb.index == 12
