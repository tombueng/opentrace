"""Bus auto-detection: run all decoders on the available channels and rank the candidates."""
from __future__ import annotations

import numpy as np

from . import signal as sg
from .base import DecodeResult
from .can import decode_can
from .dmx import decode_dmx
from .i2c import decode_i2c
from .onewire import decode_onewire
from .spi import decode_spi
from .uart import decode_uart
from .ws2812 import decode_ws2812

MIN_CONF = 0.15


def _safe(fn, *a, **k):
    try:
        return fn(*a, **k)
    except Exception as exc:                                  # a decoder must never kill the analysis
        r = DecodeResult("error", 0.0, [f"{fn.__module__}: {exc!r}"])
        return r


def pair_correlation(a, b):
    a = np.asarray(a, float)
    b = np.asarray(b, float)
    if a.std() < 1e-9 or b.std() < 1e-9:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


SPECIFIC = {"CAN", "WS2812", "DMX512", "I2C", "SPI", "1-Wire"}


def _dominance(out):
    """A confidently recognised specific bus on a channel explains UART-like frames there; derate UART.
    I2C with acknowledged addresses likewise derates SPI."""
    strong = {"ch1": [], "ch2": []}
    for key, lst in out.items():
        for r in lst:
            if r.protocol in SPECIFIC and r.confidence >= 0.8:
                for ch in (("ch1", "ch2") if key == "pair" else (key,)):
                    strong[ch].append(r)
    for key, lst in out.items():
        chs = ("ch1", "ch2") if key == "pair" else (key,)
        others = [r for ch in chs for r in strong[ch]]
        for r in lst:
            if r.protocol == "UART" and others and r not in others:
                r.confidence *= 0.4
                r.notes.append(f"derated: {others[0].protocol} explains this signal better")
            if r.protocol in ("SPI", "I2C") and key == "pair" and any(
                    o.protocol in ("CAN", "WS2812", "DMX512", "1-Wire") for ch in ("ch1", "ch2") for o in strong[ch]):
                r.confidence *= 0.5
                r.notes.append("derated: a single-channel bus explains the data")
            if r.protocol == "SPI" and any(o.protocol == "I2C" for o in others):
                r.confidence *= 0.6
                r.notes.append("derated: I2C explains this signal better")


def detect_buses(ch1, ch2, period_ns, prep1=None, prep2=None, min_conf=MIN_CONF):
    """Return {"ch1": [...], "ch2": [...], "pair": [...]} lists of DecodeResult sorted by confidence.

    ch1 or ch2 may be None.  For pair decoders: CAN/RS-485/DMX use CH1 = non-inverting line (A / CAN_H),
    CH2 = inverting line (B / CAN_L); I2C and SPI accept any assignment."""
    out = {"ch1": [], "ch2": [], "pair": []}
    preps = {}
    for name, x, p in (("ch1", ch1, prep1), ("ch2", ch2, prep2)):
        if x is None:
            continue
        p = p or sg.prepare(x, period_ns)
        preps[name] = p
        res = [_safe(decode_uart, x, period_ns, prep=p, source=name),
               _safe(decode_can, x, period_ns, prep=p, source=name),
               _safe(decode_ws2812, x, period_ns, prep=p, source=name),
               _safe(decode_dmx, x, period_ns, prep=p, source=name),
               _safe(decode_onewire, x, period_ns, prep=p, source=name)]
        out[name] = [r for r in res if r is not None and r.protocol != "error" and r.confidence >= min_conf]
    if ch1 is not None and ch2 is not None:
        corr = pair_correlation(ch1, ch2)
        pair = []
        pair.append(_safe(decode_i2c, ch1, ch2, period_ns, prep_a=preps["ch1"], prep_b=preps["ch2"]))
        pair.append(_safe(decode_spi, ch1, ch2, period_ns, prep_a=preps["ch1"], prep_b=preps["ch2"]))
        if corr < -0.6:
            d = sg.differential(ch2, ch1)          # CAN_L - CAN_H: recessive high, dominant low
            dd = sg.differential(ch1, ch2)         # A - B: mark high
            for nm, fn, arr, kw in (("can", decode_can, d, {}), ("uart", decode_uart, dd, {}),
                                    ("dmx", decode_dmx, dd, {})):
                r = _safe(fn, arr, period_ns, source="pair", differential=True, **kw)
                pair.append(r)
        res = []
        for r in pair:
            if r is not None and r.protocol != "error" and r.confidence >= min_conf:
                if r.source != "pair":
                    r.source = "pair"
                res.append(r)
        out["pair"] = res
    _dominance(out)
    for k in out:
        out[k].sort(key=lambda r: -r.confidence)
    return out


def flat(detected):
    allr = [r for v in detected.values() for r in v]
    return sorted(allr, key=lambda r: -r.confidence)
