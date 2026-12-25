"""Stitched decode: telegrams, DMX universes and LED strips from a series of records.

One record (4064 samples) holds a few telegrams at best.  This module decodes a *series* of records and joins the results,
**without inventing data**:

* Records are not gapless.  Between two records lies blind time (dead time, readout, display), so a telegram that is cut at a
  record border is *not* completed from the neighbour.  Every gap is reported as an "unseen gap" with the length estimated
  from the record time stamps (``t_ms`` = end of the record), and the coverage map says which fraction of the time was seen.
* Things are only joined where the signal shows an idle state (a quiet line) on **both** sides of the border:
  UART text lines / messages across a pause between two characters (the joined message is still ``partial`` and carries the gap
  marker), DMX slots anchored by the break, WS2812 pixels anchored by the reset pause.  A cut inside a character / frame /
  pixel is never joined.
* Identical records (the same history record fetched twice) are dropped; every telegram appears once.

Entry point: ``stitch_records(records, protocol="auto", ...) -> StitchResult``.  Input records are ``opentrace.Record``
objects, dicts (``ch1``, ``ch2``, ``period_ns``, ``t_ms``) or tuples ``(ch1, ch2, period_ns, t_ms)``.  ``t_ms`` is the time of
the **end** of the record (last sample); for history records the read time is subtracted.  Plug-ins (I2C names, CAN signal
names, AT / Modbus) live in ``stack.py``.
"""
from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from . import signal as sg
from . import stack
from .base import bytes_to_text
from .buses import detect_buses, flat
from .can import decode_can
from .dmx import decode_dmx
from .i2c import decode_i2c
from .spi import decode_spi
from .uart import decode_stream as _uart_stream, decode_uart
from .ws2812 import decode_ws2812

PROTOCOLS = ("uart", "can", "dmx", "ws2812", "i2c", "spi")
_LABEL = {"UART": "uart", "CAN": "can", "DMX512": "dmx", "WS2812": "ws2812", "I2C": "i2c", "SPI": "spi"}
SINGLE_LINE = ("uart", "can", "dmx", "ws2812")
GAP_MARK = "⟨gap {:.1f} ms⟩"
PAUSE_BITS = 11.0                 # idle of at least 11 bit times cannot occur inside a UART character (max. 10 high bits)


# input records
@dataclass
class Rec:
    index: int                    # position in the sorted, de-duplicated series
    src_index: int                # position in the input list
    t0_ms: float                  # time of the first sample
    t1_ms: float                  # time at the end of the last sample (the record's ``t_ms``)
    period_ns: float
    n: int
    x1: np.ndarray | None
    x2: np.ndarray | None
    res_ms: float = 0.0           # resolution / uncertainty of the time stamp
    digest: str = ""
    seq: object = None            # record number of the device, if known
    pos: int | None = None        # history position, if known
    timebase: int | None = None

    @property
    def span_ms(self):
        return self.t1_ms - self.t0_ms

    def x(self, which):
        return self.x1 if which == "ch1" else self.x2


def _arr(a):
    return None if a is None else np.asarray(a)


def _as_rec(obj, i, live_res_ms):
    info = {}
    seq = pos = tb = None
    res = 0.0
    if isinstance(obj, dict):
        a = obj.get("raw1", obj.get("ch1"))
        b = obj.get("raw2", obj.get("ch2"))
        period = float(obj["period_ns"])
        info = dict(obj.get("info") or {})
        if "t_end_ms" in obj:
            t1 = float(obj["t_end_ms"])
        elif "t_ms" in obj:
            t1 = float(obj["t_ms"])
        elif "timestamp_s" in obj:
            t1 = float(obj["timestamp_s"]) * 1e3
        else:
            raise ValueError(f"record {i}: no time stamp (t_ms)")
        res = float(obj.get("ts_res_ms", 0.0))
        seq, pos, tb = obj.get("rec_seq", info.get("rec_seq")), obj.get("pos", info.get("pos")), obj.get("timebase")
    elif isinstance(obj, (tuple, list)):
        a, b, period, t1 = obj[:4]
        period, t1 = float(period), float(t1)
    else:                                                     # opentrace.Record
        a = getattr(obj, "raw1", None)
        a = a if a is not None else obj.ch1
        b = getattr(obj, "raw2", None)
        b = b if b is not None else getattr(obj, "ch2", None)
        period = float(obj.period_ns)
        info = dict(getattr(obj, "info", None) or {})
        t1 = float(obj.timestamp_s) * 1e3
        tb = getattr(obj, "timebase", None)
        if info.get("from_history"):
            t1 -= float(info.get("read_us", 0)) / 1e3          # the device stores the record after reading it
            res = 1.0                                          # t_ms has 1 ms resolution
            seq, pos = info.get("rec_seq"), info.get("pos")
        else:
            res = 0.0 if "time_ns" in info else live_res_ms     # wall clock of the host: includes USB jitter
    a, b = _arr(a), _arr(b)
    n = len(a if a is not None else b)
    h = hashlib.blake2b(digest_size=12)
    for x in (a, b):
        h.update(b"-" if x is None else np.ascontiguousarray(x).tobytes())
    return Rec(i, i, t1 - n * period * 1e-6, t1, period, n, a, b, res, h.hexdigest(), seq, pos, tb)


def prepare_records(records, live_res_ms=15.0):
    """-> (sorted list of Rec without duplicates, number of duplicates dropped)."""
    out, dups = [], 0
    by_digest = {}
    by_seq = {}
    for i, o in enumerate(records):
        r = _as_rec(o, i, live_res_ms)
        twin = None
        for q in by_digest.get(r.digest, []):
            if abs(q.t1_ms - r.t1_ms) <= max(q.res_ms, r.res_ms) + 1e-6:
                twin = q
        if twin is None and r.seq is not None and r.seq in by_seq and abs(by_seq[r.seq].t1_ms - r.t1_ms) <= 2.0:
            twin = by_seq[r.seq]
        if twin is not None:
            dups += 1
            continue
        by_digest.setdefault(r.digest, []).append(r)
        if r.seq is not None:
            by_seq[r.seq] = r
        out.append(r)
    out.sort(key=lambda r: (r.t1_ms, r.src_index))
    for k, r in enumerate(out):
        r.index = k
    return out, dups


# time line, gaps, coverage
def build_timeline(recs, width=60):
    """-> (gaps, coverage).  A gap is the blind time between two records; its length is estimated from the time stamps
    (``err_ms`` = their uncertainty).  Overlapping records (time stamps that contradict each other) give ``overlap_ms``."""
    gaps = []
    for a, b in zip(recs, recs[1:]):
        g = b.t0_ms - a.t1_ms
        err = a.res_ms + b.res_ms
        gaps.append({"kind": "unseen gap", "after": a.index, "before": b.index, "t0_ms": a.t1_ms,
                     "t1_ms": max(b.t0_ms, a.t1_ms), "length_ms": max(g, 0.0), "err_ms": err,
                     "overlap_ms": (-g if -g > err else 0.0)})
    if not recs:
        return gaps, {"first_ms": None, "last_ms": None, "total_ms": 0.0, "seen_ms": 0.0, "unseen_ms": 0.0,
                      "seen_pct": 0.0, "records": 0, "gaps": 0, "timeline": [], "bar": ""}
    first, last = recs[0].t0_ms, recs[-1].t1_ms
    iv = []
    for r in recs:                                              # union of the seen intervals
        if iv and r.t0_ms <= iv[-1][1]:
            iv[-1][1] = max(iv[-1][1], r.t1_ms)
        else:
            iv.append([r.t0_ms, r.t1_ms])
    seen = sum(b - a for a, b in iv)
    total = last - first
    timeline = []
    for r, nxt in zip(recs, recs[1:] + [None]):
        timeline.append({"kind": "seen", "record": r.index, "t0_ms": r.t0_ms, "t1_ms": r.t1_ms})
        if nxt is not None and nxt.t0_ms > r.t1_ms:
            timeline.append({"kind": "unseen gap", "after": r.index, "t0_ms": r.t1_ms, "t1_ms": nxt.t0_ms})
    bar = ""
    if total > 0:
        for c in range(width):
            c0, c1 = first + total * c / width, first + total * (c + 1) / width
            cov = sum(max(0.0, min(b, c1) - max(a, c0)) for a, b in iv) / (c1 - c0)
            bar += "#" if cov > 0.999 else ("+" if cov > 0.0 else ".")
    else:
        bar = "#" * min(width, 1)
    cov = {"first_ms": first, "last_ms": last, "total_ms": total, "seen_ms": seen, "unseen_ms": max(total - seen, 0.0),
           "seen_pct": (100.0 * seen / total) if total > 0 else 100.0, "records": len(recs), "gaps": len(gaps),
           "timeline": timeline, "bar": bar}
    return gaps, cov


# result types
@dataclass
class Telegram:
    kind: str                       # "UART", "CAN", "DMX512", "WS2812", "I2C", "SPI"
    t_ms: float
    t_end_ms: float
    record: int                     # source record (the first one if the telegram was joined)
    status: str = "complete"        # "complete" | "partial"
    reasons: list = field(default_factory=list)      # why it is partial
    check: str | None = None        # CRC / parity / ACK result
    text: str = ""
    hex: str = ""
    fields: dict = field(default_factory=dict)
    layers: list = field(default_factory=list)       # decoder stacking: [{"layer", "summary", "check"}]
    diff: dict | None = None
    records: list = field(default_factory=list)
    joined: bool = False
    gaps_inside: list = field(default_factory=list)
    id: int = 0

    def to_dict(self):
        return {"id": self.id, "kind": self.kind, "t_ms": self.t_ms, "t_end_ms": self.t_end_ms, "record": self.record,
                "records": self.records or [self.record], "status": self.status, "reasons": self.reasons,
                "check": self.check, "text": self.text, "hex": self.hex, "fields": self.fields, "layers": self.layers,
                "diff": self.diff, "joined": self.joined, "gaps_inside": self.gaps_inside}


@dataclass
class StitchResult:
    protocol: str | None
    source: str | None
    params: dict
    telegrams: list
    records: list
    gaps: list
    coverage: dict
    universe: dict | None = None
    pixels: dict | None = None
    streams: dict = field(default_factory=dict)
    duplicates_dropped: int = 0
    notes: list = field(default_factory=list)

    @property
    def n_complete(self):
        return sum(1 for t in self.telegrams if t.status == "complete")

    @property
    def n_partial(self):
        return sum(1 for t in self.telegrams if t.status == "partial")

    def to_dict(self, max_telegrams=None):
        tg = self.telegrams if max_telegrams is None else self.telegrams[:max_telegrams]
        return {"protocol": self.protocol, "source": self.source, "params": self.params,
                "n_records": len(self.records), "duplicates_dropped": self.duplicates_dropped,
                "n_telegrams": len(self.telegrams), "n_complete": self.n_complete, "n_partial": self.n_partial,
                "telegrams": [t.to_dict() for t in tg], "gaps": self.gaps, "coverage": self.coverage,
                "records": self.records, "universe": self.universe, "pixels": self.pixels, "streams": self.streams,
                "notes": self.notes}

    def text(self, limit=60):
        c = self.coverage
        lines = [f"stitched decode: {self.protocol or 'nothing recognised'}"
                 + (f" ({self.source})" if self.source else "")
                 + (", " + ", ".join(f"{k}={v}" for k, v in self.params.items()) if self.params else ""),
                 f"{len(self.records)} record(s) ({self.duplicates_dropped} duplicate(s) dropped), "
                 f"{len(self.telegrams)} telegram(s): {self.n_complete} complete, {self.n_partial} partial",
                 f"coverage: {c['seen_pct']:.1f} % seen of {c['total_ms']:.1f} ms, {c['gaps']} unseen gap(s), "
                 f"{c['unseen_ms']:.1f} ms unseen",
                 f"  [{c['bar']}]  (# seen, + partly, . unseen gap)"]
        for g in self.gaps[:limit]:
            if g["length_ms"] > 0 or g["overlap_ms"]:
                lines.append(f"  unseen gap after record {g['after']}: {g['length_ms']:.1f} ms (+-{g['err_ms']:.1f})"
                             + (f", records overlap by {g['overlap_ms']:.1f} ms" if g["overlap_ms"] else ""))
        for t in self.telegrams[:limit]:
            extra = ""
            if t.check:
                extra += f" [{t.check}]"
            if t.diff and t.diff.get("changed_bytes"):
                extra += f" diff bytes {t.diff['changed_bytes']}"
            lines.append(f"{t.id:4d} {t.t_ms:12.3f} ms rec {t.record:<3d} {t.status:8s} {t.kind} {t.text}{extra}"
                         + ("".join(f"  <{ly['summary']}>" for ly in t.layers)))
            if t.status == "partial" and t.reasons:
                lines.append(f"       partial: {'; '.join(t.reasons)}")
        if len(self.telegrams) > limit:
            lines.append(f"  ... {len(self.telegrams) - limit} more telegram(s)")
        u = self.universe
        if u:
            lines.append(f"DMX universe: {u['n_seen']} of {u['n_slots']} slots seen (frame length "
                         f"{u['frame_slots'] if u['frame_slots'] else 'unknown'})")
            for r0 in range(0, u["n_slots"], 32):
                row = u["value"][r0:r0 + 32]
                if any(v is not None for v in row):
                    lines.append(f"  {r0 + 1:3d}: " + " ".join("  ." if v is None else f"{v:3d}" for v in row))
        p = self.pixels
        if p:
            lines.append(f"WS2812 strip: {p['n_seen']} of {p['n_leds'] if p['n_leds'] else '?'} LED(s) placed, "
                         f"{len(p['unanchored'])} unanchored fragment(s)")
            for px in p["leds"][:limit]:
                lines.append(f"  LED {px['led']:3d} #{px['r']:02X}{px['g']:02X}{px['b']:02X}  age {px['age_ms']:.1f} ms")
        for n in self.notes:
            lines.append(f"note: {n}")
        return "\n".join(lines)


# helper: signals of a record for a protocol / source
def _signal(rec, proto, source):
    if proto in ("i2c", "spi"):
        if rec.x1 is None or rec.x2 is None:
            return None
        return rec.x1, rec.x2
    if source in ("ch1", "ch2"):
        return rec.x(source)
    if rec.x1 is None or rec.x2 is None:
        return None
    if proto == "can":
        return sg.differential(rec.x2, rec.x1)          # CAN_L - CAN_H: recessive high, dominant low
    return sg.differential(rec.x1, rec.x2)              # A - B: mark high


def _idle_state(prep):
    """State of a record that produced no decode: no edges at all = idle, otherwise unknown."""
    return "idle" if (prep is None or len(prep.edges) == 0) else "unknown"


class _Ctx:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _decode_rec(proto, rec, source, ctx, hint):
    """Decode one record -> (DecodeResult | None, aux dict)."""
    sig = _signal(rec, proto, source)
    if sig is None:
        return None, {"prep": None}
    p = rec.period_ns
    try:
        if proto == "i2c" or proto == "spi":
            pa, pb = sg.prepare(sig[0], p), sg.prepare(sig[1], p)
            res = decode_i2c(sig[0], sig[1], p, pa, pb) if proto == "i2c" else decode_spi(sig[0], sig[1], p, pa, pb)
            return res, {"prep": pa, "prep_b": pb}
        prep = sg.prepare(sig, p)
        diff = source == "pair"
        if proto == "uart":
            res = decode_uart(sig, p, baud=hint, prep=prep, source=source, differential=diff)
        elif proto == "can":
            res = decode_can(sig, p, prep=prep, source=source, differential=diff, rate=hint)
        elif proto == "dmx":
            res = decode_dmx(sig, p, prep=prep, source=source, differential=diff)
        else:
            res = decode_ws2812(sig, p, prep=prep, order=ctx.order, source=source)
        return res, {"prep": prep}
    except Exception as exc:                                  # a decoder must never kill the series
        return None, {"prep": None, "error": f"{type(exc).__name__}: {exc}"}


def _usable(res, ctx):
    return res is not None and res.confidence >= ctx.min_conf


def _rate_of(proto, res):
    return res.params.get("baud") if proto == "uart" else res.params.get("bitrate") if proto == "can" else None


# protocol and source detection
def _probe_set(recs, k):
    if len(recs) <= k:
        return list(recs)
    idx = sorted({int(round(i * (len(recs) - 1) / (k - 1))) for i in range(k)})
    return [recs[i] for i in idx]


def _pick(recs, proto, source, ctx):
    """Choose protocol and source from a sample of the records.  -> (proto, source) or (None, None)."""
    probe = _probe_set(recs, ctx.probe_records)
    score = Counter()
    if proto is None:
        for r in probe:
            det = detect_buses(r.x1, r.x2, r.period_ns)
            for res in flat(det):
                key = _LABEL.get(res.protocol)
                if key and res.confidence >= ctx.min_conf and (source is None or res.source == source
                                                              or key in ("i2c", "spi")):
                    score[(key, res.source)] += res.confidence
        if not score:
            return None, None
        (p, s), _ = score.most_common(1)[0]
        return p, s
    cands = ["pair"] if proto in ("i2c", "spi") else ([source] if source else ["ch1", "ch2", "pair"])
    for s in cands:
        for r in probe:
            res, _a = _decode_rec(proto, r, s, ctx, None)
            if _usable(res, ctx):
                score[(proto, s)] += res.confidence
    if not score:
        return proto, cands[0]
    (p, s), _ = score.most_common(1)[0]
    return p, s


def _decode_all(proto, recs, source, ctx):
    """Decode all records; a second pass with the consensus rate for UART baud / CAN bit rate."""
    outs = []
    for r in recs:
        res, aux = _decode_rec(proto, r, source, ctx, None)
        outs.append({"res": res if _usable(res, ctx) else None, "raw_res": res, "aux": aux})
    hint = None
    if proto in ("uart", "can"):
        rates = Counter()
        for o in outs:
            res = o["res"]
            if res is not None and _rate_of(proto, res):
                rates[round(_rate_of(proto, res))] += max(1, len(res.frames))
        if rates:
            hint = rates.most_common(1)[0][0]
            for r, o in zip(recs, outs):
                res = o["res"]
                if res is None or abs(_rate_of(proto, res) / hint - 1) > 0.05:
                    res2, aux2 = _decode_rec(proto, r, source, ctx, hint)
                    if _usable(res2, ctx) and (res is None or res2.confidence > res.confidence):
                        o.update({"res": res2, "raw_res": res2, "aux": aux2})
    return outs, hint


# UART
@dataclass
class _Ch:
    t0: float
    t1: float
    byte: int
    ok: bool
    rec: int


def _extract_uart(rec, o, ctx):
    res, prep = o["res"], o["aux"].get("prep")
    out = {"chars": [], "head": _idle_state(prep), "tail": _idle_state(prep), "bit_ms": None, "nfr": None,
           "notes": [], "params": None, "unsynced": None}
    if res is None or not res.frames:
        return out
    p = res.params
    T = p["bit_ns"] / rec.period_ns
    nfr = int(round(p["frame_ns"] / p["bit_ns"]))
    n = rec.n
    ms = rec.period_ns * 1e-6
    cw = prep.cleaned(0.35 * T).wave                    # the edges the decoder worked on
    edges = cw.t
    active0 = cw.init == p["idle_low"]                  # the record starts in a character (line at the space level)
    first_edge = float(edges[0]) if len(edges) else float(n)
    lead_bits = 0.0 if active0 else first_edge / T

    def proven(f):
        """The start edge follows an idle line of >= 11 bit times: no character can be cut here, the grid is known."""
        k = int(np.searchsorted(edges, f.t - 1e-3))
        if k >= len(edges):
            return False
        return (not active0 and f.t >= PAUSE_BITS * T) if k == 0 else (f.t - edges[k - 1] >= PAUSE_BITS * T)
    frames = list(res.frames)
    j = next((i for i, f in enumerate(frames) if proven(f)), len(frames))
    if j:                                              # a record that starts inside a message: the grid is unknown until an idle line
        bad = frames[:j]
        out["unsynced"] = {"t0": rec.t0_ms + bad[0].t * ms, "t1": rec.t0_ms + (bad[-1].t + nfr * T) * ms,
                           "bytes": bytes(int(f.byte) for f in bad if f.ok)}
        out["notes"].append(f"{j} character(s) before the first idle line are not synchronised and not used")
    keep = frames[j:]
    msg_bits = ctx.idle_chars * nfr
    if j < len(frames):                                 # idle line in front of the first usable character
        kf = int(np.searchsorted(edges, frames[j].t - 1e-3))
        pre_bits = lead_bits if kf == 0 else (frames[j].t - edges[kf - 1]) / T
    else:
        pre_bits = 0.0
    out["head"] = ("idle" if pre_bits >= msg_bits else ("pause" if pre_bits >= PAUSE_BITS and not j else "cut"))
    if keep:
        last_end = keep[-1].t + nfr * T
        after = edges[edges > last_end + 0.3 * T] if len(edges) else edges
        tail_bits = (n - last_end) / T
        out["tail"] = "cut" if len(after) else ("idle" if tail_bits >= msg_bits else ("pause" if tail_bits >= PAUSE_BITS else "cut"))
    else:
        out["head"] = out["tail"] = "cut" if len(edges) else "idle"
    out["chars"] = [_Ch(rec.t0_ms + f.t * ms, rec.t0_ms + (f.t + nfr * T) * ms, int(f.byte), bool(f.ok), rec.index)
                    for f in keep]
    out["bit_ms"] = p["bit_ns"] * 1e-6
    out["nfr"] = nfr
    out["params"] = p
    return out


def _resolve_uart_mode(extracts, mode):
    if mode != "auto":
        return mode
    data = [c.byte for e in extracts for c in e["chars"] if c.ok]
    if not data:
        return "frames"
    text = sum(1 for b in data if 32 <= b < 127 or b in (9, 10, 13)) / len(data)
    return "lines" if text >= 0.9 and (10 in data or 13 in data) else "frames"


class _Msg:
    def __init__(self):
        self.items = []                 # _Ch or ("gap", ms)
        self.start_delim = False
        self.end_delim = False
        self.head_kind = None
        self.tail_kind = None
        self.recs = []
        self.params = None
        self.gaps = []


def _split_messages(rec_idx, ex, mode, ctx):
    chars = ex["chars"]
    msgs = []
    if not chars:
        return msgs
    bit_ms, nfr = ex["bit_ms"], ex["nfr"]
    msg_ms = ctx.idle_chars * nfr * bit_ms
    cur = _Msg()
    cur.start_delim = ex["head"] == "idle"
    cur.head_kind = ex["head"]
    cur.params = ex["params"]
    for k, c in enumerate(chars):
        cur.items.append(c)
        if rec_idx not in cur.recs:
            cur.recs.append(rec_idx)
        nxt = chars[k + 1] if k + 1 < len(chars) else None
        closed = False
        if nxt is not None:
            if nxt.t0 - c.t1 >= msg_ms - 1e-9:
                closed = True
            elif mode == "lines" and c.ok and (c.byte == 10 or (c.byte == 13 and (not nxt.ok or nxt.byte != 10))):
                closed = True
        else:
            if mode == "lines" and c.ok and c.byte == 10:      # a CR at the record end may still get its LF
                closed = True
            elif ex["tail"] == "idle":
                closed = True
        if closed:
            cur.end_delim = True
            msgs.append(cur)
            cur = _Msg()
            cur.start_delim = True
            cur.params = ex["params"]
    if cur.items:
        cur.end_delim = False
        cur.tail_kind = ex["tail"]
        msgs.append(cur)
    return msgs


def _compat(pa, pb):
    return (pa is not None and pb is not None and abs(pa["baud"] / pb["baud"] - 1) < 0.05
            and pa.get("format") == pb.get("format"))


def _uart_telegram(m, ctx, recs):
    items = m.items
    chars = [i for i in items if isinstance(i, _Ch)]
    text = "".join(GAP_MARK.format(i[1]) if isinstance(i, tuple) else (bytes_to_text([i.byte]) if i.ok else "�")
                   for i in items)
    hx = " ".join("[gap]" if isinstance(i, tuple) else (f"{i.byte:02X}" if i.ok else "??") for i in items)
    bad = sum(1 for c in chars if not c.ok)
    fmt = (m.params or {}).get("format", "8N1")
    what = "parity/framing" if fmt[1] != "N" else "framing"
    check = f"{what} ok" if not bad else f"{bad} {what} error(s)"
    reasons = []
    if not m.start_delim:
        reasons.append("start not seen (" + ("pause" if m.head_kind == "pause" else "record starts inside the message") + ")")
    if not m.end_delim:
        reasons.append("end not seen (" + ("pause" if m.tail_kind == "pause" else "record ends inside the message") + ")")
    if m.gaps:
        reasons.append(f"{len(m.gaps)} unseen gap(s) inside")
    t = Telegram("UART", chars[0].t0, chars[-1].t1, m.recs[0], "complete" if not reasons else "partial", reasons, check,
                 text, hx, {"bytes": bytes(c.byte for c in chars if c.ok).hex(), "n_chars": len(chars), "errors": bad,
                            "baud": (m.params or {}).get("baud"), "format": fmt},
                 records=list(m.recs), joined=bool(m.gaps), gaps_inside=list(m.gaps))
    if ctx.stack_layers and t.status == "complete" and not bad:
        t.layers = stack.annotate_uart(bytes(c.byte for c in chars))      # only whole messages: a cut frame has no valid CRC
        mb = [ly for ly in t.layers if ly["layer"] == "modbus"]
        if mb:
            t.check += f", {mb[0]['check']}"
    return t


def _build_uart(recs, outs, ctx, res):
    ex = [_extract_uart(r, o, ctx) for r, o in zip(recs, outs)]
    mode = _resolve_uart_mode(ex, ctx.uart_mode)
    res.params["uart_mode"] = mode
    telegrams, pending, prev_idx = [], None, None
    stream = []
    for r, e, o in zip(recs, ex, outs):
        e_idx = r.index
        o["state"] = (e["head"], e["tail"])
        o["notes"] = e["notes"]
        msgs = _split_messages(e_idx, e, mode, ctx)
        if e["unsynced"]:
            u = e["unsynced"]
            telegrams.append(Telegram("UART", u["t0"], u["t1"], e_idx, "partial",
                                      ["record starts inside a message: characters before the first idle line "
                                       "(>= 11 bit times) cannot be framed reliably and are not used"], None, "", "",
                                      {"fragment": "unsynchronised head", "unverified_bytes": u["bytes"].hex(),
                                       "unverified_text": bytes_to_text(u["bytes"])}, records=[e_idx]))
        gap = (r.t0_ms - recs[e_idx - 1].t1_ms) if e_idx > 0 else 0.0
        if e["chars"] or e_idx > 0:
            stream.append(GAP_MARK.format(max(gap, 0.0)) if e_idx > 0 else "")
        stream.append("".join(bytes_to_text([c.byte]) if c.ok else "�" for c in e["chars"]))
        if not msgs:
            if pending is not None:
                telegrams.append(_uart_telegram(pending, ctx, recs))
                pending = None
            prev_idx = e_idx
            continue
        first = msgs[0]
        if (pending is not None and prev_idx == e_idx - 1 and not first.start_delim and first.head_kind == "pause"
                and pending.tail_kind == "pause" and _compat(pending.params, first.params)
                and gap <= ctx.max_join_gap_ms):
            g = {"after_record": prev_idx, "length_ms": max(gap, 0.0)}
            pending.items += [("gap", max(gap, 0.0))] + first.items
            pending.gaps.append(g)
            pending.recs += [i for i in first.recs if i not in pending.recs]
            pending.end_delim, pending.tail_kind = first.end_delim, first.tail_kind
            if len(msgs) == 1 and not first.end_delim and first.tail_kind == "pause":
                prev_idx = e_idx
                continue
            telegrams.append(_uart_telegram(pending, ctx, recs))
            pending = None
            msgs = msgs[1:]
        elif pending is not None:
            telegrams.append(_uart_telegram(pending, ctx, recs))
            pending = None
        for k, m in enumerate(msgs):
            if k == len(msgs) - 1 and not m.end_delim and m.tail_kind == "pause":
                pending = m
            else:
                telegrams.append(_uart_telegram(m, ctx, recs))
        prev_idx = e_idx
    if pending is not None:
        telegrams.append(_uart_telegram(pending, ctx, recs))
    res.streams["text"] = "".join(stream)
    return telegrams


# CAN
def _build_can(recs, outs, ctx, res):
    telegrams = []
    for r, o in zip(recs, outs):
        rs, prep = o["res"], o["aux"].get("prep")
        o["state"] = (_idle_state(prep), _idle_state(prep))
        o["notes"] = []
        if rs is None:
            continue
        T = rs.params["bit_ns"] / r.period_ns
        ms = r.period_ns * 1e-6
        edges = prep.edges.t
        active0 = prep.wave.init == rs.params["idle_low"]
        head_idle = (not active0) and (len(edges) == 0 or edges[0] / T >= 11.0)
        kept, frag = [], 0
        for f in rs.frames:
            if f.t < 11.0 * T and not head_idle and not f.ok:
                frag += 1                                    # starts inside the first 11 bits: a fragment, not a frame
                continue
            kept.append(f)
        if frag:
            o["notes"].append(f"{frag} fragment(s) at the record start (record begins inside a frame) not counted")
        tail = "cut"
        if kept and kept[-1].complete and not len(edges[edges > kept[-1].t_end + 0.3 * T]):
            tail = "idle"
        o["state"] = ("idle" if head_idle else "cut", tail)
        for f in kept:
            reasons = []
            if f.fd:
                reasons.append("CAN FD frame: only the arbitration phase is decoded")
            if not f.complete:
                reasons.append("record ends inside the frame")
            crc = None
            if f.crc_rx is not None:
                crc = "crc15 ok" if f.crc_ok else f"crc15 bad (rx {f.crc_rx:#06x}, calc {f.crc_calc:#06x})"
            ack = "" if f.ack is None else (", ack" if f.ack else ", no ack")
            txt = (f"ID {f.ident:#x}{'x' if f.extended else ''}{' RTR' if f.rtr else ''} [{f.dlc}] "
                   + f.data.hex(" ").upper()) if f.ident is not None else "frame cut inside the identifier"
            t = Telegram("CAN", r.t0_ms + f.t * ms, r.t0_ms + (f.t_end or f.t) * ms, r.index,
                         "complete" if f.complete and not f.fd else "partial", reasons,
                         (crc + ack) if crc else None, txt, f.data.hex(" ").upper(),
                         {"id": f.ident, "extended": f.extended, "rtr": f.rtr, "dlc": f.dlc, "data": f.data.hex(),
                          "ack": f.ack, "stuff_bits": f.stuff_bits, "errors": list(f.errors), "crc_ok": bool(f.crc_ok)},
                         records=[r.index])
            telegrams.append(t)
    telegrams.sort(key=lambda t: t.t_ms)
    last = {}
    db = ctx.can_db
    for t in telegrams:
        f = t.fields
        if f["id"] is None:
            continue
        if db is not None and t.status == "complete":
            dec = db.decode(f["id"], bytes.fromhex(f["data"]), f["extended"])
            if dec is not None:
                t.layers.append({"layer": "can-db", "summary": stack.can_text(dec), "check": None, "detail": dec})
        if t.status != "complete" or not f["crc_ok"]:
            continue
        key = (f["id"], f["extended"])
        prev = last.get(key)
        if prev is None:
            t.diff = {"first": True}
        else:
            a, b = bytes.fromhex(prev.fields["data"]), bytes.fromhex(f["data"])
            t.diff = {"first": False, "prev_t_ms": prev.t_ms, "dt_ms": t.t_ms - prev.t_ms,
                      "prev_record": prev.record, "unseen_gap_between": prev.record != t.record,
                      "prev_data": prev.fields["data"], "dlc_changed": len(a) != len(b),
                      "changed_bytes": [i for i in range(min(len(a), len(b))) if a[i] != b[i]]}
        last[key] = t
    return telegrams


# DMX512
def _dmx_chain(w, fall, s, T):
    """Characters backwards from a start edge ``s``: [(value, start)], each verified (start bit low, both stop bits high)."""
    out = []
    while s >= 0.0:
        if w.level(s + 0.5 * T) or not w.level(s + 9.5 * T) or not w.level(s + 10.5 * T):
            break
        v = sum((1 << i) for i in range(8) if w.level(s + (1 + i + 0.5) * T))
        out.append((v, s))
        exp = s - 11.0 * T
        near = [t for t in fall if abs(t - exp) <= 1.5 * T]
        if not near:
            break
        s = min(near, key=lambda t: abs(t - exp))
    return out


def _dmx_tail(prep, brk_start, T, rec_n, max_idle_bits=100.0):
    """Slots in front of the first break of a record (the end of the previous frame).  The line must be high from the end of the
    last character to the break (an idle of up to ``max_idle_bits`` bit times is allowed); characters are walked backwards from
    the last start edge, every one verified.  Candidate start edges inside the last character are rejected by their chain: the
    right one has a chain of back-to-back characters.  -> list of (back_index, value, t_start_samples), 0 = last slot."""
    w = prep.wave
    if brk_start < 12 * T:
        return []
    tm = w.t
    fall = [float(tm[k]) for k in range(len(tm)) if not w.edge_rising(k)]
    cands = [t for t in fall if brk_start - (11.0 + max_idle_bits) * T <= t <= brk_start - 10.9 * T]
    best = []
    for e in sorted(cands, reverse=True)[:16]:
        if np.any((tm > e + 10.6 * T) & (tm < brk_start - 1e-6)):
            continue                                       # the line is not idle between the character and the break
        ch = _dmx_chain(w, fall, e, T)
        if len(ch) > len(best) or (len(ch) == len(best) and ch and e < best[0][1]):
            best = ch
    return [(j, v, s) for j, (v, s) in enumerate(best)]


def _build_dmx(recs, outs, ctx, res):
    telegrams, events, tails, slot_only, lens = [], [], [], [], []
    for r, o in zip(recs, outs):
        rs, prep = o["res"], o["aux"].get("prep")
        o["state"] = (_idle_state(prep), _idle_state(prep))
        o["notes"] = []
        if rs is None:
            if r.period_ns > 1300:
                o["notes"].append("sample period above 1.3 us: DMX not decodable")
            continue
        ms = r.period_ns * 1e-6
        T = 4000.0 / r.period_ns
        if not rs.frames:
            sl = rs.params.get("slots") or []
            t = Telegram("DMX512", r.t0_ms, r.t1_ms, r.index, "partial",
                         ["no break in the record: slot numbers unknown"], None,
                         f"{len(sl)} slot(s) without break: " + " ".join(str(v) for v in sl[:24]),
                         " ".join(f"{v:02X}" for v in sl), {"slots": list(sl), "start_code": None}, records=[r.index])
            telegrams.append(t)
            slot_only.append({"record": r.index, "t_ms": r.t0_ms, "values": list(sl)})
            o["state"] = ("cut", "cut")
            continue
        f0 = rs.frames[0]
        head = "idle"
        if f0.t_break is not None and f0.t_break > 12 * T:
            tail = _dmx_tail(prep, f0.t_break, T, r.n)
            if tail:
                head = "cut"
                frag = {"record": r.index, "t_ms": r.t0_ms + tail[-1][2] * ms, "values": [v for _, v, _ in reversed(tail)],
                        "times": [r.t0_ms + s * ms for _, _, s in reversed(tail)]}
                tails.append(frag)
                t = Telegram("DMX512", frag["t_ms"], r.t0_ms + f0.t_break * ms, r.index, "partial",
                             ["end of a frame: starts inside the frame (slot numbers from the next break)"], None,
                             f"tail {len(tail)} slot(s): " + " ".join(str(v) for v in frag["values"][:24]),
                             " ".join(f"{v:02X}" for v in frag["values"]),
                             {"slots": frag["values"], "start_code": None, "tail": True}, records=[r.index])
                telegrams.append(t)
                frag["tele"] = t
        elif f0.break_cut or f0.t_break is None:
            head = "cut"
        last = rs.frames[-1]
        o["state"] = (head, "idle" if last.complete else "cut")
        for fi, df in enumerate(rs.frames):
            a = 0.0 if df.t_break is None else df.t_break
            b = a + (df.break_us or 0.0) * 1e3 / r.period_ns
            errors = df.errors
            if df.complete and df.start_code is not None and fi + 1 < len(rs.frames) and rs.frames[fi + 1].t_break is not None:
                # decode_dmx also reads the next break as a (bad) character: count the framing errors without it
                fr, _t, _l = _uart_stream(prep.wave, T, r.n, 8, "N", 2, t_from=b, t_to=rs.frames[fi + 1].t_break - 0.5 * T)
                errors = sum(1 for f in fr if not f.ok)
            if df.start_code is None:
                t = Telegram("DMX512", r.t0_ms + a * ms, r.t1_ms, r.index, "partial",
                             ["record ends after the break: no start code"], None, f"break {df.break_us:.0f} us",
                             "", {"break_us": df.break_us, "start_code": None, "slots": []}, records=[r.index])
                telegrams.append(t)
                continue
            sc_t = b + (df.mab_us or 0.0) * 1e3 / r.period_ns
            reasons = []
            if df.break_cut:
                reasons.append("record starts inside the break")
            if not df.complete:
                reasons.append("record ends inside the frame")
            if errors:
                reasons.append(f"{errors} framing error(s)")
            times = [r.t0_ms + (sc_t + (k + 1) * 11 * T) * ms for k in range(len(df.slots))]
            t = Telegram("DMX512", r.t0_ms + a * ms, (times[-1] if times else r.t0_ms + sc_t * ms), r.index,
                         "complete" if not reasons else "partial", reasons,
                         "slots ok" if not errors else f"{errors} framing error(s)",
                         f"SC {df.start_code:02X}, {len(df.slots)} slot(s): " + " ".join(str(v) for v in df.slots[:24])
                         + (" ..." if len(df.slots) > 24 else ""),
                         " ".join(f"{v:02X}" for v in df.slots[:512]),
                         {"start_code": df.start_code, "n_slots": len(df.slots), "break_us": df.break_us,
                          "mab_us": df.mab_us, "slots": list(df.slots)}, records=[r.index])
            telegrams.append(t)
            if df.complete and not errors and not df.break_cut and df.start_code == 0:
                lens.append(len(df.slots))
            if df.start_code == 0:
                for k, v in enumerate(df.slots):
                    events.append((times[k], k + 1, int(v), r.index))
    N = ctx.dmx_slots or (Counter(lens).most_common(1)[0][0] if lens else None)
    unanchored = list(slot_only)
    for fr in tails:
        if N is None or len(fr["values"]) > N:
            if N is not None:
                res.notes.append(f"record {fr['record']}: tail of {len(fr['values'])} slots is longer than the frame ({N})")
            unanchored.append({"record": fr["record"], "t_ms": fr["t_ms"], "values": fr["values"]})
            continue
        L = len(fr["values"])
        for k, (v, tt) in enumerate(zip(fr["values"], fr["times"])):
            events.append((tt, N - L + 1 + k, v, fr["record"]))
        fr["tele"].fields["first_slot"] = N - L + 1
        fr["tele"].text = f"tail slots {N - L + 1}..{N}: " + " ".join(str(v) for v in fr["values"][:24])
    events.sort(key=lambda e: e[0])
    size = max(512, N or 0)
    val, tms, rec_of = [None] * size, [None] * size, [None] * size
    for tt, slot, v, ri in events:
        if 1 <= slot <= size:
            val[slot - 1], tms[slot - 1], rec_of[slot - 1] = v, tt, ri
    ref = recs[-1].t1_ms if recs else 0.0
    res.universe = {"n_slots": size, "frame_slots": N, "value": val, "t_ms": tms, "record": rec_of,
                    "age_ms": [None if t is None else ref - t for t in tms], "age_ref_ms": ref,
                    "n_seen": sum(1 for v in val if v is not None), "unanchored": unanchored,
                    "note": "slot k is index k-1; age = time between the slot and the end of the last record"}
    if N is None and tails:
        res.notes.append("frame length unknown (no frame seen from break to break): tail fragments are not placed; "
                         "pass dmx_slots=512 for a full universe")
    telegrams.sort(key=lambda t: t.t_ms)
    return telegrams


# WS2812
def _bits_to_px(bits, order):
    comp = {c: i for i, c in enumerate(order)}
    vals = [int("".join(map(str, bits[8 * k:8 * k + 8])), 2) for k in range(3)]
    return (vals[comp["R"]], vals[comp["G"]], vals[comp["B"]])


def _build_ws2812(recs, outs, ctx, res):
    telegrams, items, lens = [], [], []
    for r, o in zip(recs, outs):
        rs, prep = o["res"], o["aux"].get("prep")
        o["state"] = (_idle_state(prep), _idle_state(prep))
        o["notes"] = []
        if rs is None:
            if r.period_ns > 150:
                o["notes"].append("sample period above 150 ns: WS2812 not decodable")
            continue
        ms = r.period_ns * 1e-6
        P = rs.params["bit_period_ns"] / r.period_ns
        o["state"] = ("idle" if rs.frames[0].aligned else "cut", "idle" if rs.frames[-1].complete else "cut")
        for f in rs.frames:
            reasons = []
            if not f.aligned:
                reasons.append("start (reset pause) not seen: LED index known only from the end of the frame")
            if not f.complete:
                reasons.append("record ends inside the frame")
            if f.leftover_bits:
                reasons.append(f"{f.leftover_bits} bit(s) of a cut pixel ignored")
            n_px = len(f.pixels)
            if f.aligned:
                txt = f"{n_px} LED(s): " + " ".join("#%02X%02X%02X" % p for p in f.pixels[:16])
            else:
                txt = f"{n_px} pixel(s) of a frame without start: colours unverified"
            t = Telegram("WS2812", r.t0_ms + f.t * ms, r.t0_ms + (f.t + f.bits * P) * ms, r.index,
                         "complete" if f.aligned and f.complete else "partial", reasons, None, txt,
                         " ".join("%02X%02X%02X" % p for p in f.pixels),
                         {"n_leds": n_px, "aligned": f.aligned, "complete": f.complete, "pixels": [list(p) for p in f.pixels]},
                         records=[r.index])
            telegrams.append(t)
            if f.aligned and f.complete and not f.leftover_bits:
                lens.append(n_px)
            items.append((r, f, P, ms, t))
    N = ctx.leds or (Counter(lens).most_common(1)[0][0] if lens else None)
    leds, unanch = {}, []
    placed = []
    for r, f, P, ms, t in items:
        bits = list(getattr(f, "bits_raw", []))
        if f.aligned:
            for j, px in enumerate(f.pixels):
                placed.append((r.t0_ms + (f.t + j * 24 * P) * ms, j, px, r.index))
            t.fields["first_led"] = 0
        elif f.complete and N is not None and bits and 0 < len(bits) // 24 <= N:
            k = len(bits) // 24
            px_list = []
            for m in range(k):                                    # group from the end: the reset pause anchors the frame
                b0 = len(bits) - 24 * (k - m)
                px_list.append(_bits_to_px(bits[b0:b0 + 24], ctx.order))
                placed.append((r.t0_ms + (f.t + b0 * P) * ms, N - k + m, px_list[-1], r.index))
            t.fields["first_led"] = N - k
            t.fields["pixels"] = [list(p) for p in px_list]
            t.text = f"LED {N - k}..{N - 1}: " + " ".join("#%02X%02X%02X" % p for p in px_list[:16])
            t.hex = " ".join("%02X%02X%02X" % p for p in px_list)
        else:
            unanch.append({"record": r.index, "t_ms": t.t_ms, "n_leds": len(f.pixels), "pixels": [list(p) for p in f.pixels]})
    placed.sort(key=lambda e: e[0])
    for tt, idx, px, ri in placed:
        leds[idx] = (px, tt, ri)
    ref = recs[-1].t1_ms if recs else 0.0
    res.pixels = {"n_leds": N, "n_seen": len(leds), "order": ctx.order, "age_ref_ms": ref, "unanchored": unanch,
                  "leds": [{"led": i, "r": leds[i][0][0], "g": leds[i][0][1], "b": leds[i][0][2],
                            "t_ms": leds[i][1], "age_ms": ref - leds[i][1], "record": leds[i][2]} for i in sorted(leds)]}
    if N is None and any(not it[1].aligned for it in items):
        res.notes.append("strip length unknown (no complete frame in one record): frames that start without a reset "
                         "are not placed; pass leds=N")
    telegrams.sort(key=lambda t: t.t_ms)
    return telegrams


# I2C / SPI
def _build_i2c(recs, outs, ctx, res):
    telegrams = []
    for r, o in zip(recs, outs):
        rs = o["res"]
        o["state"] = (_idle_state(o["aux"].get("prep")),) * 2
        o["notes"] = []
        if rs is None:
            continue
        ms = r.period_ns * 1e-6
        scl = o["aux"]["prep_b"] if rs.variant == "ch1=SDA ch2=SCL" else o["aux"]["prep"]
        txns = [t for t in rs.frames if t.addr is not None]
        rt = scl.wave.rising_times()
        n_pre = int(np.sum(rt < txns[0].t)) if txns else 0         # clock pulses before the first START: a cut transaction
        head_idle = bool(txns) and not txns[0].restart and n_pre == 0
        o["state"] = ("idle" if head_idle else "cut", "idle" if rs.frames and rs.frames[-1].stop else "cut")
        scl_t = (1e9 / rs.params["scl_hz"] / r.period_ns) if rs.params.get("scl_hz") else None
        if n_pre:
            telegrams.append(Telegram("I2C", r.t0_ms, r.t0_ms + txns[0].t * ms, r.index, "partial",
                                      ["record starts inside a transaction: no START / address seen"], None,
                                      f"{n_pre} clock pulse(s) before the first START", "", {"fragment": "head", "scl_pulses": n_pre},
                                      records=[r.index]))
        for k, t in enumerate(rs.frames):
            if t.addr is None:
                continue
            reasons = []
            if not t.stop:
                reasons.append("record ends before the STOP condition")
            if t.leftover_bits:
                reasons.append(f"{t.leftover_bits} bit(s) of a cut byte ignored")
            data = [d for d, _ in t.data]
            nak = [i for i, (_, a) in enumerate(t.data) if not a]
            if t.rw == 1:
                nak = [i for i in nak if i != len(t.data) - 1]       # the master NAKs the last byte it reads
            parts = []
            if not t.addr_ack:
                parts.append("address NAK")
            if nak and t.rw == 0:
                parts.append(f"{len(nak)} data NAK")
            check = ", ".join(parts) if parts else "ack ok"
            an = stack.i2c_annotate(t.addr, t.rw, data) if ctx.stack_layers else {"name": None, "note": None}
            txt = f"{'R' if t.rw else 'W'} {t.addr:02X}{'' if t.addr_ack else '(NAK)'}: " + " ".join(f"{d:02X}" for d in data)
            layers = []
            if an["name"] or an["note"]:
                layers.append({"layer": "i2c-device", "summary": " - ".join(x for x in (an["name"], an["note"]) if x),
                               "check": None})
            tt = r.t0_ms + t.t * ms
            telegrams.append(Telegram("I2C", tt, tt + ((len(data) + 1) * 9 * scl_t * ms if scl_t else 0.0), r.index,
                                      "complete" if not reasons else "partial", reasons, check, txt,
                                      " ".join(f"{d:02X}" for d in data),
                                      {"addr": t.addr, "rw": "R" if t.rw else "W", "data": data, "addr_ack": bool(t.addr_ack),
                                       "restart": bool(t.restart), "name": an["name"]}, layers, records=[r.index]))
    return telegrams


def _build_spi(recs, outs, ctx, res):
    telegrams = []
    for r, o in zip(recs, outs):
        rs = o["res"]
        o["state"] = (_idle_state(o["aux"].get("prep")),) * 2
        o["notes"] = []
        if rs is None:
            continue
        ms = r.period_ns * 1e-6
        P = rs.params["bit_ns"] / r.period_ns
        b = rs.frames
        o["state"] = ("idle" if b[0].t > 2 * P else "cut", "idle" if b[-1].t + len(b[-1].bits) * P < r.n - 2 * P else "cut")
        for k, bu in enumerate(b):
            reasons = []
            if not bu.complete:
                reasons.append("burst touches the record border or has a bit count that is not a multiple of 8")
            tt = r.t0_ms + bu.t * ms
            telegrams.append(Telegram("SPI", tt, tt + len(bu.bits) * P * ms, r.index, "complete" if not reasons else "partial",
                                      reasons, None, bu.data.hex(" ").upper(), bu.data.hex(" ").upper(),
                                      {"bytes": bu.data.hex(), "n_bits": len(bu.bits), "mode": rs.params["mode"]},
                                      records=[r.index]))
    return telegrams


_BUILD = {"uart": _build_uart, "can": _build_can, "dmx": _build_dmx, "ws2812": _build_ws2812, "i2c": _build_i2c,
          "spi": _build_spi}


# entry point
def stitch_records(records, protocol="auto", channel=None, *, can_db=None, uart_mode="auto", idle_chars=3.5,
                   max_join_gap_ms=1000.0, min_conf=0.3, dmx_slots=None, leds=None, order="GRB", live_ts_res_ms=15.0,
                   stack_layers=True, probe_records=12):
    """Decode a series of records and join the results at idle states (see the module doc).

    protocol: ``auto`` or one of uart, can, dmx, ws2812, i2c, spi.  channel: None (detect), 1, 2, ``"pair"`` (differential).
    can_db: ``stack.CanDb`` | path to a JSON file | dict.  uart_mode: ``auto`` | ``lines`` (split at LF / CR) | ``frames``
    (split only at idle gaps of ``idle_chars`` character times, e.g. Modbus RTU 3.5).  max_join_gap_ms: longest unseen gap
    over which two halves of a UART message are shown as one.  dmx_slots / leds: length of the DMX frame / the LED strip when it
    cannot be learned from a frame that is complete inside one record (e.g. 512 or 60).  Returns ``StitchResult``."""
    recs, dups = prepare_records(records, live_ts_res_ms)
    gaps, cov = build_timeline(recs)
    proto = None if protocol in (None, "auto") else str(protocol).lower()
    if proto is not None and proto not in PROTOCOLS:
        raise ValueError(f"unknown protocol {protocol!r}; choose auto or {', '.join(PROTOCOLS)}")
    source = None if channel is None else (f"ch{channel}" if channel in (1, 2) else str(channel))
    if source not in (None, "ch1", "ch2", "pair"):
        raise ValueError(f"channel must be 1, 2 or 'pair', got {channel!r}")
    if can_db is not None and not isinstance(can_db, stack.CanDb):
        can_db = stack.CanDb.load(can_db) if isinstance(can_db, (str, bytes)) or hasattr(can_db, "__fspath__") \
            else stack.CanDb.from_obj(can_db)
    ctx = _Ctx(min_conf=min_conf, idle_chars=idle_chars, uart_mode=uart_mode, max_join_gap_ms=max_join_gap_ms,
               dmx_slots=dmx_slots, leds=leds, order=order, can_db=can_db, stack_layers=stack_layers,
               probe_records=probe_records)
    res = StitchResult(None, None, {}, [], [], gaps, cov, duplicates_dropped=dups)
    if dups:
        res.notes.append(f"{dups} duplicate record(s) dropped")
    for g in gaps:
        if g["overlap_ms"]:
            res.notes.append(f"records {g['after']} and {g['before']} overlap by {g['overlap_ms']:.1f} ms: check the time stamps")
    if not recs:
        res.notes.append("no records")
        return res
    proto, source = _pick(recs, proto, source, ctx)
    if proto is None:
        res.notes.append("no protocol recognised in the sampled records")
        res.records = [_rec_row(r, None, None) for r in recs]
        return res
    res.protocol, res.source = proto, source
    outs, hint = _decode_all(proto, recs, source, ctx)
    if hint:
        res.params["baud" if proto == "uart" else "bitrate"] = hint
    for o in outs:
        o.setdefault("state", ("unknown", "unknown"))
        o.setdefault("notes", [])
    res.telegrams = _BUILD[proto](recs, outs, ctx, res)
    for k, t in enumerate(res.telegrams):
        t.id = k
    cnt = Counter(r for t in res.telegrams for r in (t.records or [t.record]))
    res.records = [_rec_row(r, o, cnt.get(r.index, 0)) for r, o in zip(recs, outs)]
    undec = [r.index for r, o in zip(recs, outs) if o["res"] is None]
    if undec:
        res.notes.append(f"{len(undec)} record(s) without a usable decode (idle, too slow / fast, or too little signal): "
                         + ", ".join(str(i) for i in undec[:20]))
    return res


def _rec_row(r, o, n_tele):
    res = None if o is None else o["res"]
    st = ("unknown", "unknown") if o is None else o.get("state", ("unknown", "unknown"))
    return {"index": r.index, "source_index": r.src_index, "history_pos": r.pos, "t0_ms": r.t0_ms, "t1_ms": r.t1_ms,
            "span_ms": r.span_ms, "period_ns": r.period_ns, "timebase": r.timebase, "decoded": res is not None,
            "confidence": None if res is None else round(float(res.confidence), 3), "head": st[0], "tail": st[1],
            "telegrams": n_tele, "notes": [] if o is None else o.get("notes", [])
            + ([o["aux"]["error"]] if o and o["aux"].get("error") else [])}
