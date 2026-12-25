"""I2C decoder (two channels, SDA/SCL assignment is detected)."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import signal as sg
from .base import DecodeResult


@dataclass
class I2cTxn:
    t: float
    addr: int | None = None
    rw: int | None = None                  # 0 = write, 1 = read
    addr_ack: bool | None = None
    data: list = field(default_factory=list)     # [(byte, ack)]
    stop: bool = False
    restart: bool = False                  # started by a repeated START
    leftover_bits: int = 0
    ten_bit: bool = False

    @property
    def complete(self):
        return self.addr is not None and self.stop and self.leftover_bits == 0


def _decode(sda: sg.Prepared, scl: sg.Prepared):
    ws, wc = sda.wave, scl.wave
    ev = []
    for k, t in enumerate(ws.t):
        if wc.level(t):
            ev.append((t, "S" if not ws.edge_rising(k) else "P", 0))
    rt = wc.rising_times()
    ft = wc.falling_times()
    hi = [f - r for r in rt for f in ft[ft > r][:1]]
    hhalf = 0.5 * float(np.median(hi)) if hi else 1.0
    for r in rt:
        ev.append((r, "B", int(ws.level(r + hhalf * 0.5))))
    ev.sort(key=lambda e: (e[0], {"S": 0, "P": 0, "B": 1}[e[1]]))
    txns, cur, bits = [], None, []
    orphan_bits = 0
    for t, kind, v in ev:
        if kind == "S":
            if cur is not None:
                if len(bits) == 1:
                    bits = []                  # SCL pulse that sets up the repeated START
                cur.leftover_bits = len(bits)
                txns.append(cur)
            cur = I2cTxn(t, restart=cur is not None)
            bits = []
        elif kind == "P":
            if cur is None:
                continue
            if len(bits) == 1 and cur.addr is not None:
                bits = []                      # SCL pulse that sets up the STOP condition
            cur.leftover_bits = len(bits)
            cur.stop = True
            txns.append(cur)
            cur, bits = None, []
        else:
            if cur is None:
                orphan_bits += 1
                continue
            bits.append(v)
            if len(bits) == 9:
                val = int("".join(map(str, bits[:8])), 2)
                ack = bits[8] == 0
                if cur.addr is None:
                    cur.addr, cur.rw, cur.addr_ack = val >> 1, val & 1, ack
                    cur.ten_bit = (val >> 3) == 0b11110
                else:
                    cur.data.append((val, ack))
                bits = []
    if cur is not None:
        cur.leftover_bits = len(bits)
        txns.append(cur)
    n_sp = sum(1 for e in ev if e[1] in ("S", "P"))
    n_b = sum(1 for e in ev if e[1] == "B")
    # SCL frequency from clock periods inside the transactions
    f = None
    if len(rt) >= 3:
        d = np.diff(rt)
        mn = np.percentile(d, 25)
        inb = d[d < 1.5 * mn]
        if len(inb):
            f = 1e9 / (float(np.median(inb)) * sda.period_ns)
    return txns, orphan_bits, f, n_sp, n_b


def decode_i2c(a, b, period_ns, prep_a=None, prep_b=None):
    """a, b: the two channels in any order.  Returns the best DecodeResult or None."""
    pa = prep_a or sg.prepare(a, period_ns)
    pb = prep_b or sg.prepare(b, period_ns)
    for p in (pa, pb):
        if not (p.levels.usable and p.levels.bimodal and len(p.edges) >= 2):
            return None
        if not p.wave.runs():
            return None
    best = None
    for sda, scl, order in ((pa, pb, "ch1=SDA ch2=SCL"), (pb, pa, "ch1=SCL ch2=SDA")):
        # both lines idle high
        idle = [max(r_.wave.runs(), key=lambda r: r[1] - r[0])[2] for r_ in (sda, scl)]
        txns, orphan, f, n_sp, n_b = _decode(sda, scl)
        with_addr = [t for t in txns if t.addr is not None]
        if not with_addr:
            continue
        acked = sum(1 for t in with_addr if t.addr_ack)
        stops = sum(1 for t in with_addr if t.stop)
        sc = 0.35 + 0.25 * (acked / len(with_addr)) + 0.1 * (stops > 0) + 0.1 * all(idle)
        if f and any(abs(f - s) / s < 0.2 for s in (10e3, 50e3, 100e3, 400e3, 1e6)):
            sc += 0.1
        sc -= 0.15 * sum(1 for t in with_addr if t.leftover_bits and t.stop)
        sc -= 0.2 if not sda.wave.runs()[0] else 0
        if n_sp > 0.3 * n_b + 2:
            sc = min(sc, 0.3)                    # SDA switches while SCL is high all the time: no I2C
        if acked == 0:
            sc = min(sc, 0.45)
        if all(t.addr <= 0x07 or t.addr >= 0x78 for t in with_addr):
            sc = min(sc, 0.45)                   # only reserved addresses (general call, 10-bit prefix): probably not I2C
        if not (f and any(abs(f - s_) / s_ < 0.25 for s_ in (10e3, 50e3, 100e3, 400e3, 1e6, 3.4e6))):
            sc = min(sc, 0.5)
        if best is None or sc > best[0]:
            best = (sc, txns, orphan, f, order, sda, scl)
    if best is None:
        return None
    sc, txns, orphan, f, order, sda, scl = best
    with_addr = [t for t in txns if t.addr is not None]
    rs = [f"{len(with_addr)} transaction(s), {order}"]
    if f:
        rs.append(f"SCL ~ {f / 1e3:.0f} kHz")
    ack = sum(1 for t in with_addr if t.addr_ack)
    rs.append(f"{ack} of {len(with_addr)} address byte(s) acknowledged")
    partial = bool(orphan or any(not t.complete for t in txns) or not txns[-1].stop)
    notes = []
    if partial:
        notes.append("record starts or ends inside a transaction")
    if any(t.ten_bit for t in with_addr):
        notes.append("10-bit address prefix seen: second address byte is shown as data")
    text = "; ".join(f"{'R' if t.rw else 'W'} {t.addr:02X}{'' if t.addr_ack else '(NAK)'}: " +
                     " ".join(f"{d:02X}{'' if k else '!'}" for d, k in t.data) for t in with_addr)
    return DecodeResult("I2C", float(np.clip(sc, 0.05, 0.97)), rs,
                        {"scl_hz": f, "bit_ns": (1e9 / f / 1 if f else None), "addresses": sorted({t.addr for t in with_addr}),
                         "order": order}, txns, text, partial, notes, "pair", order)
