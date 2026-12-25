"""CAN 2.0A/B decoder for a single logic channel (RX; recessive = idle level) or CAN_H/CAN_L pairs."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import signal as sg
from .base import DecodeResult, fmt_rate

STD_RATES = [10000, 20000, 50000, 83333, 100000, 125000, 250000, 500000, 800000, 1000000]
POLY = 0x4599


def crc15(bits):
    crc = 0
    for b in bits:
        nxt = b ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if nxt:
            crc ^= POLY
    return crc


@dataclass
class CanFrame:
    t: float                        # SOF edge, samples
    ident: int | None = None
    extended: bool = False
    rtr: bool = False
    dlc: int | None = None
    data: bytes = b""
    crc_rx: int | None = None
    crc_calc: int | None = None
    crc_ok: bool = False
    ack: bool | None = None         # ACK slot dominant
    stuff_bits: int = 0
    errors: list = field(default_factory=list)
    complete: bool = False          # reached the ACK delimiter
    eof_bits: int = 0               # recessive EOF bits seen (7 = full)
    fd: bool = False
    t_end: float = 0.0
    stuff_positions: list = field(default_factory=list)   # sample times of the stuff bits

    @property
    def ok(self):
        return self.complete and self.crc_ok and not self.errors


class _Reader:
    def __init__(self, wave, t0, T, n, sp):
        self.w, self.t0, self.T, self.n, self.sp = wave, t0, T, n, sp
        self.r = 0
        self.run_bit, self.run_len = 0, 0
        self.stuffing = True
        self.stuff = 0
        self.errors = []
        self.stuff_t = []

    def raw(self):
        # resynchronise on a falling edge close to the nominal bit boundary
        b = self.t0 + self.r * self.T
        if self.r > 0:
            k = int(np.searchsorted(self.w.t, b - 0.3 * self.T, side="left"))
            while k < len(self.w.t) and self.w.t[k] <= b + 0.3 * self.T:
                if not self.w.edge_rising(k):
                    self.t0 += float(np.clip(self.w.t[k] - b, -0.25 * self.T, 0.25 * self.T))
                    break
                k += 1
        ts = self.t0 + (self.r + self.sp) * self.T
        if ts >= self.n - 1:
            return None
        self.r += 1
        return int(self.w.level(ts)), ts

    def bit(self):
        v = self.raw()
        if v is None:
            return None
        b, ts = v
        if self.stuffing and self.run_len == 5:
            if b == self.run_bit:
                self.errors.append("stuff error")
            else:
                self.stuff += 1
                self.stuff_t.append(ts)
            self.run_bit, self.run_len = b, 1
            v = self.raw()
            if v is None:
                return None
            b, ts = v
        if b == self.run_bit and self.run_len:
            self.run_len += 1
        else:
            self.run_bit, self.run_len = b, 1
        return b

    def bits(self, k):
        out = []
        for _ in range(k):
            b = self.bit()
            if b is None:
                return None
            out.append(b)
        return out


def _val(bits):
    v = 0
    for b in bits:
        v = (v << 1) | b
    return v


def decode_frame(wave, ts, T, n, sp=0.8):
    fr = CanFrame(t=float(ts))
    rd = _Reader(wave, ts, T, n, sp)
    sof = rd.bit()
    if sof != 0:
        fr.errors.append("no SOF")
        return fr
    allbits = [0]

    def get(k):
        b = rd.bits(k)
        if b is None:
            return None
        allbits.extend(b)
        return b

    def fin():
        fr.stuff_bits = rd.stuff
        fr.errors += rd.errors
        fr.stuff_positions = rd.stuff_t
        fr.t_end = rd.t0 + rd.r * T
        return fr

    b = get(11)
    if b is None:
        return fin()
    ident = _val(b)
    b = get(2)
    if b is None:
        fr.ident = ident
        return fin()
    srr_rtr, ide = b
    if ide:
        fr.extended = True
        b = get(18)
        if b is None:
            return fin()
        ident = (ident << 18) | _val(b)
        b = get(3)
        if b is None:
            fr.ident = ident
            return fin()
        fr.rtr = bool(b[0])
    else:
        fr.rtr = bool(srr_rtr)
        b = get(1)
        if b is None:
            fr.ident = ident
            return fin()
        if b[0]:
            fr.fd = True                    # FDF: CAN FD, only the arbitration phase is decodable
            fr.ident = ident
            fr.errors.append("CAN FD frame (FDF=1): data phase not decoded")
            return fin()
    fr.ident = ident
    b = get(4)
    if b is None:
        return fin()
    fr.dlc = _val(b)
    nbytes = 0 if fr.rtr else min(fr.dlc, 8)
    data = []
    for _ in range(nbytes):
        b = get(8)
        if b is None:
            fr.data = bytes(data)
            return fin()
        data.append(_val(b))
    fr.data = bytes(data)
    fr.crc_calc = crc15(allbits)
    crc_bits = []
    for _ in range(15):
        b = rd.bit()
        if b is None:
            return fin()
        crc_bits.append(b)
    fr.crc_rx = _val(crc_bits)
    if rd.run_len == 5:                      # stuff bit after the last CRC bit
        v = rd.raw()
        if v is None:
            return fin()
        if v[0] == rd.run_bit:
            rd.errors.append("stuff error")
        else:
            rd.stuff += 1
            rd.stuff_t.append(v[1])
    rd.stuffing = False
    fr.crc_ok = fr.crc_rx == fr.crc_calc
    tail = []
    for _ in range(3):
        v = rd.raw()
        if v is None:
            return fin()
        tail.append(v[0])
    delim, ack, ackd = tail
    fr.ack = ack == 0
    if not delim:
        fr.errors.append("CRC delimiter dominant (form error)")
    if not ackd:
        fr.errors.append("ACK delimiter dominant (form error)")
    fr.complete = True
    for _ in range(7):
        v = rd.raw()
        if v is None:
            break
        if v[0] != 1:
            fr.errors.append("EOF not recessive (error flag?)")
            break
        fr.eof_bits += 1
    return fin()


def decode_stream(wave, T, n, sp=0.8):
    frames = []
    t = 0.0
    while True:
        k = wave.edge_after(t, rising=False)
        if k is None:
            break
        ts = wave.t[k]
        idle = ts - (wave.t[k - 1] if k > 0 else 0.0)
        if (k > 0 and idle < 6.5 * T) or (k == 0 and idle < 2 * T) or not wave.init and k == 0:
            t = ts + 0.1
            continue
        fr = decode_frame(wave, ts, T, n, sp)
        frames.append(fr)
        t = fr.t_end - 0.5 * T if fr.ok else ts + 0.5 * T
        if fr.ok:
            t = max(t, ts + 1)
    return frames


def decode_can(x, period_ns, prep=None, source="ch1", differential=False, rate=None, sample_point=0.8):
    """Decode CAN frames.  For a CAN_H/CAN_L pair pass ``x = CH2 - CH1`` (recessive high) with differential=True."""
    prep = prep or sg.prepare(x, period_ns)
    lv = prep.levels
    if not (lv.usable and lv.bimodal and len(prep.edges) >= 3):
        return None
    n = prep.n
    widths = np.diff(prep.edges.t)
    grid = sg.estimate_bit_time(widths)
    if rate:
        Ts = [1e9 / rate / period_ns]
    else:
        est = grid.T * period_ns
        t_est = est / period_ns
        Ts = [1e9 / r / period_ns for r in STD_RATES if abs(1e9 / r - est) / est < 0.1]
        Ts.sort(key=lambda T: abs(T - t_est))       # standard rates first (closest first), then the raw estimate
        Ts.append(t_est)
    best = None
    for T in Ts:
        if T < 3:
            continue
        for inv in (False, True):
            wave = prep.wave.inverted() if inv else prep.wave
            frames = decode_stream(wave, T, n, sample_point)
            ok = sum(f.ok for f in frames)
            hdr = sum(1 for f in frames if f.dlc is not None and not f.fd)
            key = (ok, hdr - sum(len(f.errors) for f in frames) * 0.01, not inv)
            if best is None or key > best[0]:
                best = (key, T, frames, inv)
    if best is None:
        return None
    key, T, frames, inv = best
    bitrate = 1e9 / (T * period_ns)
    snapped = sg.snap_rate(bitrate, STD_RATES, 0.03)
    n_ok = sum(f.ok for f in frames)
    if not frames:
        return None
    complete = [f for f in frames if f.complete]
    if n_ok == 0 and not any(f.ident is not None for f in frames):
        return None
    if n_ok >= 1:
        conf = 0.9 + (0.03 if any(f.ack for f in frames if f.ok) else 0) + (0.04 if snapped else 0)
        conf -= 0.1 * (len(complete) - n_ok) / max(len(complete), 1)
    elif complete:
        conf = 0.35
    else:
        conf = 0.3
    if n_ok == 0:
        # the record cuts the frame behind its payload: identifier, DLC and all data bytes decoded without any stuff / form
        # error at a standard bit rate (only CRC / ACK / EOF are missing) is good, but not verified, evidence
        cl_ = [f for f in frames if f.ident is not None and not f.errors and f.dlc is not None and 1 <= f.dlc <= 8
               and not f.fd and not f.complete and f.crc_rx is None and len(f.data) == f.dlc]
        if cl_:
            conf = max(conf, 0.6 if snapped else 0.5)
    rate_s = fmt_rate(snapped or bitrate)
    reasons = []
    if n_ok:
        reasons.append(f"CRC ok at {rate_s} ({n_ok} of {len(frames)} frame(s))")
    else:
        reasons.append(f"frame structure found at {rate_s} but CRC not verified")
    if any(f.stuff_bits for f in frames):
        reasons.append(f"bit stuffing observed ({sum(f.stuff_bits for f in frames)} stuff bit(s))")
    if grid is not None and snapped:
        reasons.append(f"bit time {grid.T * period_ns:.0f} ns, grid residual {grid.residual * 100:.0f} %")
    last = frames[-1]
    partial = bool(not last.complete or last.eof_bits < 7 or frames[0].t < 2 * T or
                   any(f.ident is not None and not f.complete for f in frames))
    notes = []
    if partial:
        notes.append("record ends or starts inside a frame: that frame is only partly decoded")
    for f in frames:
        for e in f.errors:
            notes.append(f"frame at {f.t:.0f}: {e}")
    text = "; ".join(f"ID {f.ident:#x}{'x' if f.extended else ''} [{f.dlc}] " + f.data.hex(" ").upper()
                     + ("" if f.complete else " (partial)") for f in frames if f.ident is not None)
    return DecodeResult("CAN", float(np.clip(conf, 0.05, 0.99)), reasons,
                        {"bitrate": snapped or bitrate, "bit_ns": T * period_ns, "n_ok": n_ok,
                         "ids": sorted({f.ident for f in frames if f.ident is not None}),
                         "sample_point": sample_point, "idle_low": inv, "frame_ns": None},
                        frames, text, partial, notes, source, "differential" if differential else "")
