"""End-to-end, the claims of the screen about the signal: the KEY FACT card (frequency, shape, size), the SHAPE card and the signal-quality line, read from the
picture, against what was fed in."""
import re

import pytest

from e2e import displayjudge as dj, textread as tr
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401

TOAST = (352, 374, 644, 426)


def toast_lines(s):
    return [x.text for x in tr.read_lines(s.rgb[TOAST[1]:TOAST[3], TOAST[0]:TOAST[2]], max_lines=3, max_gap=14)]


FACT = re.compile(r"^(?:CH(\d) )?([\d.]+ [kM]?Hz) (sine|square), ([\d.]+ m?V)pp")


@pytest.mark.parametrize("src,freq,shape,vpp,tb", [
    ("sine:10000:75", 10e3, "sine", 6.0, 14),
    ("sine:1000:75", 1e3, "sine", 6.0, 16),
    ("sine:50000:40", 50e3, "sine", 3.2, 12),
    ("square:1000:60", 1e3, "square", 4.8, 16),
    ("pwm:5000:60:0.25", 5e3, "square", 4.8, 16),
    ("square:20000:30", 20e3, "square", 2.4, 13),
])
def test_key_fact_card_states_the_signal(rig, src, freq, shape, vpp, tb):
    r = rig(args=("-t", str(tb), "-1", src, "-2", "dc:0"))
    r.settle(5.0)
    s = r.shot("keyfact_" + src.replace(":", "_"))
    ls = toast_lines(s)
    assert ls[0].startswith("KEY FACT"), ls
    m = FACT.match(tr.norm(ls[1]).replace("  ·", "").strip())
    assert m, ls
    f, v = dj.parse_quantity(m.group(2)), dj.parse_quantity(m.group(4) + "")
    assert m.group(3) == shape
    assert f.value == pytest.approx(freq, abs=0.5 * f.lsd + 0.002 * freq), (f.text, freq)
    assert v.value == pytest.approx(vpp, abs=0.5 * v.lsd + 0.02), (v.text, vpp)
    # the same claim on the cards and in the trace
    cards = {c.label: c for c in s.cards}
    assert cards["CH1 SHAPE"].value.lower() == shape
    assert cards["CH1 FREQ"].qty.value == pytest.approx(freq, rel=0.003)


def test_key_fact_for_two_channels(rig):
    r = rig(args=("-t", "16", "-1", "sine:2000:40:20", "-2", "sine:2000:20"))
    r.settle(5.0)
    ls = toast_lines(r.shot("keyfact_two"))
    assert ls[0].startswith("KEY FACT") and "CH1 + CH2" in ls[0], ls
    assert tr.norm(ls[1]).startswith("CH1 2.000 kHz sine, 3.20 Vpp") and tr.norm(ls[2]).startswith("CH2 2.000 kHz sine, 1.60 Vpp"), ls


def test_signal_quality_noise_figure(rig):
    """uniform noise of +-20 counts (0.462 V rms, 1.6 V pk-pk): the quality card names its rms (an estimator from the 4th difference: some per cent off)
    and the PK-PK card shows the real swing"""
    r = rig(args=("-t", "16", "-1", "noise:20", "-2", "dc:0"))
    r.settle(5.0)
    seen = []

    def quality():
        s = r.shot("noise_quality")
        ls = toast_lines(s)
        seen.append(ls)
        return (s, ls) if ls and ls[0].startswith("SIGNAL QUALITY") else None
    got = wait_for(quality, timeout=40, step=1.0)             # the card takes turns with the KEY FACT card
    assert got, seen
    s, ls = got
    txt = " ".join(ls)
    m = re.search(r"noise (\d+(?:\.\d+)?) (mV|V) rms", txt)
    assert m, ls
    got = float(m.group(1)) * (1e-3 if m.group(2) == "mV" else 1.0)
    assert got == pytest.approx(20 / 3 ** 0.5 * 0.04, rel=0.12), (m.group(0), 20 / 3 ** 0.5 * 0.04)
    pp = next(c for c in s.cards if c.label == "CH1 PK-PK").qty
    assert pp.value == pytest.approx(1.6, abs=0.1)


@pytest.mark.parametrize("src", ["gauss:24:0", "noise:20"])
def test_noise_has_no_frequency(rig, src):
    """random crossings of the middle level are not a period: the FREQ card says so instead of a number like 173 kHz, and no KEY FACT claims a frequency"""
    r = rig(args=("-t", "15", "-1", src, "-2", "dc:0"))
    r.settle(6.0)
    s = r.shot("noise_freq_" + src.split(":")[0])
    f = next(c for c in s.cards if c.label == "CH1 FREQ")
    assert f.qty is None and "no period" in f.sub.lower() or f.value.strip() in ("-", "—"), (f.value, f.sub)
    assert not any(re.search(r"\d\s*[kM]?Hz", x) for x in toast_lines(s)), toast_lines(s)
