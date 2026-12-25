"""The judge tested against pictures painted on purpose (tools/e2e/synth.py): it must find what is there, measure it correctly, notice when a picture lies
(wrong amplitude, wrong number, text on text) and stay quiet for a clean one. Without these the end-to-end tests would prove nothing."""
import math

import numpy as np
import pytest

from e2e import displayjudge as dj, synth, textread as tr


# text reader

@pytest.mark.parametrize("font,s", [("l", "10.000"), ("l", "6.00"), ("xs", "CH1 PK-PK"), ("s", "BW FULL"), ("xs", "2.5 MS/s"), ("l", "-12.5"), ("xl", "+0.00"),
                                    ("xs", "ac 2.11 V"), ("s", "stable"), ("l", "4.80")])
def test_reader_reads_what_was_painted(font, s):
    img = synth.blank()
    synth.draw_text(img, font, 30, 60, s, synth.TEXT)
    r = tr.read_text(img[20:80, 10:300])
    assert tr.norm(r.text) == s, r.text
    assert r.coverage > 0.95


def test_reader_does_not_invent_text_in_an_empty_region():
    r = tr.read_text(synth.blank()[100:140, 100:300])
    assert r.text == "" and not r.ink


def test_reader_sees_a_changed_digit():
    """the point of the exercise: '6.00' and '6.80' must not read alike"""
    a, b = synth.blank(), synth.blank()
    synth.draw_text(a, "l", 20, 40, "6.00")
    synth.draw_text(b, "l", 20, 40, "6.80")
    assert tr.read_text(a[10:60, 10:200]).text == "6.00" and tr.read_text(b[10:60, 10:200]).text == "6.80"


def test_reader_flags_text_on_text():
    """two strings drawn over each other must not read as a clean string: low coverage"""
    img = synth.blank()
    synth.draw_text(img, "l", 20, 40, "10.000")
    synth.draw_text(img, "l", 28, 41, "88.888")
    r = tr.read_text(img[10:60, 10:200])
    assert r.coverage < 0.9 or tr.norm(r.text) not in ("10.000", "88.888")


def test_collision_metric_flags_touching_text_and_not_clean_text():
    clean, hit = synth.blank(), synth.blank()
    for img, dx, base in ((clean, 90, 29), (hit, 45, 33)):
        synth.draw_text(img, "l", 20, 40, "400")
        synth.draw_text(img, "sb", 20 + 39 + 3, 40, "ms")
        synth.draw_text(img, "xs", 20 + dx, base, "500 kS/s")      # the stack text above: far right (clean) or right on top of the unit (touching)
    def touching(img):
        r = tr.read_lines(img[5:60, 10:250], first_charset=tr.VALUE_CHARS, max_lines=1, max_gap=7)[0]
        return r.touching
    assert touching(clean) <= 3
    assert touching(hit) > 3


def test_find_text_tells_neighbours_apart():
    img = synth.blank()
    synth.draw_text(img, "xs", 20, 20, "BW FULL")
    sc = tr.best_of(img[5:30, 5:150], ["BW FULL", "BW 20M", "BW OFF", "DC 10x"], ("xs",))
    assert sc[0][1] == "BW FULL" and sc[0][0] > 0.97 and sc[1][0] < 0.9


# scope picture

def sine(freq_div, amp_div):
    return lambda x: -amp_div * 50 * math.sin(2 * math.pi * freq_div * x / 40.0)


def test_judge_finds_frame_grid_and_trace_of_a_painted_scope():
    img = synth.scope(sine(0.8, 3.0))
    s = dj.Screen(rgb=img)
    assert (s.frame.x0, s.frame.y0, s.frame.w, s.frame.h) == (14, 36, 640, 400)
    g = s.grid
    assert (g.px_x, g.px_y, round(g.nx), round(g.ny)) == (40.0, 50.0, 16, 8)
    assert s.colors["1"] == synth.CH1 and s.colors["2"] == synth.CH2
    assert s.markers["zero1"] == pytest.approx(236, abs=1) and s.markers["trig_x"] == pytest.approx(334, abs=1)
    st = s.stats(1)
    assert st.freq_div == pytest.approx(0.8, rel=0.02)
    assert st.vpp_div == pytest.approx(6.0, abs=0.05)


@pytest.mark.parametrize("freq,amp", [(0.8, 3.0), (0.25, 1.5), (1.6, 2.0), (0.4, 3.5)])
def test_judge_measures_what_was_painted(freq, amp):
    st = dj.Screen(rgb=synth.scope(sine(freq, amp))).stats(1)
    assert st.vpp_div == pytest.approx(2 * amp, abs=0.06)
    assert st.freq_div == pytest.approx(freq, rel=0.03)


def test_judge_notices_a_wrong_picture():
    """the screen claims 1.0 V per division and a 6 V amplitude: a picture with 20 % more height must read as 20 % more, not as the expected value"""
    good = dj.Screen(rgb=synth.scope(sine(0.8, 3.0))).stats(1)
    bad = dj.Screen(rgb=synth.scope(sine(0.8, 3.6))).stats(1)
    assert bad.vpp_div / good.vpp_div == pytest.approx(1.2, rel=0.02)
    wrong_freq = dj.Screen(rgb=synth.scope(sine(1.0, 3.0))).stats(1)
    assert wrong_freq.freq_div / good.freq_div == pytest.approx(1.25, rel=0.04)


def test_square_wave_edges_and_duty():
    def sq(x):
        return -100 if (x / 40.0 * 0.5) % 1.0 < 0.25 else 100                 # 0.5 cycles per division, 25 % high
    s = dj.Screen(rgb=synth.scope(sq))
    st = s.stats(1)
    assert st.vpp_div == pytest.approx(4.0, abs=0.06)
    assert st.period_div() == pytest.approx(2.0, rel=0.03)
    assert st.high_div() == pytest.approx(0.5, rel=0.1)


def test_judge_rejects_a_picture_that_is_no_scope():
    with pytest.raises(AssertionError):
        dj.Screen(rgb=synth.blank()).frame


def test_quantity_parser():
    q = dj.parse_quantity("10.000 kHz")
    assert (q.value, q.unit, q.decimals, q.lsd) == (10000.0, "Hz", 3, 1.0)
    assert dj.parse_quantity("-800 mV").value == pytest.approx(-0.8)
    assert dj.parse_quantity("80 µs").value == pytest.approx(80e-6)
    assert dj.parse_quantity("2.5 MS/s").value == pytest.approx(2.5e6)
    assert dj.parse_quantity("50.1 %").value == 50.1
    assert dj.parse_quantity("SINE") is None and dj.parse_quantity("- Hz") is None


def test_confirm_rejects_a_one_digit_variation_at_the_same_place():
    img = synth.blank()
    synth.draw_text(img, "l", 20, 40, "0x49")
    reg = img[10:60, 10:200]
    sc, alt, altname, _ = tr.confirm(reg, "0x48")
    sc2, alt2, altname2, _ = tr.confirm(reg, "0x49")
    assert alt > sc and altname == "0x49"                  # the picture says 0x49: claiming 0x48 loses against its own variation
    assert sc2 >= alt2
