"""UART / RS-232 / RS-485 decoder (auto baud, 7/8 data bits, N/E/O parity, 1/2 stop bits)."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import signal as sg
from .base import DecodeResult, bytes_to_text, fmt_rate

STD_BAUDS = [300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 38400, 57600, 76800, 115200, 230400, 250000,
             460800, 500000, 921600, 1000000, 2000000]
MIN_T = 3.5                  # shortest bit time in samples that is trusted (below: edge positions alias)
FORMATS = [(8, "N", 1), (8, "E", 1), (8, "O", 1), (7, "E", 1), (7, "O", 1), (8, "N", 2), (7, "N", 1)]


@dataclass
class UartFrame:
    t: float                # start-bit edge, samples
    byte: int
    ok: bool                # start, stop and parity bits valid
    parity_ok: bool | None
    stop_ok: bool


def decode_stream(wave, T, n, nbits=8, parity="N", stop=1, t_from=0.0, t_to=None, max_frames=100000):
    """Decode UART frames from a wave whose idle level is high.

    Returns (frames, truncated, lead_cut): ``truncated`` = a start bit was found whose frame does not fit in
    the record, ``lead_cut`` = the record starts with the line low (we are inside a character)."""
    frames = []
    t = t_from
    nfr = 1 + nbits + (1 if parity != "N" else 0) + stop
    end = n if t_to is None else t_to
    truncated = False
    lead_cut = not wave.init and t_from == 0.0
    while len(frames) < max_frames:
        k = wave.edge_after(t, rising=False)
        if k is None:
            break
        ts = wave.t[k]
        if ts > end:
            break
        if ts + nfr * T > n + 1e-9:
            truncated = True
            break
        if not wave.level(ts + 0.5 * T) is False:
            t = ts + 0.5 * T
            continue
        val = 0
        for i in range(nbits):
            if wave.level(ts + (1 + i + 0.5) * T):
                val |= 1 << i
        pok = None
        pos = 1 + nbits
        if parity != "N":
            pb = int(wave.level(ts + (pos + 0.5) * T))
            ones = bin(val).count("1") + pb
            pok = (ones % 2 == 0) if parity == "E" else (ones % 2 == 1)
            pos += 1
        sok = all(wave.level(ts + (pos + j + 0.5) * T) for j in range(stop))
        ok = sok and (pok is not False)
        frames.append(UartFrame(float(ts), val, ok, pok, sok))
        t = ts + (nfr - 0.5) * T if ok else ts + 0.9 * T
    return frames, truncated, lead_cut


def _score(frames, lead_cut):
    fr = frames[1:] if (lead_cut and frames and not frames[0].ok) else frames
    good = sum(f.ok for f in fr)
    bad = len(fr) - good
    return good - 3 * bad, good, bad


def _rate_candidates(grid_T_samples, period_ns):
    """Candidate bit times in samples: measured, plus standard rates near it (also T/2, 2T)."""
    out = []
    est_ns = grid_T_samples * period_ns
    for mult in (1.0, 0.5, 2.0):
        ns = est_ns * mult
        rate = 1e9 / ns
        snapped = sg.snap_rate(rate, STD_BAUDS, 0.03)
        if snapped:
            out.append((1e9 / snapped / period_ns, snapped, True))
        elif mult == 1.0:
            out.append((ns / period_ns, rate, False))
    seen, res = set(), []
    for T, r, s in out:
        key = round(T, 3)
        if key not in seen:
            seen.add(key)
            res.append((T, r, s))
    return res


def decode_uart(x, period_ns, baud=None, prep=None, source="ch1", differential=False):
    """Find baud rate and frame format, decode text.  Returns DecodeResult or None."""
    prep = prep or sg.prepare(x, period_ns)
    lv = prep.levels
    if not (lv.usable and lv.bimodal and len(prep.edges) >= 2):
        return None
    n = prep.n
    widths = np.diff(prep.edges.t)
    grid = sg.estimate_bit_time(widths) if len(widths) else None
    if baud:
        cands = [(1e9 / baud / period_ns, baud, True)]
    elif grid is not None:
        cands = _rate_candidates(grid.T, period_ns)
    else:
        return None
    best = None
    for ci, (T, rate, snapped) in enumerate(cands):
        if T < MIN_T or (not snapped and rate > 2.1e6):
            continue
        for inv in (False, True):
            wv = prep.cleaned(0.35 * T).wave
            wave = wv.inverted() if inv else wv
            for fmt in FORMATS:
                frames, trunc, lead = decode_stream(wave, T, n, *fmt)
                sc, good, bad = _score(frames, lead)
                # prior: the rate measured from the narrowest pulses is right unless another one decodes clearly more
                key = (sc + (3 if ci == 0 else 0), -FORMATS.index(fmt), not inv, snapped)
                if best is None or key > best[0]:
                    best = (key, T, rate, snapped, inv, fmt, frames, trunc, lead, good, bad)
    if best is None:
        return None
    _, T, rate, snapped, inv, fmt, frames, trunc, lead, good, bad = best
    nbits, par, stop = fmt
    idle_low = inv                       # logic-1 (idle/mark) is the *low* voltage level
    if good == 0:
        notes = ["record holds less than one complete character"]
        res = DecodeResult("UART", 0.2 if grid and grid.n >= 2 and snapped else 0.1,
                           [f"{len(prep.edges)} edges; narrowest pulse suggests {fmt_rate(rate)} (unverified)"],
                           {"baud": rate, "bit_ns": T * period_ns, "snapped": snapped}, [], "", True, notes)
        res.source = source
        return res
    fr_ok = [f for f in frames if f.ok]
    # 2 stop bits? only if back-to-back characters are spaced by 11 bit times
    if fmt == (8, "N", 1) and len(fr_ok) >= 3:
        d = np.diff([f.t for f in fr_ok]) / T
        b2b = [v for v in d if v < 11.7]
        if sum(1 for v in b2b if 10.7 <= v <= 11.3) >= 2 and not any(9.5 <= v <= 10.4 for v in b2b):
            fmt, nbits, par, stop = (8, "N", 2), 8, "N", 2
    if fmt == (8, "N", 1) and len(fr_ok) >= 5 and any(f.byte >= 0x80 for f in fr_ok):
        # 7E1 / 7O1 frames have the same length as 8N1: the 8th "data bit" is then the parity bit
        for pp in ("E", "O"):
            if all((bin(f.byte).count("1") % 2 == 0) == (pp == "E") for f in fr_ok):
                fmt, nbits, par = (7, pp, 1), 7, pp
                for f in fr_ok:
                    f.byte &= 0x7F
                    f.parity_ok = True
                break
    data = bytes(f.byte for f in fr_ok)
    text = bytes_to_text(data)
    printable = sum(1 for b in data if 32 <= b < 127 or b in (9, 10, 13)) / len(data)
    err_ratio = bad / max(good + bad, 1)
    conf = 0.35 + 0.1 * min(good, 5) - 0.6 * err_ratio + (0.1 if snapped else 0.0) + (0.05 if printable >= 0.9 else 0.0)
    if len(set(data)) == 1 and good >= 4 and len(prep.edges) >= 8:
        # a clean periodic square wave decodes as 0x55 / 0xFF ... : very weak evidence
        w = np.diff(prep.edges.t)
        if np.std(w) < 0.05 * np.mean(w):
            conf = min(conf, 0.3)
    w = np.diff(prep.edges.t)
    if len(w) >= 8:
        med = float(np.median(w))
        if np.mean(np.abs(w - med) < 0.2 * med) >= 0.85:
            conf = min(conf, 0.3)               # all pulses equal: a clock / square wave, not data
            note_clock = True
        else:
            note_clock = False
    else:
        note_clock = False
    # pulse widths must be integer multiples of the bit time (a PWM / ramp has arbitrary widths) and a UART is not periodic
    wc = np.diff(prep.cleaned(0.35 * T).edges.t)
    resid = 0.0
    if len(wc) >= 6:
        q = wc / T
        resid = float(np.sqrt(np.mean((q - np.rint(np.maximum(q, 1))) ** 2)))
        if resid > 0.2:
            conf = min(conf, 0.25)
        elif resid > 0.12:
            conf *= 0.7
        if len(wc) >= 8 and np.mean(q < 1.5) < 0.1:
            conf = min(conf, 0.35)               # no single-bit pulses at all: the real bit time is a multiple of this rate
        rt = prep.cleaned(0.35 * T).edges.times(True)
        if len(rt) >= 6:
            dr = np.diff(rt)
            if np.std(dr) < 0.03 * np.mean(dr):
                conf = min(conf, 0.3)            # strictly periodic edges: a carrier, not data
                note_clock = True
    if fmt == (8, "N", 2) and abs(rate - 250000) / 250000 < 0.03 and printable < 0.5:
        conf = min(conf, 0.55)                   # 250 kBd 8N2 is the DMX512 slot format
    distinct = len(set(data))
    if (len(data) >= 5 and distinct <= 2 and not (distinct == 2 and printable >= 0.99)) or (len(data) >= 3 and distinct == 1 and data[0] in (0, 0xFF)):
        conf = min(conf, 0.3)                    # a clock / PWM / idle level decodes as one or two repeated bytes
        note_const = True
    else:
        note_const = False
    if bad >= max(3, good):
        conf = min(conf, 0.3)                    # more framing errors than frames: wrong rate or not a UART
    conf = float(np.clip(conf, 0.05, 0.97))
    swing_neg = lv.low < -20 and lv.high > 20
    if differential:
        variant = "RS-485"
    elif idle_low and swing_neg:
        variant = "RS-232"
    else:
        variant = "TTL"
    fmt_s = f"{nbits}{par}{stop}"
    reasons = [f"{good} valid frame(s), {bad} framing/parity error(s) at {rate:.0f} Bd {fmt_s}"]
    if grid is not None and snapped:
        meas = 1e9 / (grid.T * period_ns)
        reasons.append(f"measured {meas:.0f} Bd ({(meas / rate - 1) * 100:+.1f} %), snapped to standard rate")
    if printable >= 0.9:
        reasons.append("text is printable ASCII")
    if idle_low:
        reasons.append("idle level is low (inverted / RS-232 polarity)")
    partial = bool(trunc or lead)
    if not partial and frames:
        tail = n - (frames[-1].t + (1 + nbits + (par != "N") + stop) * T)
        partial = tail < 2 * T
    first = frames[0].t if frames else 0
    if first < 2 * T and not lead:
        partial = True
    notes = []
    if partial:
        notes.append("record cuts the message: text may be incomplete")
    if note_clock:
        notes.append("all pulses have the same width: looks like a clock or square wave, not UART data")
    if note_const:
        notes.append("decoded bytes are (almost) constant: looks like a clock, PWM or idle line, not UART data")
    if bad:
        notes.append(f"{bad} character(s) failed framing/parity and are not in the text")
    return DecodeResult("UART", conf, reasons,
                        {"baud": rate, "bit_ns": T * period_ns, "format": fmt_s, "snapped": snapped,
                         "n_frames": good, "errors": bad, "idle_low": idle_low, "frame_ns": T * period_ns *
                         (1 + nbits + (par != "N") + stop)},
                        frames, text, partial, notes, source, f"{variant} {fmt_s}")
