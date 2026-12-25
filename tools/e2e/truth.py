"""What a signal of the simulation really is, from its specification alone (target/otd/hw_sim.c): the numbers the display must agree with.
A source "sine:10000:75:5" is 10 kHz, 75 counts of amplitude (150 counts peak to peak), offset 5 counts. One count is 40 mV at the default range
(100 mV/div and probe 10x: 25 counts = 1 V per division); the physical voltage of a source does not change with the range."""
from dataclasses import dataclass

import tbtrig

V_PER_COUNT = 0.040                    # at probe 10x: the source is defined as the signal at the default range
COUNTS_PER_DIV = 25


@dataclass
class Src:
    kind: str
    f: float = 0.0
    amp: float = 0.0
    off: float = 0.0
    duty: float = 0.5

    @classmethod
    def parse(cls, spec):
        p = spec.split(":")
        kind = p[0]
        defaults = {"sine": (10000, 75, 0), "square": (1000, 60, 0), "pwm": (5000, 60, 0), "dc": (0, 0, 30)}.get(kind, (0, 0, 0))
        vals = list(defaults)
        if kind == "dc":
            if len(p) > 1:
                vals[2] = float(p[1])
        else:
            for i, t in enumerate(p[1:4]):
                vals[i] = float(t)
        s = cls(kind, *vals)
        if kind == "square":
            s.duty = 0.5
        if kind == "pwm":
            s.duty = float(p[4]) if len(p) > 4 else 0.25
        return s

    @property
    def vpp(self):
        """peak-to-peak voltage in volts at probe 10x"""
        return 2 * self.amp * V_PER_COUNT

    @property
    def mean_v(self):
        return self.off * V_PER_COUNT + (0.0 if self.kind in ("sine", "square") else 0.0)


def tdiv_s(tb):
    """seconds per division of time base index tb (200 samples per division)"""
    return 200 * tbtrig.sample_period_ns(tb) * 1e-9


def sample_rate(tb):
    return 1e9 / tbtrig.sample_period_ns(tb)
