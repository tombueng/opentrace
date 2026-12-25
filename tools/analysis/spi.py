"""SPI decoder for clock + one data line (mode 0..3 is detected from the data/clock relation)."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import signal as sg
from .base import DecodeResult


@dataclass
class SpiBurst:
    t: float
    bits: list
    data: bytes
    complete: bool          # clock idle before and after inside the record


def _clock_edges(wave):
    return [(wave.t[k], wave.edge_rising(k)) for k in range(len(wave.t))]


def _clock_period(t_r, t_f):
    """Clock period in samples from the same-polarity edges (robust against asymmetric duty / distorted DAC clocks)."""
    best = None
    for tt in (t_r, t_f):
        if len(tt) < 5:
            continue
        d = np.diff(tt)
        mn = np.percentile(d, 20)
        inb = d[d < 1.5 * mn]
        if len(inb) < 4:
            continue
        P = float(np.median(inb))
        reg = float(np.mean(np.abs(inb - P) < 0.15 * P))
        if best is None or (len(inb), reg) > (best[2], best[1]):
            best = (P, reg, len(inb), tt)
    return best


def _try(clk: sg.Prepared, dat: sg.Prepared):
    if len(clk.edges) < 10:
        return None
    cp = _clock_period(clk.wave.rising_times(), clk.wave.falling_times())
    if cp is None:
        return None
    clk = clk.cleaned(max(1.0, 0.12 * cp[0]))          # spikes: shorter than 12 % of a clock period
    dat = dat.cleaned(max(1.0, 0.12 * cp[0]))
    wc, wd = clk.wave, dat.wave
    ce = _clock_edges(wc)
    if len(ce) < 10:
        return None
    t_r, t_f = wc.rising_times(), wc.falling_times()
    cp = _clock_period(t_r, t_f)
    if cp is None:
        return None
    P, reg, _, ref_t = cp
    h = P / 2
    n = clk.n
    G = 2.2 * P
    # bursts = runs of clock periods without a gap
    d = np.diff(ref_t)
    cut = np.nonzero(d > G)[0]
    starts = [0] + list(cut + 1)
    ends = list(cut) + [len(ref_t) - 1]
    lng = max(wc.runs(), key=lambda r: r[1] - r[0])
    cpol = 1 if lng[2] else 0
    # phase of every data change inside a burst relative to the preceding rising clock edge
    rises = np.array(t_r)
    ph_a = ph_b = 0                       # changes in the first / second half of the clock period
    for te in wd.t:
        j = int(np.searchsorted(rises, te, side="right")) - 1
        if j < 0 or j >= len(rises) - 1 or rises[j + 1] - rises[j] > G or te - rises[j] > 1.2 * P:
            continue
        ph = (te - rises[j]) / (rises[j + 1] - rises[j])
        if 0.2 <= ph < 0.95:
            ph_b += 1                     # data changes after the clock falling edge -> sample on the rising edge
        else:
            ph_a += 1
    tot = ph_a + ph_b
    if tot:
        sample_rising = ph_b >= ph_a
        maj = max(ph_a, ph_b) / tot
    else:                                               # no data transitions at all: assume CPHA 0
        sample_rising = cpol == 0
        maj = 0.0
    leading_rising = (cpol == 0)
    cpha = 0 if sample_rising == leading_rising else 1
    mode = cpol * 2 + cpha
    samp_t = t_r if sample_rising else t_f
    samp_t = np.asarray(samp_t)
    bursts = []
    ref_set = ref_t
    for s0, e0 in zip(starts, ends):
        if e0 - s0 + 1 < 4:
            continue
        lo, hi = ref_set[s0] - 0.9 * P, ref_set[e0] + 0.9 * P
        ts = samp_t[(samp_t >= lo) & (samp_t <= hi)]
        bits = [int(wd.level(x)) for x in ts]
        nb = len(bits) // 8 * 8
        data = bytes(int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, nb, 8))
        first, last = ref_set[s0], ref_set[e0]
        complete = first > 2 * P and last < n - 2 * P and len(bits) % 8 == 0
        bursts.append(SpiBurst(float(first), bits, data, complete))
    if not bursts:
        return None
    # setup check: data must be stable at the sampling edge (a data line that switches together with the clock is no SPI)
    dch = np.asarray(wd.t)
    near = 0
    for x in samp_t:
        if len(dch) and np.min(np.abs(dch - x)) < 0.12 * P:
            near += 1
    setup_ok = 1.0 - near / max(len(samp_t), 1)
    allb = b"".join(bu.data for bu in bursts)
    const = len(allb) >= 2 and len(set(allb)) == 1
    return dict(setup_ok=setup_ok, const=const, h=h, reg=reg, cpol=cpol, cpha=cpha, mode=mode, maj=maj, bursts=bursts, tot=tot)


def decode_spi(a, b, period_ns, prep_a=None, prep_b=None):
    pa = prep_a or sg.prepare(a, period_ns)
    pb = prep_b or sg.prepare(b, period_ns)
    for p in (pa, pb):
        if not (p.levels.usable and p.levels.bimodal and len(p.edges) >= 2):
            return None
    best = None
    for clk, dat, order in ((pa, pb, "ch1=CLK ch2=DATA"), (pb, pa, "ch1=DATA ch2=CLK")):
        r = _try(clk, dat)
        if r is None:
            continue
        mult8 = np.mean([len(bu.bits) % 8 == 0 for bu in r["bursts"]])
        sc = 0.25 + 0.2 * r["reg"] + 0.2 * (r["maj"] if r["tot"] >= 4 else min(0.3, r["maj"])) + 0.2 * mult8 \
            + 0.05 * min(len(r["bursts"]), 2)
        if r["setup_ok"] < 0.7:
            sc = min(sc, 0.3)
        if r["const"]:
            sc = min(sc, 0.3)
        if sum(len(bu.data) for bu in r["bursts"]) < 2:
            sc = min(sc, 0.35)                   # not even two complete bytes
        if best is None or sc > best[0]:
            best = (sc, r, order, clk)
    if best is None:
        return None
    sc, r, order, clk = best
    f = 1e9 / (2 * r["h"] * period_ns)
    rs = [f"mode {r['mode']} (CPOL {r['cpol']}, CPHA {r['cpha']}), clock ~ {f / 1e6:.3g} MHz, {order}",
          f"{len(r['bursts'])} burst(s), {sum(len(b.data) for b in r['bursts'])} byte(s)",
          f"data changes follow one clock edge type in {r['maj'] * 100:.0f} % of {r['tot']} cases"]
    partial = any(not b.complete for b in r["bursts"])
    notes = []
    if partial:
        notes.append("first or last burst touches the record border, or its bit count is not a multiple of 8")
    if r["tot"] < 8:
        notes.append("few data transitions: SPI mode is uncertain")
    text = " | ".join(b.data.hex(" ").upper() for b in r["bursts"])
    return DecodeResult("SPI", float(np.clip(sc, 0.05, 0.95)), rs,
                        {"clock_hz": f, "mode": r["mode"], "cpol": r["cpol"], "cpha": r["cpha"], "order": order,
                         "bit_ns": 2 * r["h"] * period_ns}, r["bursts"], text, partial, notes, "pair",
                        f"mode {r['mode']}")
