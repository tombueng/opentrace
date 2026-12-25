"""1-Wire (Dallas/Maxim) decoder: reset/presence and time slots, LSB first.  Needs about 2 us/sample or faster."""
from __future__ import annotations

import numpy as np

from . import signal as sg
from .base import DecodeResult

ROM_CMDS = {0x33: "READ ROM", 0x55: "MATCH ROM", 0xCC: "SKIP ROM", 0xF0: "SEARCH ROM", 0xEC: "ALARM SEARCH",
            0x44: "CONVERT T", 0xBE: "READ SCRATCHPAD", 0x4E: "WRITE SCRATCHPAD", 0x48: "COPY SCRATCHPAD",
            0xB8: "RECALL E2", 0xB4: "READ POWER"}


def decode_onewire(x, period_ns, prep=None, source="ch1"):
    prep = prep or sg.prepare(x, period_ns)
    lv = prep.levels
    if not (lv.usable and lv.bimodal and len(prep.edges) >= 2) or period_ns > 8000:
        return None
    w = prep.wave
    lows = [(a, b) for a, b, lvl in w.runs() if not lvl]
    n = prep.n
    us = lambda s: s * period_ns / 1e3
    reset = None
    for a, b in lows:
        if b < n and 400 <= us(b - a) <= 1100:
            reset = (a, b)
            break
    seq_bits, presence, presence_spec = [], None, False
    start = 0.0
    if reset is not None:
        rb = reset[1]
        start = rb
        for a, b in lows:
            if a >= rb and us(a - rb) < 100 and 15 <= us(b - a) <= 300:
                presence_spec = 15 <= us(a - rb) <= 60 and 60 <= us(b - a) <= 240
                presence = (a, b)
                start = b
                break
    slots = [(a, b) for a, b in lows if a >= start and b < n and us(b - a) < 200 and us(b - a) >= 0.8]
    if reset is None and len(slots) < 8:
        return None
    for a, b in slots:
        d = us(b - a)
        seq_bits.append((a, 1 if d < 16 else 0, d))
    if len(seq_bits) < 2 and reset is None:
        return None
    bytes_ = []
    for i in range(0, len(seq_bits) - 7, 8):
        v = sum(b << k for k, (_, b, _) in enumerate(seq_bits[i:i + 8]))
        bytes_.append(v)
    clusters_ok = False
    if seq_bits:
        ones = [d for _, b, d in seq_bits if b]
        zeros = [d for _, b, d in seq_bits if not b]
        clusters_ok = (not ones or max(ones) < 16) and (not zeros or min(zeros) >= 20)
    sc = (0.4 if reset is not None else 0.0) + (0.15 if presence is not None else 0.0) + (0.3 if clusters_ok and len(seq_bits) >= 8 else 0.0) \
        + (0.1 if bytes_ else 0.0) + (0.1 if presence_spec else 0.0)
    grid_ok = False
    if reset is None and len(slots) >= 12:
        # no reset in the record: a regular slot grid (one slot every 60..130 us) with two low-time classes is still 1-Wire
        st = np.array([a for a, _ in slots])
        dd = np.diff(st) * period_ns / 1e3
        med = float(np.median(dd))
        grid_ok = bool(60 <= med <= 95 and np.mean(np.abs(dd - med) < 0.1 * med) >= 0.9)
        if grid_ok and clusters_ok and len(set(b for _, b, _ in seq_bits)) == 2:
            sc = 0.6 + (0.1 if bytes_ and bytes_[0] in ROM_CMDS else 0.0)
    if len(seq_bits) < 8 and presence is None:
        sc = min(sc, 0.45)                  # less than a byte of slots
    if len(bytes_) >= 4 and max(bytes_.count(v) for v in set(bytes_)) >= 0.6 * len(bytes_):
        sc = min(sc, 0.3)
    if len(bytes_) >= 4 and len(set(bytes_)) <= len(bytes_) // 3:
        sc = min(sc, 0.3)                   # 00 00 00 FF FF ...: a pulse train, not ROM data
    if len(bytes_) >= 2 and len(set(bytes_)) == 1:
        sc = min(sc, 0.3)                   # FF FF FF ...: a pulse train / idle, not ROM data
    if presence is None and not grid_ok:
        sc = min(sc, 0.5)
    if reset is None and not grid_ok:
        sc = min(sc, 0.3)                   # without a reset pulse any train of short pulses looks like 1-Wire
    if sc < 0.25:
        return None
    rs = []
    if reset:
        rs.append(f"reset pulse {us(reset[1] - reset[0]):.0f} us" + (f", presence {us(presence[1] - presence[0]):.0f} us" if presence else ", no presence pulse"))
    rs.append(f"{len(seq_bits)} time slot(s), {len(bytes_)} byte(s)")
    names = [ROM_CMDS.get(bytes_[0])] if bytes_ and bytes_[0] in ROM_CMDS else []
    text = " ".join(f"{b:02X}" for b in bytes_) + (f"  ({names[0]})" if names else "")
    leftover = len(seq_bits) % 8
    partial = bool(reset is None or leftover or us(n - seq_bits[-1][0]) < 120 if seq_bits else True)
    notes = ["record does not start with a reset: slot alignment assumed"] if reset is None else []
    return DecodeResult("1-Wire", float(min(sc, 0.9)), rs,
                        {"bit_ns": 70e3 / 8, "n_bytes": len(bytes_), "bytes": bytes_, "reset": reset is not None},
                        bytes_, text, partial, notes, source)
