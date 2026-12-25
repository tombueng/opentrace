"""Synthetic records of LIN, Modbus RTU and CAN FD for test_otd_bus2.py.

Same rule as the other generators: float counts -> analysis_synth.to_adc.  Test signals carry the same bit rate on both channels
(CH2 is the same line again), never another frequency."""
import numpy as np

import analysis_synth as syn


# LIN
def lin_pid(ident):
    p0 = (ident ^ (ident >> 1) ^ (ident >> 2) ^ (ident >> 4)) & 1
    p1 = 1 - (((ident >> 1) ^ (ident >> 3) ^ (ident >> 4) ^ (ident >> 5)) & 1)
    return (ident & 63) | (p0 << 6) | (p1 << 7)


def lin_checksum(data, pid=None):
    s = pid or 0
    for b in data:
        s += b
        if s > 255:
            s -= 255
    return ~s & 255


def _uart8n1(byte):
    return [0] + [(byte >> i) & 1 for i in range(8)] + [1]


def lin_frame_bits(ident, data=None, enhanced=True, bad_chk=False, bad_parity=False, break_bits=13, delim=1, space=0):
    """header (break, delimiter, sync 0x55, PID) and, if data is given, the response with the checksum"""
    bits = [0] * break_bits + [1] * delim + _uart8n1(0x55)
    pid = lin_pid(ident)
    if bad_parity:
        pid ^= 0x40
    bits += [1] * space + _uart8n1(pid)
    if data is not None:
        chk = lin_checksum(data, pid if enhanced and ident < 60 else None)
        if bad_chk:
            chk ^= 0x10
        for b in list(data) + [chk]:
            bits += [1] * space + _uart8n1(b)
    return bits


def lin_record(frames, baud, period_ns, t0_ns=0.0, lo=-45, hi=45, r=None, idle_bits=20, gap_bits=14, noise=0.8):
    """frames: list of (id, data|None, kwargs)"""
    r = r or syn.rng()
    bits = [1] * idle_bits
    for f in frames:
        kw = f[2] if len(f) > 2 else {}
        bits += lin_frame_bits(f[0], f[1], **kw) + [1] * gap_bits
    bits += [1] * 20
    tg, _ = syn.nrz_toggles(bits, 1e9 / baud, t0_ns, 1)
    return syn.to_adc(syn.toggles_render(True, tg, lo, hi, period_ns, t0_ns), r, noise)


# Modbus RTU
def crc16(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def modbus_frame(payload, bad_crc=False):
    """address, function, data -> with CRC16 (low byte first)"""
    c = crc16(payload)
    if bad_crc:
        c ^= 0x0101
    return list(payload) + [c & 255, c >> 8]


def modbus_record(frames, baud, period_ns, parity="E", stop=1, gap_chars=4.0, t0_ns=0.0, lo=-45, hi=45, r=None, idle_bits=30, noise=0.8,
                  differential=False):
    """frames: list of byte lists WITH crc (use modbus_frame).  With differential=True returns the pair (A, B) of an RS-485 line."""
    r = r or syn.rng()
    nfr = 1 + 8 + (1 if parity in "EO" else 0) + stop
    bits = [1] * idle_bits
    for f in frames:
        bits += syn.uart_bits(f, 8, parity, stop, 0, 0, 0) + [1] * int(round(gap_chars * nfr))
    bits += [1] * 10
    tg, _ = syn.nrz_toggles(bits, 1e9 / baud, t0_ns, 1)
    if not differential:
        return syn.to_adc(syn.toggles_render(True, tg, lo, hi, period_ns, t0_ns), r, noise)
    rec = syn.toggles_render(True, tg, 0.0, 1.0, period_ns, t0_ns)
    return syn.to_adc(rec * hi, r, noise), syn.to_adc((1 - rec) * hi, r, noise)


# CAN FD
FD_LEN = [0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64]


def crc_fd(bits, n):
    poly, top = (0x1685B, 1 << 16) if n == 17 else (0x102899, 1 << 20)
    mask = (top << 1) - 1
    crc = top
    for b in bits:
        fb = (1 if crc & top else 0) ^ b
        crc = (crc << 1) & mask
        if fb:
            crc ^= poly
    return crc


def canfd_frame(ident, data, ext=False, brs=True, esi=False, ack=True, bad_crc=False, bad_sc=False):
    """-> list of (bit, phase): phase 0 nominal, 1 data, 2 = BRS bit (switch at its sample point), 3 = CRC delimiter (switch back)"""
    n = len(data)
    assert n in FD_LEN
    dlc = FD_LEN.index(n)
    bits = [0]
    if not ext:
        bits += [(ident >> (10 - i)) & 1 for i in range(11)] + [0, 0, 1, 0]            # RRS, IDE, FDF, r0
    else:
        bits += [(ident >> (28 - i)) & 1 for i in range(11)] + [1, 1] + [(ident >> (17 - i)) & 1 for i in range(18)] + [0, 1, 0]
    ibrs = len(bits)
    bits += [1 if brs else 0, 1 if esi else 0] + [(dlc >> (3 - i)) & 1 for i in range(4)]
    for b in data:
        bits += [(b >> (7 - i)) & 1 for i in range(8)]
    out, run, last, nst = [], 0, None, 0
    for i, b in enumerate(bits):
        if run == 5:                                   # dynamic stuff bit: only when a bit follows (the fixed stuff bit takes over at the end)
            out.append((1 - last, 1 if brs and i > ibrs else 0))
            last, run, nst = 1 - last, 1, nst + 1
        out.append((b, 0 if i < ibrs else (2 if i == ibrs else 1) if brs else 0))
        run = run + 1 if b == last else 1
        last = b
    if not brs:
        out = [(b, 0) for b, _ in out]
    allbits = [b for b, _ in out]
    clen = 21 if n > 16 else 17
    crc = crc_fd(allbits, clen)
    if bad_crc:
        crc ^= 0x0101
    cnt = nst & 7
    gray = cnt ^ (cnt >> 1)
    sc = (gray << 1) | (((gray >> 2) ^ (gray >> 1) ^ gray) & 1)
    if bad_sc:
        sc ^= 2
    field = [(sc >> 3 - i) & 1 for i in range(4)] + [(crc >> (clen - 1 - i)) & 1 for i in range(clen)]
    prev = allbits[-1]
    dph = 1 if brs else 0
    for i, b in enumerate(field):
        if i % 4 == 0:
            out.append((1 - prev, dph))
        out.append((b, dph))
        prev = b
    out.append((1, 3 if brs else 0))
    out += [(0 if ack else 1, 0), (1, 0)] + [(1, 0)] * 7 + [(1, 0)] * 3
    return out


def canfd_record(frames, bitrate, data_rate, period_ns, t0_ns=0.0, lo=-30, hi=30, r=None, idle_bits=30, noise=0.8, sp=0.8):
    """frames: list of (id, data, kwargs); returns int8 counts of a single line (dominant = low)"""
    r = r or syn.rng()
    tn, td = 1e9 / bitrate, 1e9 / data_rate
    seq = [(1, 0)] * idle_bits
    for f in frames:
        seq += canfd_frame(f[0], f[1], **(f[2] if len(f) > 2 else {}))
    seq += [(1, 0)] * 10
    toggles, t, cur = [], t0_ns, 1
    for b, ph in seq:
        dur = {0: tn, 1: td, 2: sp * tn + (1 - sp) * td, 3: sp * td + (1 - sp) * tn}[ph]
        if b != cur:
            toggles.append(t)
            cur = b
        t += dur
    return syn.to_adc(syn.toggles_render(True, toggles, lo, hi, period_ns, t0_ns), r, noise)
