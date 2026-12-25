"""Autodetect: try several timebases, run every decoder, pick the timebase that explains the signal best.

``autodetect({tb_index: [record, ...]})`` takes 1-2 records per timebase (a record is ``(ch1, ch2)``, a dict with
``ch1``/``ch2`` or an object with ``raw1/raw2`` or ``ch1/ch2``; ``ch2`` may be None) and returns an
:class:`AutodetectResult`:

* ``index``      timebase index that shows the signal best (None if nothing was found)
* ``insights``   the cards of the best record at that timebase, most important first
* ``setting``    ``{"timebase_index", "sample_period_ns", "slope", "level_counts", "source"}`` - what to configure
* ``per_timebase`` one row per probed timebase (score, top card) for the report

The score of a timebase is the score of its best card.  A decoded bus scores its decoder confidence, reduced when the
telegram is cut by the record (partial), when it is sampled with only a few points per bit, and raised a little for every
additional decoded message; generic signal cards ("stable frequency", "burst" ...) count half, plain DC / noise almost
nothing, so a decoded bus always wins over generic descriptions of an aliased copy of the same signal.
The module never touches hardware; ``Scope.autodetect()`` captures the records.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import assist

DEFAULT_CANDIDATES = (11, 13, 15, 17, 19, 21)


def _as_pair(rec):
    """-> (ch1, ch2 or None) as arrays."""
    if isinstance(rec, dict):
        return rec["ch1"], rec.get("ch2")
    if isinstance(rec, (tuple, list)):
        return rec[0], (rec[1] if len(rec) > 1 else None)
    c1 = getattr(rec, "raw1", None)
    c1 = c1 if c1 is not None else rec.ch1
    c2 = getattr(rec, "raw2", None)
    c2 = c2 if c2 is not None else getattr(rec, "ch2", None)
    return c1, c2


def _units(d):
    """Number of decoded messages / bytes of a bus card (evidence beyond 'the first message looks right')."""
    p = d.get("params", {})
    proto = d.get("protocol")
    if proto == "UART":
        return p.get("n_frames", 0)
    if proto == "CAN":
        return p.get("n_ok", 0) * 4 + len(p.get("ids", []))
    if proto == "I2C":
        return len(p.get("addresses", [])) * 3
    if proto == "SPI":
        return 4
    if proto == "WS2812":
        return p.get("n_pixels", 0)
    if proto == "DMX512":
        return p.get("n_slots", 0) / 4
    if proto == "1-Wire":
        return p.get("n_bytes", 0)
    return 0


def card_score(ins, period_ns):
    """Ranking score of one insight card for the timebase comparison (0..~1.1)."""
    d = ins.data or {}
    conf = float(ins.confidence)
    if d.get("kind") == "bus":
        s = conf if conf >= assist.STRONG_BUS else 0.7 * conf         # a weak decode does not beat a clear generic card
        bit = d.get("params", {}).get("bit_ns")
        if bit:
            spb = bit / period_ns
            s *= float(np.clip((spb - 2.0) / 6.0, 0.35, 1.0))        # >= 8 samples per bit is fully resolved
            if spb > 120:
                s *= 0.9
        if d.get("partial"):
            s *= 0.9
        s += 0.04 * min(np.log2(1.0 + _units(d)), 4.0)
        return float(s)
    kind = d.get("kind", "")
    if kind in ("dc", "noise", "unknown", "step"):
        return 0.05 * conf
    if kind in ("clipping",):
        return 0.0
    if kind == "ringing":
        return 0.5 * (ins.rank if ins.rank is not None else conf)       # a diagnosis, rank carries its bonus
    if kind in ("square", "pwm", "sine", "triangle", "sawtooth"):
        f = d.get("params", {}).get("freq_hz")
        s = 0.58 * conf
        if kind in ("sine", "triangle", "sawtooth") and d.get("bimodal"):
            s *= 0.8                                                 # two plateaus: a digital signal, not an analog wave
        if f and 1e9 / f / period_ns < 6.0:
            s *= 0.5                                                 # under-sampled: the frequency is an alias
        return float(s)
    if kind == "glitches":
        return 0.45 * conf
    rank = ins.rank if ins.rank is not None else conf
    return max(0.0, 0.5 * rank)


@dataclass
class AutodetectResult:
    index: int | None
    insights: list
    setting: dict
    per_timebase: list = field(default_factory=list)
    reason: str = ""
    agreement: float = 0.0           # fraction of the records at the best timebase with the same top card

    @property
    def best(self):
        return self.insights[0] if self.insights else None

    def to_dict(self):
        return {"index": self.index, "setting": self.setting, "reason": self.reason, "agreement": self.agreement,
                "insights": [i.to_dict() for i in self.insights], "per_timebase": self.per_timebase}


def _same_card(a, b):
    da, db = a.data or {}, b.data or {}
    return da.get("kind") == db.get("kind") and da.get("protocol") == db.get("protocol")


def setting_for(insight, cap, index):
    """Trigger setting for the card: edge, level (counts) and the channel it is on."""
    act = (insight.action or {}).get("trigger") if insight is not None else None
    src = "ch1"
    slope, level = "rise", None
    if act:
        if act.get("mode", "edge") == "edge":
            slope = act.get("slope", "rise")
        else:                                         # pulse-width trigger (DMX break): the hardware only has edges
            slope = "rise" if act.get("polarity") == "negative" else "fall"
        level = act.get("level_counts")
        src = str(act.get("source", "CH1")).lower()
    if level is None:
        info = cap.channels.get("ch1") if cap is not None else None
        lv = info.prep.levels if info is not None else None
        level = int(round(lv.mid)) if lv is not None and lv.usable else 0
    return {"timebase_index": index, "sample_period_ns": assist.tb_sample_period_ns(index) if index is not None else None,
            "slope": slope, "level_counts": int(level), "source": src}


def autodetect(records_by_timebase, min_conf=0.4, max_records=2):
    """Pick the best of several timebases.  ``records_by_timebase``: {index: [record, ...]}."""
    rows = []
    best = None                                   # (score, index, [(score, cap, cards)])
    for idx in sorted(records_by_timebase):
        recs = list(records_by_timebase[idx])[:max_records]
        p = assist.tb_sample_period_ns(idx)
        results = []
        for rec in recs:
            c1, c2 = _as_pair(rec)
            try:
                cap = assist.analyze_capture(c1, c2, period_ns=p, index=idx)
                cards = assist.build_insights(cap, current_index=idx, min_conf=min_conf)
            except Exception as exc:                                # noqa: BLE001 - one bad record must not stop the scan
                rows.append({"timebase": idx, "error": repr(exc)})
                continue
            sc = max((card_score(c, p) for c in cards), default=0.0)
            top = max(cards, key=lambda c: card_score(c, p), default=None)
            results.append((sc, cap, cards, top))
        if not results:
            rows.append({"timebase": idx, "sample_period_ns": p, "score": 0.0, "top": None, "confidence": 0.0})
            continue
        results.sort(key=lambda r: -r[0])
        sc, cap, cards, top = results[0]
        rows.append({"timebase": idx, "sample_period_ns": p, "score": round(float(sc), 3),
                     "top": top.title if top else None, "confidence": round(float(top.confidence), 3) if top else 0.0,
                     "kind": (top.data or {}).get("protocol") or (top.data or {}).get("kind") if top else None})
        if best is None or sc > best[0] + 1e-9:
            best = (sc, idx, results)
    if best is None or best[0] <= 0.05:
        return AutodetectResult(None, [], {}, rows, "no timebase shows a recognisable signal")
    sc, idx, results = best
    _, cap, cards, top = results[0]
    # reorder the cards so that the card that won the comparison comes first
    if top is not None and cards and cards[0] is not top:
        cards = [top] + [c for c in cards if c is not top]
    agree = float(np.mean([_same_card(r[3], top) for r in results if r[3] is not None])) if top is not None else 0.0
    setting = setting_for(top, cap, idx)
    reason = f"timebase {idx} ({assist.tb_sample_period_ns(idx)} ns/sample): {top.title if top else '?'} (score {sc:.2f})"
    return AutodetectResult(idx, cards, setting, rows, reason, agree)
