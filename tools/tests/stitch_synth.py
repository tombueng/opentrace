"""Long synthetic streams that are cut into records on purpose (tests of analysis.stitch).

A ``Stream`` holds the toggle lists (ns, absolute time) of one or two channels plus the ground truth (telegrams with start and
end time).  ``cut()`` renders windows of 4064 samples at chosen start times: the gaps between them are the blind time of a real
scope.  A record is a dict ``{"ch1", "ch2", "period_ns", "t_ms"}`` where ``t_ms`` is the end of the window.
"""
import numpy as np

import analysis_synth as S

N = S.N


class Stream:
    def __init__(self, ch1, ch2=None, truth=None, total_ns=0.0):
        self.ch = {1: ch1, 2: ch2}            # (init, toggles, lo, hi)
        self.truth = truth or []
        self.total_ns = total_ns

    def window(self, t0_ns, period_ns, r, n=N, noise=0.8):
        out = []
        for k in (1, 2):
            c = self.ch[k]
            if c is None:
                out.append(np.zeros(n, dtype=np.int8))
                continue
            init, tg, lo, hi = c
            v = S.toggles_render(init, tg, lo, hi, period_ns, t0_ns, n=n)
            out.append(S.to_adc(v, r, noise, spike_rate=0))
        return out[0], out[1]

    def record(self, t0_ns, period_ns, r, n=N, t_offset_ms=1000.0):
        a, b = self.window(t0_ns, period_ns, r, n)
        return {"ch1": a, "ch2": b, "period_ns": period_ns, "t_ms": t_offset_ms + (t0_ns + n * period_ns) * 1e-6}


def cut(stream, starts_ns, period_ns, seed=1, n=N, t_offset_ms=1000.0):
    r = S.rng(seed)
    return [stream.record(t0, period_ns, r, n, t_offset_ms) for t0 in starts_ns]


def plan(first_ns, count, period_ns, gaps_ns, n=N):
    """Start times of ``count`` records of n samples, gap i (cycled) between record i and i+1."""
    starts, t = [], first_ns
    for i in range(count):
        starts.append(t)
        t += n * period_ns + gaps_ns[i % len(gaps_ns)]
    return starts


def visible(truth_item, start_ns, period_ns, n=N):
    """(window start, window end) of a record and the overlap with a truth item."""
    ws, we = start_ns, start_ns + n * period_ns
    return ws, we


# UART
def uart_stream(messages, baud, pause_bits=60, char_gap_bits=0, lead_bits=40, nbits=8, parity="N", stop=1,
                lo=-45, hi=45, t0=0.0):
    """Messages (bytes) one after the other, ``pause_bits`` idle between messages, ``char_gap_bits`` between characters.
    Truth: one item per message (start of the first start bit .. end of the last stop bit) and per character."""
    bit = 1e9 / baud
    bits = [1] * lead_bits
    truth = []
    nfr = 1 + nbits + (parity != "N") + stop
    for m in messages:
        start = len(bits)
        chars = []
        for k, byte in enumerate(m):
            chars.append((len(bits), byte))
            bits += S.uart_bits([byte], nbits, parity, stop, 0, 0)
            if k + 1 < len(m):
                bits += [1] * char_gap_bits
        end = len(bits)
        truth.append({"kind": "UART", "t0": t0 + start * bit, "t1": t0 + end * bit, "data": bytes(m),
                      "chars": [(t0 + b * bit, v) for b, v in chars]})
        bits += [1] * pause_bits
    tg, _ = S.nrz_toggles(bits, bit, t0, 1)
    return Stream((True, tg, lo, hi), None, truth, t0 + len(bits) * bit), nfr * bit


# CAN
def can_stream(frames, bitrate, idle_bits=14, lead_bits=30, lo=-30, hi=30, t0=0.0):
    """frames: list of (id, data, kwargs); returns Stream with truth per frame (SOF .. end of the EOF)."""
    bit = 1e9 / bitrate
    bits = [1] * lead_bits
    truth = []
    for f in frames:
        ident, data = f[0], f[1]
        kw = f[2] if len(f) > 2 else {}
        fb = S.can_frame_bits(ident, data, **kw)
        truth.append({"kind": "CAN", "t0": t0 + len(bits) * bit, "t1": t0 + (len(bits) + len(fb) - 3) * bit,
                      "id": ident, "data": bytes(data)})
        bits += fb + [1] * idle_bits
    tg, _ = S.nrz_toggles(bits, bit, t0, 1)
    return Stream((True, tg, lo, hi), None, truth, t0 + len(bits) * bit)


# DMX
def dmx_stream(frames, break_us=100, mab_us=12, idle_us=30, lo=-30, hi=30, t0=0.0, start_code=0):
    """frames: list of slot lists.  Each: break, MAB, start code, slots (250 kBd 8N2), idle.  Truth: per frame."""
    tg = []
    t = t0
    truth = []
    for slots in frames:
        tg.append(t)
        t += break_us * 1e3
        tg.append(t)
        sc_t = t + mab_us * 1e3
        b, _ = S.nrz_toggles(S.dmx_bits(slots, start_code), 4000.0, sc_t, 1)
        tg += b
        t = sc_t + 11 * 4000.0 * (len(slots) + 1)
        truth.append({"kind": "DMX512", "t0": sc_t - (break_us + mab_us) * 1e3, "t1": t, "slots": list(slots),
                      "slot_t": [sc_t + (k + 1) * 44000.0 for k in range(len(slots))]})
        t += idle_us * 1e3
    return Stream((True, tg, lo, hi), None, truth, t)


# WS2812
def ws_stream(frames, reset_us=80, lo=0, hi=60, t0=100e3):
    """frames: list of pixel lists [(r, g, b)].  Idle low, reset pause after every frame."""
    tg = []
    truth = []
    t = t0
    for px in frames:
        tg += S.ws2812_toggles(px, t, reset_us=reset_us)
        dur = len(px) * 24 * 1250.0
        truth.append({"kind": "WS2812", "t0": t, "t1": t + dur, "pixels": [tuple(p) for p in px]})
        t += dur + reset_us * 1e3
    return Stream((False, tg, lo, hi), None, truth, t)


# I2C
def i2c_stream(txns, scl_hz=100e3, gap_us=100, lo=0, hi=60, t0=50e3):
    """txns: list of (addr7, rw, [bytes], addr_ack, [acks]).  CH1 = SDA, CH2 = SCL."""
    sda, scl, truth = [], [], []
    t = t0
    per = 1e9 / scl_hz
    for tx in txns:
        a, b = S.i2c_toggles([tx], per, t)
        dur = (1 + (1 + len(tx[2])) * 9 * 4 / 4.0 * 1.0 + 2) * per
        sda += a
        scl += b
        truth.append({"kind": "I2C", "t0": t, "t1": t + (len(tx[2]) + 1) * 9 * per + 3 * per, "addr": tx[0],
                      "rw": tx[1], "data": list(tx[2])})
        t += (len(tx[2]) + 1) * 9 * per + 6 * per + gap_us * 1e3
    return Stream((True, sda, lo, hi), (True, scl, lo, hi), truth, t)
