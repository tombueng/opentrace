"""DMX512: break, mark after break, start code and slots (250 kbaud 8N2)."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import signal as sg
from .base import DecodeResult
from .uart import decode_stream

BIT_NS = 4000.0


@dataclass
class DmxFrame:
    t_break: float | None       # samples; None if the record starts inside the break
    break_us: float | None      # measured length (lower bound if cut)
    mab_us: float | None
    start_code: int | None
    slots: list = field(default_factory=list)
    complete: bool = False      # followed by the next break inside the record
    errors: int = 0
    break_cut: bool = False


def decode_dmx(x, period_ns, prep=None, source="ch1", differential=False):
    prep = prep or sg.prepare(x, period_ns)
    lv = prep.levels
    if not (lv.usable and lv.bimodal) or period_ns > 1300:
        return None
    w = prep.wave
    n = prep.n
    T = BIT_NS / period_ns
    breaks = []                         # (start, end, cut_start)
    for a, b, lvl in w.runs():
        if lvl:
            continue
        dur_us = (b - a) * period_ns / 1e3
        # a character is at most 9 bits = 36 us low, so any low run >= 40 us is a break (or an error)
        if dur_us >= 40:
            breaks.append((a, b, a == 0.0))
    frames = []
    for i, (a, b, cut) in enumerate(breaks):
        brk_us = (b - a) * period_ns / 1e3
        if b >= n:                              # break runs to the end of the record
            frames.append(DmxFrame(None if cut else a, brk_us, None, None, [], False, 0, cut))
            continue
        k = w.edge_after(b + 0.01, rising=False)
        mab_end = w.t[k] if k is not None else n
        mab_us = (mab_end - b) * period_ns / 1e3
        t_next = breaks[i + 1][0] if i + 1 < len(breaks) else n
        fr, trunc, _ = decode_stream(w, T, n, 8, "N", 2, t_from=b, t_to=t_next)
        ok = [f for f in fr if f.ok]
        # contiguous slots from the start code
        errs = len(fr) - len(ok)
        data = [f.byte for f in ok]
        df = DmxFrame(None if cut else a, brk_us, mab_us, data[0] if data else None, data[1:], i + 1 < len(breaks),
                      errs, cut)
        frames.append(df)
    if frames and any(f.start_code is not None for f in frames):
        pass
    if not frames:
        # no break in record: plain 250 kBd 8N2 stream?
        fr, trunc, lead = decode_stream(w, T, n, 8, "N", 2)
        good = [f for f in fr if f.ok]
        if len(good) >= 3 and len(good) / max(len(fr), 1) > 0.9:
            res = DecodeResult("DMX512", 0.5 if len(good) >= 8 else 0.45, [f"{len(good)} slots at 250 kBd 8N2 but no break in the record"],
                               {"bit_ns": BIT_NS, "slots": [f.byte for f in good]}, [], "", True,
                               ["record lies inside a frame: no break / start code seen"], source,
                               "(slots only)")
            return res
        return None
    full = [f for f in frames if f.start_code is not None]
    if not full:
        f0 = frames[0]
        return DecodeResult("DMX512", 0.3, [f"space of >= {f0.break_us:.0f} us (DMX break is >= 88 us), no data after it in the record"],
                            {"bit_ns": BIT_NS, "break_us": f0.break_us}, frames, "", True,
                            ["break seen but the record ends before the start code"], source)
    f = full[0]
    ok_break = f.break_us is not None and f.break_us >= 88
    ok_mab = f.mab_us is not None and f.mab_us >= 8
    conf = 0.55 + (0.15 if ok_break else 0) + (0.1 if ok_mab else 0) + (0.1 if f.errors == 0 else 0) \
        + (0.05 if len(f.slots) >= 3 else 0)
    if not ok_break and not f.break_cut:
        conf -= 0.3                         # a space shorter than 88 us is no DMX break (PWM at low duty, UART gap)
    if f.errors > max(1, len(f.slots) // 4):
        conf -= 0.3
    if len(f.slots) < 3:
        conf = min(conf, 0.35)              # break + start code alone is weak evidence
    rs = [f"break {f.break_us:.0f} us, MAB {f.mab_us:.1f} us, start code {f.start_code:#04x}, "
          f"{len(f.slots)} slot(s) at 250 kBd 8N2"]
    if not ok_break:
        rs.append("break shorter than 88 us (out of spec)")
    if not ok_mab:
        rs.append("mark after break shorter than 8 us (out of spec)")
    partial = not f.complete or f.break_cut
    notes = []
    if partial:
        notes.append(f"record ends after {len(f.slots)} slot(s): a full universe needs several stitched records")
    text = f"SC {f.start_code:02X}: " + " ".join(f"{v}" for v in f.slots[:24]) + (" ..." if len(f.slots) > 24 else "")
    return DecodeResult("DMX512", float(np.clip(conf, 0.05, 0.98)), rs,
                        {"bit_ns": BIT_NS, "break_us": f.break_us, "mab_us": f.mab_us, "start_code": f.start_code,
                         "n_slots": len(f.slots), "slots": f.slots, "baud": 250000}, frames, text, partial, notes,
                        source, "250k 8N2")
