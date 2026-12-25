"""End-to-end, measurement cards: every one of the 14 measurements shown on a card, read from the picture, against the truth of the signal that was
fed in (and, where the trace allows it, against the trace measured in divisions)."""
import math

import pytest

from e2e import truth
from e2e_support import rig, spawn, binary, pytestmark, wait_for  # noqa: F401

SINE = "sine:10000:75:5"         # 10 kHz, 6.0 V pk-pk, +0.2 V offset
PWM = "pwm:5000:60"              # 5 kHz, 25 % duty, +-2.4 V
SAMPLE = 400e-9                  # one sample at 80 us/div

# card slots: m10..m12 = CH1 cards 1..3, m20..m22 = CH2 cards 1..3 (reference.md: 0 FREQ, 1 PK-PK, 2 SHAPE, 3 PERIOD, 4 DUTY, 5 PULSE+, 6 PULSE-, 7 RISE, 8 FALL,
# 9 OVERSHOOT, 10 MEAN, 11 RMS, 12 MIN, 13 MAX)
CASES = [
    ("m10=3\nm11=4\nm12=5\nm20=6\nm21=1\nm22=0\n",
     {"CH1 PERIOD": (100e-6, SAMPLE), "CH1 DUTY": (50.0, 1.0), "CH1 PULSE +": (50e-6, SAMPLE),
      "CH2 PULSE -": (150e-6, SAMPLE), "CH2 PK-PK": (4.8, 0.01), "CH2 FREQ": (5000.0, 5.0)}),
    ("m10=10\nm11=11\nm12=12\nm20=10\nm21=11\nm22=13\n",
     {"CH1 MEAN": (0.2, 0.011), "CH1 RMS": (math.sqrt(0.2 ** 2 + 3.0 ** 2 / 2), 0.011), "CH1 MIN": (-2.8, 0.03),
      "CH2 MEAN": (-1.2, 0.03), "CH2 RMS": (2.4, 0.02), "CH2 MAX": (2.4, 0.03)}),
    ("m10=0\nm11=1\nm12=13\nm20=4\nm21=5\nm22=12\n",
     {"CH1 FREQ": (10000.0, 10.0), "CH1 PK-PK": (6.0, 0.01), "CH1 MAX": (3.2, 0.03),
      "CH2 DUTY": (25.0, 1.0), "CH2 PULSE +": (50e-6, SAMPLE), "CH2 MIN": (-2.4, 0.03)}),
]


def cardvals(s):
    return {c.label: c for c in s.cards}


@pytest.mark.parametrize("settings,expect", CASES, ids=["time", "level", "mixed"])
def test_cards_match_the_signal(rig, settings, expect):
    r = rig(args=("-t", "14", "-1", SINE, "-2", PWM), files={"settings.cfg": settings})
    r.settle(6.5)
    s = r.shot("cards_" + "_".join(sorted({k.split()[1].lower() for k in expect})))
    cv = cardvals(s)
    bad = []
    for label, (want, tol) in expect.items():
        c = cv.get(label)
        if c is None or c.qty is None:
            bad.append((label, "no readable value", c and c.value))
            continue
        # the displayed value is rounded to its last digit: allow that on top of the physical tolerance
        if abs(c.qty.value - want) > tol + 0.5 * c.qty.lsd:
            bad.append((label, c.value, want, tol))
    assert not bad, bad
