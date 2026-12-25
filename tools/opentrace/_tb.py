"""Timebase / trigger helpers.  Uses tools/tbtrig.py when it can be imported (it pulls in pyusb through
hantek.py, but never opens a device at import time) and falls back to identical copies otherwise, so the
simulator works on a machine without pyusb."""
from __future__ import annotations

import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

try:                                    # pragma: no cover - depends on the environment
    import tbtrig as _t
except Exception:                       # pyusb missing etc.
    _t = None

NSAMP = 4064
TRIGGER_INDEX = 2022
COUNTS_PER_DIV = 25
TB_MIN, TB_MAX = 9, 31
TB_RT_MAX = 22                          # real-time timebases verified on the device
DELAYS_US = dict(_t.DELAYS_US) if _t else {18: 100, 19: 200, 20: 400, 21: 1000, 22: 2000}
DAC_ZERO = _t.DAC_ZERO if _t else 19347
DAC_PER_COUNT = _t.DAC_PER_COUNT if _t else 70
LEVEL_AT_ZERO = _t.LEVEL_AT_ZERO if _t else -5
SENS_DEFAULT = _t.SENS_DEFAULT if _t else 0x5500
HAVE_TBTRIG = _t is not None


def tb_ps(idx):
    """Time per grid division in ps."""
    return _t.tb_ps(idx) if _t else 2000 * (1, 2, 4)[idx % 3] * 10 ** (idx // 3)


def sample_period_ns(idx):
    return _t.sample_period_ns(idx) if _t else (tb_ps(idx) // 2_000_000) * 10


def level_to_dac(level_counts):
    return _t.level_to_dac(level_counts) if _t else int(round(DAC_ZERO + (LEVEL_AT_ZERO - level_counts) * DAC_PER_COUNT))


def dac_to_level(dac):
    """Inverse of level_to_dac (ADC counts, float)."""
    return LEVEL_AT_ZERO - (dac - DAC_ZERO) / DAC_PER_COUNT


def timebase_image(idx, slope=0, scan=None):
    if _t:
        return _t.timebase_image(idx, slope, scan)
    if not TB_MIN <= idx <= TB_MAX:
        raise ValueError(f"timebase {idx} not supported ({TB_MIN}..{TB_MAX})")
    n = tb_ps(idx) // 2_000_000
    pre = tb_ps(idx) // 984
    acq = pre + 16
    scan = idx >= 23 if scan is None else scan
    return {0x00: 0x8000 | (slope << 3) | (0x80 if scan else 0), 0x01: 0x0200,
            0x02: (n - 1) & 0xFFFF, 0x03: (n - 1) >> 16, 0x0a: 50, 0x0b: 0, 0x10: 0, 0x11: 0, 0x12: 0,
            0x0d: pre & 0xFFFF, 0x0e: (pre >> 16) & 0xFFFF, 0x0f: pre >> 32,
            0x13: acq & 0xFFFF, 0x14: (acq >> 16) & 0xFFFF, 0x15: acq >> 32}


TRIG_EDGE, TRIG_PULSE, TRIG_OVERTIME = 0, 1, 4
WHEN_CODE = {"=": 0x00, "!=": 0x20, ">": 0x40, "<": 0x60}
TIME_MIN_NS, TIME_MAX_NS = 20, 4_000_000_000


def trigger_image(trig_type=TRIG_EDGE, slope=0, neg=0, when=">", time_ns=0, scan=False):
    """reg 0x01, reg 0x00 and the time registers (copy of tbtrig.trigger_image, see there)."""
    if _t:
        return _t.trigger_image(trig_type, slope, neg, when, time_ns, scan)
    if trig_type not in (TRIG_EDGE, TRIG_PULSE, TRIG_OVERTIME):
        raise ValueError(f"trigger type {trig_type} not supported")
    reg0, reg1, seq = 0x8000 | (0x80 if scan else 0), 0x0200, []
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
        ticks = int(time_ns) // 10
        lo, hi = ticks * 95 // 100, ticks * 105 // 100
        seq = [(0x04, ticks & 0xFFFF), (0x05, ticks >> 16), (0x08, lo & 0xFFFF), (0x09, lo >> 16),
               (0x06, hi & 0xFFFF), (0x07, hi >> 16)]
    return reg1, reg0, seq


def config_sequence(idx, slope=0, auto=True, level=None, sens=SENS_DEFAULT, trigger=None, holdoff=None):
    """Register write list for timebase + trigger, same order as tbtrig.configure (RunSyncAcqParamInSPS).
    trigger: None (edge) or dict(type=TRIG_PULSE|TRIG_OVERTIME, neg=0, when='>', time_ns=...).
    holdoff: trigger hold-off in clocks of 10 ns (None = 50, 500 ns, what the firmware always wrote)."""
    img = timebase_image(idx, slope)
    hold = 50 if holdoff is None else int(holdoff)
    tr = dict(trigger or {})
    reg1, reg0, tseq = trigger_image(tr.get("type", TRIG_EDGE), slope, tr.get("neg", 0), tr.get("when", ">"),
                                     tr.get("time_ns", 0), idx >= 23)
    seq = [
        (0x01, reg1), (0x00, reg0), *tseq,
        (0x02, img[0x02]), (0x03, img[0x03]),
        (0x13, img[0x13]), (0x14, img[0x14]), (0x15, img[0x15]),
        (0x10, 0), (0x11, 0), (0x12, 0),
        (0x0d, img[0x0d]), (0x0e, img[0x0e]), (0x0f, img[0x0f]),
        (0x2d, 2), (0x2d, 0), ("sleep", 1),
        (0x01, reg1),
        (0x0a, hold & 0xFFFF), (0x0b, hold >> 16),
        (0x2e, 1 if auto else 0),
        (0x2e, (1 if auto else 0) | 2), (0x2e, 1 if auto else 0),
    ]
    if level is not None:
        dac = level_to_dac(level)
        seq += [(0x18, dac), (0x19, 0x30), (0x1a, dac), (0x1b, 0x30)]
    if sens is not None:
        seq += [(0x22, sens), (0x23, 0x30)]
    seq += [(0x2d, 2), (0x2d, 0)]
    return seq


def tb_index_for_period(period_ns, lo=TB_MIN, hi=TB_RT_MAX):
    import math
    return min(range(lo, hi + 1), key=lambda i: abs(math.log(sample_period_ns(i) / period_ns)))


def time_per_div_s(idx):
    return tb_ps(idx) * 1e-12
