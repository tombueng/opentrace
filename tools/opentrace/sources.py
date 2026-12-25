"""Synthetic signal sources for the simulator.

Every source is a function of absolute time (ns) returning "analog" counts (25 counts = 1 division) for
CH1 and CH2.  The simulator samples it on the device's sample grid, adds noise and spikes and quantises to
int8 (see transport.SimTransport).  Framed sources (uart, can, dmx, i2c, spi, ws2812, onewire) repeat one
message every ``frame_ns``; the simulator arms inside the idle gap, like a start-of-frame trigger would.
"""
from __future__ import annotations

import ast

import numpy as np

CLIP = 127.0


def _nrz_toggles(bits, bit_ns, t0, init=1):
    tg, cur = [], init
    for k, b in enumerate(bits):
        if b != cur:
            tg.append(t0 + k * bit_ns)
            cur = b
    return tg


def _uart_bits(data, nbits=8, parity="N", stop=1):
    bits = []
    for byte in data:
        d = [(byte >> i) & 1 for i in range(nbits)]
        fr = [0] + d
        if parity in "EO":
            p = sum(d) & 1
            fr.append(p if parity == "E" else p ^ 1)
        bits += fr + [1] * stop
    return bits


def _crc15(bits):
    crc = 0
    for b in bits:
        nxt = b ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if nxt:
            crc ^= 0x4599
    return crc


def _stuff(bits):
    out, run, last = [], 0, None
    for b in bits:
        out.append(b)
        if b == last:
            run += 1
        else:
            run, last = 1, b
        if run == 5:
            out.append(1 - b)
            last, run = 1 - b, 1
    return out


def can_frame_bits(ident, data, ext=False, rtr=False, ack=True):
    bits = [0]
    if not ext:
        bits += [(ident >> (10 - i)) & 1 for i in range(11)] + [1 if rtr else 0, 0, 0]
    else:
        bits += [(ident >> (28 - i)) & 1 for i in range(11)] + [1, 1]
        bits += [(ident >> (17 - i)) & 1 for i in range(18)] + [1 if rtr else 0, 0, 0]
    bits += [(len(data) >> (3 - i)) & 1 for i in range(4)]
    for byte in data:
        bits += [(byte >> (7 - i)) & 1 for i in range(8)]
    c = _crc15(bits)
    bits += [(c >> (14 - i)) & 1 for i in range(15)]
    return _stuff(bits) + [1, 0 if ack else 1, 1] + [1] * 10


def render_logic(phase, toggles, init, lo, hi, rise_ns):
    """Two-level waveform with linear edges: value ``lo`` for logic 0, ``hi`` for logic 1."""
    tg = np.asarray(toggles, dtype=float)
    if len(tg) == 0:
        return np.full(len(phase), hi if init else lo, dtype=float)
    if len(tg) > 1:
        rise_ns = min(rise_ns, 0.9 * float(np.min(np.diff(tg))))
    h = rise_ns / 2
    m = len(tg)
    xs = np.empty(2 * m + 2)
    ys = np.empty(2 * m + 2)
    xs[0], xs[-1] = -1e30, 1e30
    xs[1:-1:2], xs[2:-1:2] = tg - h, tg + h
    lv = (init + np.arange(m + 1)) % 2                       # level before toggle k, after the last toggle
    ys[0] = lv[0]
    ys[1:-1:2] = lv[:-1]
    ys[2:-1:2] = lv[1:]
    ys[-1] = lv[-1]
    return lo + (hi - lo) * np.interp(phase, xs, ys)


def parse_value(s):
    try:
        return ast.literal_eval(s)
    except (ValueError, SyntaxError):
        return s


def parse_opts(items):
    """['freq=1e3', 'text=Hi'] -> {'freq': 1000.0, 'text': 'Hi'}"""
    out = {}
    for it in items or ():
        if "=" not in it:
            raise ValueError(f"option {it!r} is not key=value")
        k, v = it.split("=", 1)
        out[k.strip()] = parse_value(v.strip())
    return out


class Source:
    name = "base"
    DEFAULTS: dict = {}
    COMMON = {"glitch_every_ns": 0.0, "glitch_width_ns": 30.0, "glitch_amp": 80.0, "glitch_phase_ns": 1e6}
    frame_ns: float | None = None
    idle_window: tuple | None = None           # (start, end) inside a frame where the line is idle

    def __init__(self, **params):
        allowed = {**self.DEFAULTS, **self.COMMON}
        bad = set(params) - set(allowed)
        if bad:
            raise ValueError(f"{self.name}: unknown option(s) {sorted(bad)}; valid: {sorted(allowed)}")
        self.p = {**allowed, **params}
        self._setup()

    def _setup(self):
        pass

    def set(self, **kw):
        bad = set(kw) - set(self.p)
        if bad:
            raise ValueError(f"{self.name}: unknown option(s) {sorted(bad)}")
        self.p.update(kw)
        self._setup()

    def describe(self):
        return {"source": self.name, **{k: (v.hex() if isinstance(v, bytes) else v) for k, v in self.p.items()}}

    def render(self, t_ns):
        """-> (ch1, ch2) float counts; ch2 may be None (floating input)."""
        raise NotImplementedError

    def render_all(self, t_ns, rng=None):
        a, b = self.render(np.asarray(t_ns, dtype=float))
        g = self.p["glitch_every_ns"]
        if g:
            ph = (t_ns - self.p["glitch_phase_ns"]) % g
            a = a + np.where((ph >= 0) & (ph < self.p["glitch_width_ns"]), self.p["glitch_amp"], 0.0)
        return a, b

    def arm_time(self, now_ns, rng, pre_ns=0.0, sync=True):
        """Time at which the simulated scope starts to look for a trigger (after the pre-trigger fill)."""
        if self.frame_ns and self.idle_window and sync:
            lo, hi = self.idle_window
            k = np.ceil((now_ns + pre_ns - lo) / self.frame_ns)      # first idle window that starts after the pre-fill
            return float(k * self.frame_ns + rng.uniform(lo, hi) - pre_ns)
        span = self.frame_ns or self.natural_period_ns() or 1e6
        return now_ns + float(rng.uniform(0, span))

    def natural_period_ns(self):
        return None


class Analog(Source):
    """Continuous sources; CH2 follows ``ch2``: none | copy | inverse | shift (90 degrees)."""

    def _ch2(self, fn, t):
        mode = self.p.get("ch2", "none")
        if mode == "none":
            return None
        if mode == "copy":
            return fn(t)
        if mode == "inverse":
            return -fn(t)
        if mode == "shift":
            return fn(t - self.natural_period_ns() / 4)
        raise ValueError(f"ch2 must be none|copy|inverse|shift, got {mode!r}")


class Sine(Analog):
    name = "sine"
    DEFAULTS = {"freq": 1e3, "amp": 60.0, "offset": 0.0, "phase": 0.0, "ch2": "none"}

    def natural_period_ns(self):
        return 1e9 / self.p["freq"]

    def render(self, t):
        p = self.p

        def fn(tt):
            return p["offset"] + p["amp"] * np.sin(2 * np.pi * p["freq"] * tt * 1e-9 + p["phase"])
        return fn(t), self._ch2(fn, t)


class Square(Analog):
    """Square / PWM: ``duty`` is the high fraction; levels lo..hi."""
    name = "square"
    DEFAULTS = {"freq": 1e3, "lo": -60.0, "hi": 60.0, "duty": 0.5, "rise_ns": 20.0, "ch2": "none"}

    def natural_period_ns(self):
        return 1e9 / self.p["freq"]

    def render(self, t):
        p = self.p
        T = 1e9 / p["freq"]

        def fn(tt):
            ph = tt % T
            return _periodic_square(ph, T, p)
        return fn(t), self._ch2(fn, t)


def _periodic_square(ph, T, p):
    """Level at phase ph of one period: rising edge at 0, falling edge at duty*T, with linear edges."""
    r = max(min(p["rise_ns"], 0.45 * T * min(p["duty"], 1 - p["duty"])), 1e-3)
    d = p["duty"] * T
    # edges at 0 (from the previous period) and at d; evaluate rising edge around 0 and T
    x = np.where(ph > T - r, ph - T, ph)
    up = np.clip((x + r / 2) / r, 0, 1)                     # rising around 0
    down = np.clip((x - (d - r / 2)) / r, 0, 1)             # falling around d
    s = np.clip(up - down, 0, 1)
    return p["lo"] + (p["hi"] - p["lo"]) * s


class Pwm(Square):
    name = "pwm"
    DEFAULTS = {"freq": 5e3, "lo": 0.0, "hi": 66.0, "duty": 0.25, "rise_ns": 20.0, "ch2": "none"}


class Ringing(Analog):
    """Square wave with a damped oscillation after each edge (overshoot ``overshoot`` of the step)."""
    name = "ringing"
    DEFAULTS = {"freq": 20e3, "lo": 0.0, "hi": 50.0, "duty": 0.5, "ring_hz": 3e6, "overshoot": 0.4,
                "rise_ns": 20.0, "ch2": "none"}

    def natural_period_ns(self):
        return 1e9 / self.p["freq"]

    def render(self, t):
        p = self.p
        T = 1e9 / p["freq"]
        w = 2 * np.pi * p["ring_hz"] * 1e-9
        a = -np.log(p["overshoot"]) / np.pi * w

        def fn(tt):
            ph = tt % T
            base = _periodic_square(ph, T, p)
            step = p["hi"] - p["lo"]
            out = base
            for te, d in ((0.0, 1.0), (p["duty"] * T, -1.0)):
                dt = (ph - te) % T
                m = dt < 20 / a if a > 0 else dt < T
                out = out + np.where(m, d * step * (-np.exp(-a * dt) * np.cos(w * dt)), 0.0)
            return out
        return fn(t), self._ch2(fn, t)


class Rare(Analog):
    """A square-wave clock in which every ``every_cycles``-th cycle carries one event (known rate = freq / every_cycles).  CH2 follows
    ``ch2`` (default copy: the SAME clock and the same events on both channels).  ``event``:
      glitch  a pulse of ``event_ns`` and full height in the middle of the low phase
      runt    the same, but only ``runt_frac`` of the swing high
      wide    the high pulse of the event cycle lasts ``event_ns`` (longer than the normal ``duty`` * period)
      narrow  the same with a shorter pulse
      stall   the high pulse of the event cycle is missing: the line stays low for about 1.5 periods (timeout / overtime events)
    The event cycles are cycle numbers c with (c - phase_cycles) % every_cycles == 0, so the position is the same for every run."""
    name = "rare"
    EVENTS = ("glitch", "runt", "wide", "narrow", "stall")
    DEFAULTS = {"freq": 1e3, "lo": -60.0, "hi": 60.0, "duty": 0.5, "rise_ns": 20.0, "event": "glitch", "every_cycles": 100,
                "event_ns": 2000.0, "runt_frac": 0.5, "phase_cycles": 50, "ch2": "copy"}

    def _setup(self):
        p = self.p
        if p["event"] not in self.EVENTS:
            raise ValueError(f"rare: event must be one of {list(self.EVENTS)}, got {p['event']!r}")
        if int(p["every_cycles"]) < 1:
            raise ValueError("rare: every_cycles must be >= 1")
        T = 1e9 / p["freq"]
        if p["event"] in ("wide", "narrow") and not 0 < p["event_ns"] < T:
            raise ValueError(f"rare: event_ns for wide / narrow must be within 0 .. {T:g} ns (one period)")
        if p["event"] in ("glitch", "runt") and not 0 < p["event_ns"] < (1 - p["duty"]) * T:
            raise ValueError(f"rare: event_ns for glitch / runt must fit into the low phase (0 .. {(1 - p['duty']) * T:g} ns)")

    def natural_period_ns(self):
        return 1e9 / self.p["freq"]

    def describe(self):
        d = super().describe()
        d["event_rate_hz"] = self.p["freq"] / int(self.p["every_cycles"])
        return d

    def render(self, t):
        p = self.p
        T = 1e9 / p["freq"]
        d = p["duty"] * T
        r = max(p["rise_ns"], 1e-3)
        n, ph, ev = int(p["every_cycles"]), int(p["phase_cycles"]), p["event"]

        def trap(x, a, b):                                        # trapezoid 0..1, linear edges of length r centred on a and b
            return np.clip(np.minimum((x - a) / r + 0.5, (b - x) / r + 0.5), 0.0, 1.0)

        def fn(tt):
            c0 = np.floor(tt / T)
            tot = np.zeros(len(tt))
            for off in (-1, 0, 1):
                c = c0 + off
                x = tt - c * T
                is_ev = np.mod(c - ph, n) == 0
                wm = np.where(is_ev, p["event_ns"], d) if ev in ("wide", "narrow") else d
                hm = np.where(is_ev, 0.0, 1.0) if ev == "stall" else 1.0
                tot = tot + hm * trap(x, 0.0, wm)
                if ev in ("glitch", "runt"):
                    cen = (d + T) / 2
                    h = 1.0 if ev == "glitch" else p["runt_frac"]
                    tot = tot + np.where(is_ev, h, 0.0) * trap(x, cen - p["event_ns"] / 2, cen + p["event_ns"] / 2)
            return p["lo"] + (p["hi"] - p["lo"]) * np.clip(tot, 0.0, 1.0)
        return fn(t), self._ch2(fn, t)


class Burst(Analog):
    """Sine bursts: ``cycles`` periods of ``freq`` every ``burst_period_ns``."""
    name = "burst"
    DEFAULTS = {"freq": 200e3, "amp": 60.0, "cycles": 8, "burst_period_ns": 2e6, "ch2": "none"}

    def natural_period_ns(self):
        return self.p["burst_period_ns"]

    def render(self, t):
        p = self.p
        on = p["cycles"] / p["freq"] * 1e9

        def fn(tt):
            ph = tt % p["burst_period_ns"]
            return np.where(ph < on, p["amp"] * np.sin(2 * np.pi * p["freq"] * ph * 1e-9), 0.0)
        return fn(t), self._ch2(fn, t)


class Dc(Analog):
    name = "dc"
    DEFAULTS = {"level": 30.0, "ch2": "none"}

    def render(self, t):
        a = np.full(len(t), float(self.p["level"]))
        return a, (a.copy() if self.p["ch2"] == "copy" else None)


class Noise(Analog):
    name = "noise"
    DEFAULTS = {"sigma": 15.0, "offset": 0.0, "seed": 7, "ch2": "none"}

    def _setup(self):
        self._rng = np.random.default_rng(self.p["seed"])

    def render(self, t):
        a = self.p["offset"] + self._rng.normal(0, self.p["sigma"], len(t))
        return a, (self._rng.normal(0, self.p["sigma"], len(t)) if self.p["ch2"] != "none" else None)


class Framed(Source):
    """One message of duration ``length`` per ``frame_ns``; subclasses fill self._chan = {1: (toggles, init, lo, hi)}."""
    RISE_NS = 8.0

    def _finish(self, chan, length, gap_ns=None):
        self._chan = chan
        gap = gap_ns if gap_ns is not None else max(0.5 * length, 200e3)
        self.length = length
        self.frame_ns = length + gap
        self.idle_window = (length + 0.15 * gap, self.frame_ns - 0.15 * gap)

    def natural_period_ns(self):
        return self.frame_ns

    def render(self, t):
        t = np.asarray(t, dtype=float)
        ph = t % self.frame_ns
        p = (t[1] - t[0]) if len(t) > 1 else 10.0
        rise = max(self.RISE_NS, min(1.2 * p, 20.0))
        out = []
        for ch in (1, 2):
            c = self._chan.get(ch)
            out.append(None if c is None else render_logic(ph, c[0], c[1], c[2], c[3], rise))
        return out[0], out[1]


class Uart(Framed):
    name = "uart"
    DEFAULTS = {"baud": 115200, "text": "Hello OpenTrace\r\n", "data": None, "parity": "N", "stop": 1, "nbits": 8,
                "lo": 0.0, "hi": 66.0, "invert": False, "gap_ns": None}

    def _setup(self):
        p = self.p
        data = p["data"] if p["data"] is not None else p["text"]
        data = list(data.encode()) if isinstance(data, str) else list(data)
        bit = 1e9 / p["baud"]
        bits = _uart_bits(data, p["nbits"], p["parity"], p["stop"])
        lead = 10 * bit
        tg = _nrz_toggles(bits + [1], bit, lead, 1)
        lo, hi = (p["hi"], p["lo"]) if p["invert"] else (p["lo"], p["hi"])
        self._finish({1: (tg, 1, lo, hi), 2: None}, lead + (len(bits) + 4) * bit, p["gap_ns"])


class Can(Framed):
    name = "can"
    DEFAULTS = {"bitrate": 500000, "id": 0x123, "data": b"\x11\x22\x33\x44", "ext": False, "rtr": False, "ack": True,
                "differential": False, "lo": 0.0, "hi": 60.0, "diff_amp": 30.0, "gap_ns": None}

    def _setup(self):
        p = self.p
        data = p["data"]
        data = bytes.fromhex(data) if isinstance(data, str) else bytes(data)
        bit = 1e9 / p["bitrate"]
        bits = can_frame_bits(p["id"], data, p["ext"], p["rtr"], p["ack"])
        lead = 12 * bit
        tg = _nrz_toggles(bits, bit, lead, 1)
        if p["differential"]:
            a = p["diff_amp"]
            chan = {1: (tg, 1, a, 0.0), 2: (tg, 1, -a, 0.0)}      # recessive 0, dominant CAN_H +a / CAN_L -a
        else:
            chan = {1: (tg, 1, p["lo"], p["hi"]), 2: None}
        self._finish(chan, lead + (len(bits) + 3) * bit, p["gap_ns"])


class Dmx(Framed):
    name = "dmx"
    DEFAULTS = {"slots": 16, "values": None, "break_ns": 100e3, "mab_ns": 12e3, "amp": 30.0, "differential": False,
                "gap_ns": 500e3}

    def _setup(self):
        p = self.p
        vals = list(p["values"]) if p["values"] is not None else [int(255 * i / max(p["slots"] - 1, 1)) for i in range(p["slots"])]
        bit = 4000.0
        bits = []
        for byte in [0] + vals:
            bits += [0] + [(byte >> i) & 1 for i in range(8)] + [1, 1]
        lead = 50e3
        tg = [lead, lead + p["break_ns"]] + _nrz_toggles(bits + [1] * 4, bit, lead + p["break_ns"] + p["mab_ns"], 1)
        a = p["amp"]
        if p["differential"]:
            chan = {1: (tg, 1, -a / 2, a / 2), 2: (tg, 1, a / 2, -a / 2)}
        else:
            chan = {1: (tg, 1, -a, a), 2: None}
        self._finish(chan, lead + p["break_ns"] + p["mab_ns"] + (len(bits) + 4) * bit, p["gap_ns"])


class I2c(Framed):
    """CH1 = SDA, CH2 = SCL.  transactions: list of (addr7, rw, [bytes], addr_ack, [byte_acks])."""
    name = "i2c"
    DEFAULTS = {"scl_hz": 100e3, "transactions": [(0x48, 0, [0x01, 0x80], True, [True, True])], "lo": 0.0,
                "hi": 60.0, "gap_ns": None}

    def _setup(self):
        p = self.p
        q = 1e9 / p["scl_hz"] / 4.0
        sda, scl = [], []
        t = 20 * q
        sv, cv = 1, 1

        def setv(which, v, tt):
            nonlocal sv, cv
            if which == "sda" and v != sv:
                sda.append(tt)
                sv = v
            elif which == "scl" and v != cv:
                scl.append(tt)
                cv = v
        for (addr, rw, data, aack, dacks) in p["transactions"]:
            setv("sda", 0, t)
            t += q
            setv("scl", 0, t)
            for byte, ack in zip([(addr << 1) | rw] + list(data), [aack] + list(dacks)):
                for bit in [(byte >> (7 - i)) & 1 for i in range(8)] + [0 if ack else 1]:
                    t += q
                    setv("sda", bit, t)
                    t += q
                    setv("scl", 1, t)
                    t += 2 * q
                    setv("scl", 0, t)
            t += q
            setv("sda", 0, t)
            t += q
            setv("scl", 1, t)
            t += q
            setv("sda", 1, t)
            t += 4 * q
        self._finish({1: (sda, 1, p["lo"], p["hi"]), 2: (scl, 1, p["lo"], p["hi"])}, t + 10 * q, p["gap_ns"])


class Spi(Framed):
    """CH1 = SCK, CH2 = MOSI, MSB first."""
    name = "spi"
    DEFAULTS = {"clk_hz": 1e6, "mode": 0, "words": [0x9F, 0x12, 0x34, 0xA5], "bits": 8, "lo": 0.0, "hi": 60.0,
                "gap_ns": None}

    def _setup(self):
        p = self.p
        cpol, cpha = (p["mode"] >> 1) & 1, p["mode"] & 1
        half = 0.5e9 / p["clk_hz"]
        clk, dat = [], []
        t = 10 * half
        cur = 0
        nb = p["bits"]
        for w in p["words"]:
            bits = [(w >> (nb - 1 - i)) & 1 for i in range(nb)]
            if cpha == 0 and bits[0] != cur:
                dat.append(t - half / 2)
                cur = bits[0]
            for i, b in enumerate(bits):
                lead, trail = t + i * 2 * half, t + i * 2 * half + half
                clk += [lead, trail]
                if cpha == 0:
                    if i + 1 < nb and bits[i + 1] != cur:
                        dat.append(trail + 0.05 * half)
                        cur = bits[i + 1]
                elif b != cur:
                    dat.append(lead + 0.05 * half)
                    cur = b
            t += nb * 2 * half + 6 * 2 * half
        if cur:
            dat.append(t - 4 * half)
        self._finish({1: (clk, cpol, p["lo"], p["hi"]), 2: (dat, 0, p["lo"], p["hi"])}, t + 10 * half, p["gap_ns"])


class Ws2812(Framed):
    name = "ws2812"
    DEFAULTS = {"pixels": [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)], "order": "GRB", "t0h": 400.0,
                "t1h": 800.0, "bit_ns": 1250.0, "reset_us": 80, "lo": 0.0, "hi": 60.0, "gap_ns": None}

    def _setup(self):
        p = self.p
        tg, t = [], 2000.0
        for r, g, b in p["pixels"]:
            comp = {"R": r, "G": g, "B": b}
            for c in p["order"]:
                for i in range(8):
                    bit = (comp[c] >> (7 - i)) & 1
                    tg += [t, t + (p["t1h"] if bit else p["t0h"])]
                    t += p["bit_ns"]
        self.RISE_NS = 20.0
        self._finish({1: (tg, 0, p["lo"], p["hi"]), 2: None}, t + p["reset_us"] * 1e3, p["gap_ns"] or 150e3)


class OneWire(Framed):
    name = "onewire"
    DEFAULTS = {"data": [0xCC, 0x44], "lo": 0.0, "hi": 60.0, "gap_ns": None}

    def _setup(self):
        p = self.p
        tg, t = [], 50e3
        tg += [t, t + 480e3]
        t += 480e3
        tg += [t + 30e3, t + 150e3]
        t += 480e3
        for byte in p["data"]:
            for i in range(8):
                low = 8e3 if (byte >> i) & 1 else 80e3
                tg += [t, t + low]
                t += 100e3
        self._finish({1: (tg, 1, p["lo"], p["hi"]), 2: None}, t + 50e3, p["gap_ns"])


SOURCES = {c.name: c for c in (Sine, Square, Pwm, Uart, Can, Dmx, I2c, Spi, Ws2812, Ringing, Burst, Dc, Noise, OneWire, Rare)}


def make_source(name, **params):
    if isinstance(name, Source):
        return name
    try:
        return SOURCES[name](**params)
    except KeyError:
        raise ValueError(f"unknown simulator source {name!r}; available: {', '.join(sorted(SOURCES))}") from None
