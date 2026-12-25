#!/usr/bin/env python3
"""Own timebase and trigger via ownd (digital FPGA registers only).

    python3 tools/tbtrig.py sweep            # step through timebases 9..22, measure frequency
    python3 tools/tbtrig.py set <idx> [rise|fall] [auto|normal]

The analog front end (relays, dividers, amplifiers, position DACs) is not touched; ownd does not let
such registers through (allow-list allowed_write in target/ownd.c).
Formulas: docs/acquisition.md (section 3), cross-checked against tools/data/timebase_table.json.
"""
import json
import struct
import sys
from pathlib import Path

import numpy as np

import hantek
import ownd_client as oc

ROOT = Path(__file__).resolve().parent.parent
NSAMP = 4064
DELAYS_US = {18: 100, 19: 200, 20: 400, 21: 1000, 22: 2000}   # s_iReadFifoDelay[tb-18]
TB_MIN, TB_MAX = 9, 31          # 2 µs/div .. 40 s/div; faster timebases need the interpolation registers


def tb_ps(idx):
    """Time per grid division in picoseconds: 2 ns * {1,2,4} * 10^(idx/3)."""
    return 2000 * (1, 2, 4)[idx % 3] * 10 ** (idx // 3)


def sample_period_ns(idx):
    return (tb_ps(idx) // 2_000_000) * 10     # N clocks of 10 ns


def timebase_image(idx, slope=0, scan=None):
    """Digital registers for timebase idx (9..31): {register: value}. slope 0 = rising."""
    if not TB_MIN <= idx <= TB_MAX:
        raise ValueError(f"timebase {idx} not supported ({TB_MIN}..{TB_MAX})")
    n = tb_ps(idx) // 2_000_000
    pre = tb_ps(idx) // 984
    acq = pre + 16
    scan = idx >= 23 if scan is None else scan
    img = {
        0x00: 0x8000 | (slope << 3) | (0x80 if scan else 0),     # bit 15 always, bits 0..2 edge(0), bit 3 slope, bit 7 scan
        0x01: 0x0200,
        0x02: (n - 1) & 0xFFFF, 0x03: (n - 1) >> 16,
        0x0a: 50, 0x0b: 0,                                         # hold-off 50 clocks
        0x10: 0, 0x11: 0, 0x12: 0,                                 # delay
        0x0d: pre & 0xFFFF, 0x0e: (pre >> 16) & 0xFFFF, 0x0f: pre >> 32,
        0x13: acq & 0xFFFF, 0x14: (acq >> 16) & 0xFFFF, 0x15: acq >> 32,
    }
    return img


TRIG_EDGE, TRIG_PULSE, TRIG_OVERTIME = 0, 1, 4             # reg 0x00 bits 2..0 (docs/trigger_types.md 2.1)
WHEN_CODE = {"=": 0x00, "!=": 0x20, ">": 0x40, "<": 0x60}   # reg 0x00 bits 6..5
TIME_MIN_NS, TIME_MAX_NS = 20, 4_000_000_000
CLK_NS = 10                                                 # trigger clock for the timebases 9..22 (and above)


def trigger_image(trig_type=TRIG_EDGE, slope=0, neg=0, when=">", time_ns=0, scan=False):
    """reg 0x01, reg 0x00 and (pulse/overtime) the time registers 0x04..0x09, formed completely so that switching the
    type leaves no stale bits. Pulse (confirmed on the device): reg1 0x0204, reg0 0x8001|neg<<4|cond;
    overtime (untested): reg1 0x0202, reg0 0x8004|neg<<4. Returns the register write list in the order of the C port."""
    if trig_type not in (TRIG_EDGE, TRIG_PULSE, TRIG_OVERTIME):
        raise ValueError(f"trigger type {trig_type} not supported")
    reg0 = 0x8000 | (0x80 if scan else 0)
    reg1 = 0x0200
    seq = []
    if trig_type == TRIG_EDGE:
        reg0 |= slope << 3
    else:
        if when not in WHEN_CODE:
            raise ValueError(f"condition must be one of {sorted(WHEN_CODE)}")
        if not TIME_MIN_NS <= time_ns <= TIME_MAX_NS:
            raise ValueError(f"time must be {TIME_MIN_NS} ns .. {TIME_MAX_NS} ns")
        reg0 |= trig_type | (1 if neg else 0) << 4
        if trig_type == TRIG_PULSE:
            reg0 |= WHEN_CODE[when]
        reg1 |= 0x04 if trig_type == TRIG_PULSE else 0x02
        ticks = int(time_ns) // CLK_NS
        lo, hi = ticks * 95 // 100, ticks * 105 // 100
        seq = [(0x04, ticks & 0xFFFF), (0x05, ticks >> 16), (0x08, lo & 0xFFFF), (0x09, lo >> 16),
               (0x06, hi & 0xFFFF), (0x07, hi >> 16)]
    return reg1, reg0, seq


def check_table():
    """Check the formulas against the register images in tools/data/timebase_table.json."""
    table = json.loads((ROOT / "tools" / "data" / "timebase_table.json").read_text())
    bad = 0
    for idx in range(TB_MIN, TB_MAX + 1):
        mine, ref = timebase_image(idx), table[str(idx)]
        for reg, val in mine.items():
            if reg in (0x0b, 0x0d, 0x0e, 0x0f, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x00, 0x01, 0x02, 0x03, 0x0a) and ref[reg] != val:
                print(f"idx {idx} reg {reg:#04x}: computed {val}, table {ref[reg]}")
                bad += 1
    return bad


def write_regs(dso, items):
    """items: list of (register, value) or ('sleep', units of 10 µs)."""
    payload = b""
    for reg, val in items:
        payload += struct.pack("<BBH", 1, 0, val) if reg == "sleep" else struct.pack("<BBH", 0, reg, val)
    reply = oc._request(dso, 0x60, payload)
    if reply[:1] != b"\x00":
        raise IOError(f"ownd rejected the write: {reply.hex()}")


def read_regs(dso, first, count):
    reply = oc._request(dso, 0x61, bytes([first, count]))
    return list(struct.unpack(f"<{len(reply) // 2}H", reply))


def acquire(dso, delay_us=0, timeout_ms=3000):
    """Fetch one record. Returns (status, ch1, ch2, extra); ch1/ch2 are None on timeout."""
    reply = oc._request(dso, 0x62, struct.pack("<IH", delay_us, timeout_ms), timeout=timeout_ms + 3000)
    if reply[0] != 0:
        return {"ok": False, "status": struct.unpack("<H", reply[1:3])[0]}, None, None
    status, count, void, tdc, cnt = struct.unpack("<HHHBI", reply[1:12])
    data = np.frombuffer(reply[12:12 + 2 * NSAMP], dtype=np.int8)
    return ({"ok": True, "status": status, "count": count, "void": void, "tdc": tdc, "cnt": cnt},
            data[:NSAMP].copy(), data[NSAMP:].copy())


DAC_ZERO = 19347        # dc_trig_volt[0].zero: level DAC code at level 0
DAC_PER_COUNT = 70      # measured: 1 ADC count at the trigger point = 70 DAC steps (level rises as the code falls)
LEVEL_AT_ZERO = -5      # measured: at code DAC_ZERO the scope triggers at -5 counts (comparator and ADC offset)
SENS_DEFAULT = 0x5500   # vendor value: 0x39c0 for V/div >= 10 mV; with it this setup mis-triggers on every second acquisition


def level_to_dac(level_counts):
    """Trigger level in ADC counts (25 per division) -> level DAC code (0x18/0x1a)."""
    return int(round(DAC_ZERO + (LEVEL_AT_ZERO - level_counts) * DAC_PER_COUNT))


def configure(dso, idx, slope=0, auto=True, level=None, sens=SENS_DEFAULT, trigger=None):
    """Set timebase and trigger, in the order of RunSyncAcqParamInSPS (docs/acquisition.md 3.3).

    level: trigger level in ADC counts, None = leave the level DAC unchanged. sens: sensitivity DAC 0x22
    (None = unchanged). trigger: None (edge) or dict(type=TRIG_PULSE|TRIG_OVERTIME, neg=0, when=">", time_ns=...)."""
    img = timebase_image(idx, slope)
    tr = dict(trigger or {})
    reg1, reg0, tseq = trigger_image(tr.get("type", TRIG_EDGE), slope, tr.get("neg", 0), tr.get("when", ">"),
                                     tr.get("time_ns", 0), idx >= 23)
    seq = [
        (0x01, reg1),                                    # type bits 0x02/0x04 (pulse/overtime) only here, bit 7 and bit 0 off
        (0x00, reg0),                                    # bits 11..14 off, type, edge/slope or direction/condition
    ] + tseq + [
        (0x02, img[0x02]), (0x03, img[0x03]),            # sample divider
        (0x13, img[0x13]), (0x14, img[0x14]), (0x15, img[0x15]),
        (0x10, 0), (0x11, 0), (0x12, 0),
        (0x0d, img[0x0d]), (0x0e, img[0x0e]), (0x0f, img[0x0f]),
        (0x2d, 2), (0x2d, 0), ("sleep", 1),              # flush FIFO
        (0x01, reg1),
        (0x0a, 50), (0x0b, 0),                           # hold-off
        (0x2e, 1 if auto else 0),                        # auto trigger
        (0x2e, (1 if auto else 0) | 2), (0x2e, 1 if auto else 0),   # latch hold-off (pulse on bit 1)
    ]
    if level is not None:
        dac = level_to_dac(level)
        seq += [(0x18, dac), (0x19, 0x30), (0x1a, dac), (0x1b, 0x30)]
    if sens is not None:
        seq += [(0x22, sens), (0x23, 0x30)]
    seq += [(0x2d, 2), (0x2d, 0)]
    write_regs(dso, seq)


def dominant_freq(sig, period_ns):
    """Fundamental frequency in Hz: spectrum peak (Hann window, 16x zero-padded, parabolic refinement)."""
    s = sig.astype(float) - sig.astype(float).mean()
    if np.ptp(s) < 6:
        return None
    n = len(s) * 16
    spec = np.abs(np.fft.rfft(s * np.hanning(len(s)), n))
    k = int(np.argmax(spec[2:]) + 2)
    if 1 <= k < len(spec) - 1:
        a, b, c = np.log(spec[k - 1] + 1e-9), np.log(spec[k] + 1e-9), np.log(spec[k + 1] + 1e-9)
        k = k + 0.5 * (a - c) / (a - 2 * b + c)
    return k / (n * period_ns * 1e-9)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sweep"
    if cmd == "check":
        print("Deviations from the table:", check_table())
        return
    d = hantek.HantekDSO()
    if cmd == "set":
        idx = int(sys.argv[2])
        slope = 1 if "fall" in sys.argv else 0
        configure(d, idx, slope, auto="normal" not in sys.argv)
        print("Timebase", idx, "set")
    elif cmd == "sweep":
        first, last = (int(sys.argv[2]), int(sys.argv[3])) if len(sys.argv) > 3 else (TB_MIN, 22)
        for idx in range(first, last + 1):
            configure(d, idx)
            info, c1, c2 = acquire(d, delay_us=DELAYS_US.get(idx, 0), timeout_ms=4000)
            if c1 is None:
                print(idx, "no record", info)
                continue
            p = sample_period_ns(idx)
            print(f"idx {idx:2d} sample period {p:>8} ns  CH1 {c1.min():4d}..{c1.max():4d} f={dominant_freq(c1, p)}  "
                  f"CH2 {c2.min():4d}..{c2.max():4d} f={dominant_freq(c2, p)}  {info}")


if __name__ == "__main__":
    main()
