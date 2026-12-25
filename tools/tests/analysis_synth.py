"""Synthetic scope records in the format of our hardware (int8, 25 counts/div, 4064 samples).

Every generator returns float "analog" counts; ``to_adc`` adds noise (+-2 counts), occasional
single-sample outlier spikes and quantises to int8.  Time is in ns throughout.
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

N = 4064


def rng(seed=1):
    return np.random.default_rng(seed)


def to_adc(v, r, noise=0.8, spike_rate=1 / 1500.0, spike_amp=35):
    v = np.asarray(v, dtype=float) + r.normal(0, noise, len(v))
    if spike_rate:
        m = r.random(len(v)) < spike_rate
        v[m] += r.choice([-1, 1], m.sum()) * r.uniform(0.6, 1.0, m.sum()) * spike_amp
    return np.clip(np.rint(v), -127, 127).astype(np.int8)


def times(period_ns, t0_ns=0.0, n=N):
    return t0_ns + np.arange(n) * period_ns


def sine(freq_hz, amp, period_ns, offset=0.0, phase=0.0, n=N):
    t = np.arange(n) * period_ns * 1e-9
    return offset + amp * np.sin(2 * np.pi * freq_hz * t + phase)


def triangle(freq_hz, amp, period_ns, n=N, phase=0.0):
    t = np.arange(n) * period_ns * 1e-9
    ph = (t * freq_hz + phase) % 1.0
    return amp * (4 * np.abs(ph - 0.5) - 1)


def sawtooth(freq_hz, amp, period_ns, n=N):
    t = np.arange(n) * period_ns * 1e-9
    return amp * (2 * ((t * freq_hz) % 1.0) - 1)


def toggles_render(init, toggles, lo, hi, period_ns, t0_ns=0.0, n=N, rise_ns=None):
    """Logic waveform from toggle times (ns); linear edges of ``rise_ns`` (default 1.2 samples)."""
    toggles = np.asarray(sorted(toggles), dtype=float)
    if rise_ns is None:
        rise_ns = 1.2 * period_ns
    if len(toggles) > 1:
        rise_ns = min(rise_ns, 0.6 * float(np.min(np.diff(toggles))))
    xs, ys = [-1e18], [hi if init else lo]
    cur = init
    for te in toggles:
        xs += [te - rise_ns / 2, te + rise_ns / 2]
        ys += [hi if cur else lo, lo if cur else hi]
        cur = not cur
    xs.append(1e18)
    ys.append(hi if cur else lo)
    return np.interp(times(period_ns, t0_ns, n), xs, ys)


def nrz_toggles(bits, bit_ns, t0, init=1):
    """Toggle times for an NRZ bit sequence starting at t0 (line level ``init`` before)."""
    tg, cur = [], init
    for k, b in enumerate(bits):
        if b != cur:
            tg.append(t0 + k * bit_ns)
            cur = b
    return tg, cur


def add_ringing(v, toggles, init, hi_minus_lo, period_ns, t0_ns, f_hz, overshoot, n=N):
    """Add damped oscillation after each edge: step response 1 - exp(-a t) cos(w t)."""
    w = 2 * np.pi * f_hz * 1e-9
    a = -np.log(overshoot) / np.pi * w          # overshoot = exp(-pi a / w)
    t = times(period_ns, t0_ns, n)
    v = np.array(v, dtype=float)
    cur = init
    for te in toggles:
        d = 1.0 if not cur else -1.0
        dt = t - te
        m = dt > 0
        v[m] += d * hi_minus_lo * (-np.exp(-a * dt[m]) * np.cos(w * dt[m]))
        cur = not cur
    return v


# UART
def uart_bits(data, nbits=8, parity="N", stop=1, idle_before=3, idle_after=3, gap=0):
    bits = [1] * idle_before
    for byte in data:
        d = [(byte >> i) & 1 for i in range(nbits)]
        fr = [0] + d
        if parity in "EO":
            p = sum(d) & 1
            fr.append(p if parity == "E" else p ^ 1)
        fr += [1] * stop
        bits += fr + [1] * gap
    return bits + [1] * idle_after


def uart_record(text, baud, period_ns, t0_ns=0.0, lo=-45, hi=45, r=None, nbits=8, parity="N", stop=1,
                invert=False, idle_before=20, noise=0.8, spikes=True, lead_bits=0):
    r = r or rng()
    bit_ns = 1e9 / baud
    bits = uart_bits(list(text.encode()) if isinstance(text, str) else list(text), nbits, parity, stop, idle_before, 40)
    tg, _ = nrz_toggles(bits, bit_ns, t0_ns - lead_bits * bit_ns, 1)
    v = toggles_render(True, tg, lo, hi, period_ns, t0_ns)
    if invert:
        v = -v
    return to_adc(v, r, noise, 1 / 1500.0 if spikes else 0)


# CAN
def crc15(bits):
    crc = 0
    for b in bits:
        nxt = b ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if nxt:
            crc ^= 0x4599
    return crc


def stuff(bits):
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


def can_frame_bits(ident, data, ext=False, rtr=False, ack=True, bad_crc=False):
    bits = [0]
    if not ext:
        bits += [(ident >> (10 - i)) & 1 for i in range(11)]
        bits += [1 if rtr else 0, 0, 0]
    else:
        bits += [(ident >> (28 - i)) & 1 for i in range(11)]
        bits += [1, 1]                                     # SRR, IDE
        bits += [(ident >> (17 - i)) & 1 for i in range(18)]
        bits += [1 if rtr else 0, 0, 0]
    dlc = len(data)
    bits += [(dlc >> (3 - i)) & 1 for i in range(4)]
    for byte in data:
        bits += [(byte >> (7 - i)) & 1 for i in range(8)]
    c = crc15(bits)
    if bad_crc:
        c ^= 0x0101
    bits += [(c >> (14 - i)) & 1 for i in range(15)]
    st = stuff(bits)
    return st + [1, 0 if ack else 1, 1] + [1] * 7 + [1] * 3


def can_record(frames, bitrate, period_ns, t0_ns=0.0, lo=-30, hi=30, r=None, idle_bits=30, noise=0.8, inv=False,
               differential=False):
    """frames: list of (id, data, kwargs).  Dominant = logic 0 = low on a single RX line.
    With differential=True returns (canh, canl) in counts: recessive both at 0, dominant H=+hi, L=-hi."""
    r = r or rng()
    bit_ns = 1e9 / bitrate
    bits = [1] * idle_bits
    for f in frames:
        ident, data = f[0], f[1]
        kw = f[2] if len(f) > 2 else {}
        bits += can_frame_bits(ident, data, **kw)
    bits += [1] * 10
    tg, _ = nrz_toggles(bits, bit_ns, t0_ns, 1)
    if not differential:
        v = toggles_render(True, tg, lo, hi, period_ns, t0_ns)
        return to_adc(v, r, noise)
    rec = toggles_render(True, tg, 0.0, 1.0, period_ns, t0_ns)       # 1 = recessive
    dom = 1.0 - rec
    h = dom * hi
    l = -dom * hi
    return to_adc(h, r, noise), to_adc(l, r, noise)


# WS2812
def ws2812_toggles(pixels, t0, t0h=400.0, t1h=800.0, period=1250.0, order="GRB", reset_us=80, frames=1,
                   leading_reset=True):
    tg, t = [], t0
    for _ in range(frames):
        for px in pixels:
            r, g, b = px
            comp = {"R": r, "G": g, "B": b}
            for c in order:
                val = comp[c]
                for i in range(8):
                    bit = (val >> (7 - i)) & 1
                    tg += [t, t + (t1h if bit else t0h)]
                    t += period
        t += reset_us * 1000
    return tg


def ws2812_record(pixels, period_ns, lead_ns=100000.0, lo=0, hi=60, r=None, **kw):
    """Waveform starts ``lead_ns`` after the first sample (idle low before)."""
    r = r or rng()
    tg = ws2812_toggles(pixels, lead_ns, **kw)
    v = toggles_render(False, tg, lo, hi, period_ns, 0.0, rise_ns=min(1.2 * period_ns, 25.0))
    return to_adc(v, r, 0.8)


# DMX
def dmx_bits(slots, start_code=0):
    bits = []
    for byte in [start_code] + list(slots):
        bits += [0] + [(byte >> i) & 1 for i in range(8)] + [1, 1]
    return bits


def dmx_record(slots, period_ns, t0_ns=0.0, break_us=100, mab_us=12, lo=-30, hi=30, r=None, start_code=0,
               lead_idle_us=50, differential=False):
    r = r or rng()
    bit = 4000.0
    tg = []
    t = t0_ns
    tg.append(t)                                   # break: low
    t += break_us * 1000
    tg.append(t)                                   # MAB: high
    t += mab_us * 1000
    b, _ = nrz_toggles(dmx_bits(slots, start_code) + [1] * 40, bit, t, 1)
    tg += b
    v = toggles_render(True, tg, lo, hi, period_ns, t0_ns - lead_idle_us * 1000)
    if differential:
        return to_adc(v / 2, r, 0.8), to_adc(-v / 2, r, 0.8)
    return to_adc(v, r, 0.8)


# I2C / SPI
def i2c_toggles(transactions, scl_period_ns, t0):
    """transactions: list of (addr7, rw, [bytes], addr_ack, [byte_acks]).  Returns (sda_toggles, scl_toggles)."""
    q = scl_period_ns / 4.0
    sda, scl = [], []
    t = t0
    sda_v, scl_v = 1, 1

    def setv(which, v, tt):
        nonlocal sda_v, scl_v
        if which == "sda":
            if v != sda_v:
                sda.append(tt)
                sda_v = v
        else:
            if v != scl_v:
                scl.append(tt)
                scl_v = v

    for (addr, rw, data, aack, dacks) in transactions:
        # START: SDA falls while SCL high
        setv("sda", 0, t)
        t += q
        setv("scl", 0, t)
        bytes_ = [(addr << 1) | rw] + list(data)
        acks = [aack] + list(dacks)
        for byte, ack in zip(bytes_, acks):
            for bit in [(byte >> (7 - i)) & 1 for i in range(8)] + [0 if ack else 1]:
                t += q
                setv("sda", bit, t)
                t += q
                setv("scl", 1, t)
                t += q
                t += q
                setv("scl", 0, t)
        t += q
        setv("sda", 0, t)
        t += q
        setv("scl", 1, t)
        t += q
        setv("sda", 1, t)
        t += 4 * q
    return sda, scl


def i2c_record(transactions, scl_hz, period_ns, t0_ns=0.0, r=None, lo=0, hi=60, rise_ns=None):
    r = r or rng()
    sda, scl = i2c_toggles(transactions, 1e9 / scl_hz, t0_ns)
    rn = rise_ns or max(1.2 * period_ns, 0.05e9 / scl_hz)
    a = toggles_render(True, sda, lo, hi, period_ns, t0_ns - 10000, rise_ns=rn)
    b = toggles_render(True, scl, lo, hi, period_ns, t0_ns - 10000, rise_ns=rn)
    return to_adc(a, r, 0.8), to_adc(b, r, 0.8)


def spi_record(words, clk_hz, period_ns, mode=0, t0_ns=0.0, bits_per_word=8, r=None, lo=0, hi=60, gap_bits=6,
               out_noise=0.8):
    """Bytes MSB first.  Returns (clk, data).  Data changes on the *other* edge than it is sampled on."""
    r = r or rng()
    cpol, cpha = (mode >> 1) & 1, mode & 1
    half = 0.5e9 / clk_hz
    clk, dat = [], []
    t = t0_ns
    idle = cpol
    cur_clk, cur_dat = idle, 0
    for w in words:
        bits = [(w >> (bits_per_word - 1 - i)) & 1 for i in range(bits_per_word)]
        if cpha == 0:
            # data valid before the first (leading) edge
            if bits[0] != cur_dat:
                dat.append(t - half / 2)
                cur_dat = bits[0]
        for i, b in enumerate(bits):
            lead, trail = t + i * 2 * half, t + i * 2 * half + half
            clk += [lead, trail]
            if cpha == 0:
                nb = bits[i + 1] if i + 1 < len(bits) else None
                if nb is not None and nb != cur_dat:
                    dat.append(trail + 0.05 * half)
                    cur_dat = nb
            else:
                if b != cur_dat:
                    dat.append(lead + 0.05 * half)
                    cur_dat = b
        t += bits_per_word * 2 * half + gap_bits * 2 * half
    ca = toggles_render(bool(idle), clk, lo, hi, period_ns, t0_ns - 20000)
    da = toggles_render(False, dat, lo, hi, period_ns, t0_ns - 20000)
    return to_adc(ca, r, out_noise), to_adc(da, r, out_noise)


# 1-Wire
def onewire_record(bytes_, period_ns, t0_ns=0.0, r=None, lo=0, hi=60, presence=True):
    r = r or rng()
    tg = []
    t = t0_ns
    tg += [t, t + 480e3]                      # reset
    t += 480e3
    if presence:
        tg += [t + 30e3, t + 30e3 + 120e3]
    t += 480e3
    for byte in bytes_:
        for i in range(8):
            bit = (byte >> i) & 1
            low = 8e3 if bit else 80e3
            tg += [t, t + low]
            t += 100e3
    v = toggles_render(True, tg, lo, hi, period_ns, t0_ns - 100e3)
    return to_adc(v, r, 0.8)


# misc
def sine_burst(freq_hz, amp, period_ns, start_ns, length_ns, repeat_ns=None, n=N, noise_only=0.0):
    t = np.arange(n) * period_ns
    v = np.zeros(n)
    starts = [start_ns] if not repeat_ns else list(np.arange(start_ns, n * period_ns, repeat_ns))
    for s in starts:
        m = (t >= s) & (t < s + length_ns)
        v[m] = amp * np.sin(2 * np.pi * freq_hz * (t[m] - s) * 1e-9)
    return v


def packet_record(bits, bit_ns, repeat_ns, period_ns, lead_ns=3000.0, lo=-40, hi=40, r=None):
    """A packet (NRZ bit list) repeated every repeat_ns."""
    r = r or rng()
    tg = []
    cur = 0
    t = lead_ns
    while t < N * period_ns:
        g, cur_end = nrz_toggles(list(bits) + [0], bit_ns, t, 0)
        tg += g
        t += repeat_ns
    # toggles must alternate: rebuild by edge-detecting the level at every packet start
    tg = sorted(tg)
    return to_adc(toggles_render(False, tg, lo, hi, period_ns, 0.0), r)
