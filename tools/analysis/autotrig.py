"""Trigger advice from one record: level, hysteresis, hold-off, block-start trigger on the idle gap.

``advise_trigger(x, period_ns)`` returns a :class:`TriggerAdvice`; ``advice.to_action()`` gives the dictionary
that ``assist.build_insights`` uses for its cards (keys ``source``, ``mode``, ``slope``, ``level_counts``,
``auto`` plus ``hysteresis_counts``, ``holdoff_ns`` and, for pulse / overtime, ``polarity``, ``cond``,
``width_ns``).  The existing recognisers are reused: ``classify.analyze`` (class, levels, burst, pattern,
edge times) and ``buses.detect_buses`` (UART, CAN, ... for the start-of-frame slope).

Device limits used (docs/trigger_types.md): hold-off 100 ns .. 10 s in 10 ns ticks; pulse and overtime times in
10 ns ticks; pulse / overtime verified on the scope, slope trigger is not.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import classify
from .buses import detect_buses, flat

HOLDOFF_MIN_NS = 100
HOLDOFF_MAX_NS = 10_000_000_000
TICK_NS = 10


def _tick(ns):
    return int(round(ns / TICK_NS)) * TICK_NS


def _clamp_holdoff(ns):
    return int(min(HOLDOFF_MAX_NS, max(HOLDOFF_MIN_NS, _tick(ns))))


@dataclass
class TriggerAdvice:
    source: str = "CH1"
    mode: str = "edge"                     # 'edge', 'pulse', 'overtime'
    slope: str | None = "rise"             # edge only
    level_counts: int = 0
    hysteresis_counts: int = 2
    holdoff_ns: int = HOLDOFF_MIN_NS
    auto: bool = False                     # no usable signal: keep the automatic trigger
    polarity: str | None = None            # pulse / overtime: level that is judged ('high' / 'low')
    cond: str | None = None                # pulse: '>' '<' '='
    width_ns: int | None = None            # pulse / overtime time
    block_start_after_ns: int | None = None    # overtime: the next block starts about this long after the trigger
    confidence: float = 0.0
    reasons: list = field(default_factory=list)
    alternatives: list = field(default_factory=list)       # list of TriggerAdvice

    def to_action(self):
        d = {"source": self.source, "mode": self.mode, "level_counts": self.level_counts, "auto": self.auto,
             "hysteresis_counts": self.hysteresis_counts, "holdoff_ns": self.holdoff_ns}
        if self.mode == "edge":
            d["slope"] = self.slope
        else:
            d["polarity"] = self.polarity
            d["width_ns"] = self.width_ns
            if self.cond:
                d["cond"] = self.cond
        return d


def hysteresis_for(swing, noise_rms):
    """Hysteresis in counts from the signal size and the noise: 10 % of the swing, at least 4 sigma of the noise
    and 2 counts, at most a third of the swing."""
    h = max(2, int(np.ceil(4.0 * noise_rms)), int(swing) // 10)
    return int(min(h, max(2, int(swing) // 3)))


def _slope_choice(info, burst_idle_high):
    m = info.meas
    why = []
    if burst_idle_high is not None:
        s = "fall" if burst_idle_high else "rise"
        why.append("block starts by leaving the idle level")
        return s, why
    if m.duty is not None and abs(m.duty - 0.5) > 0.1:
        s = "rise" if m.duty < 0.5 else "fall"
        why.append(f"duty {m.duty * 100:.0f} %: trigger on the edge that starts the shorter phase")
        return s, why
    if m.rise_ns and m.fall_ns and abs(m.rise_ns - m.fall_ns) > 0.2 * max(m.rise_ns, m.fall_ns):
        s = "rise" if m.rise_ns < m.fall_ns else "fall"
        why.append("steeper edge chosen (less trigger jitter)")
        return s, why
    return "rise", why


def _block_periods(info):
    """(block period in ns or None, edges per block or None, regular) from pattern / burst / periodic analysis."""
    if info.burst is not None and info.get("burst") is not None and info.get("burst").confidence >= 0.6:
        b = info.burst
        return b.repeat_ns, None, b.repeat_ns is not None
    if info.pattern is not None:
        return info.pattern.period_ns, info.pattern.edges_per_period, True
    if info.meas.period_ns and info.meas.periodic:
        return info.meas.period_ns, 2, True
    return None, None, False


def advise_trigger(x, period_ns, ch=1, info=None, other=None):
    """Trigger recommendation for channel ``ch`` (1 or 2) from record ``x`` (int8 counts).

    ``other`` = the other channel's record (only needed to find the right line of an I2C / SPI bus)."""
    x = np.asarray(x)
    info = info or classify.analyze(x, period_ns)
    src = f"CH{ch}"
    lv = info.prep.levels
    adv = TriggerAdvice(source=src)
    if info.kind == "dc" or not lv.usable:
        adv.auto = True
        adv.level_counts = int(round(float(np.median(info.prep.x))))
        adv.hysteresis_counts = 2
        adv.confidence = 0.2
        adv.reasons.append("no signal swing: keep the automatic trigger (a level cannot be placed)")
        return adv
    swing = lv.swing
    adv.level_counts = int(round(lv.mid))
    adv.hysteresis_counts = hysteresis_for(swing, lv.noise)
    adv.reasons.append(f"level {adv.level_counts:+d} counts in the middle of {lv.low:.0f}..{lv.high:.0f}")
    adv.reasons.append(f"hysteresis {adv.hysteresis_counts} counts (10 % of the swing, >= 4 sigma of noise {lv.noise:.1f})")
    if lv.noise * 6 > swing:
        adv.confidence -= 0.2
        adv.reasons.append("signal barely above the noise: trigger will be unsteady")

    # bus: slope of the start of frame
    other_arr = np.asarray(other) if other is not None else x * 0
    det = detect_buses(x, other_arr, period_ns) if info.kind != "dc" else {}
    bus = None
    for r in sorted(flat(det), key=lambda r: -r.confidence):
        if r.confidence >= 0.8 and r.protocol in ("UART", "CAN", "WS2812", "DMX512", "1-Wire"):
            bus = r
            break
    block, edges_per_block, regular = _block_periods(info)
    idle_high = None
    if info.burst is not None and info.burst.idle_level is not None and has_burst(info):
        idle_high = info.burst.idle_level > lv.mid
    if bus is not None:
        idle_low = bool(bus.params.get("idle_low"))
        if bus.protocol == "WS2812":
            adv.slope = "rise"
        elif bus.protocol == "DMX512":
            adv.mode, adv.polarity, adv.cond = "pulse", "low", ">"
            adv.width_ns = _tick(60_000)
            adv.slope = None
            adv.reasons.append("DMX: break (low >= 88 us) found with a pulse trigger '> 60 us' on the low level")
        else:
            adv.slope = "rise" if idle_low else "fall"
        adv.reasons.append(f"{bus.protocol} detected ({bus.confidence:.2f}): start of frame = "
                           f"{'rising' if adv.slope == 'rise' else 'falling' if adv.slope else 'long low pulse'} edge")
        adv.confidence += 0.5 + 0.3 * bus.confidence
        fn = bus.params.get("frame_ns")
        if fn and bus.protocol not in ("DMX512",):
            adv.holdoff_ns = _clamp_holdoff(0.9 * fn if block is None else 0.9 * block)
        if info.burst is not None and has_burst(info):
            _burst_advice(adv, info, lv)
        return adv

    # bursts / packets: start of a block from the gap
    if has_burst(info):
        adv.slope, why = _slope_choice(info, idle_high)
        adv.reasons += why
        adv.confidence += 0.6 * info.get("burst").confidence
        _burst_advice(adv, info, lv)
        return adv

    # repeating pattern with many edges per period
    adv.slope, why = _slope_choice(info, None)
    adv.reasons += why
    if block is not None and edges_per_block and edges_per_block > 2 and info.kind == "repeating_pattern":
        adv.holdoff_ns = _clamp_holdoff(0.9 * block)
        adv.reasons.append(f"block of {edges_per_block} edges every {block / 1e3:.3g} us: hold-off 90 % of the block "
                           f"period so the trigger always falls on the same edge")
        adv.confidence += 0.6
    elif block is not None and regular:
        ring = info.ring is not None
        hold = 0.5 * block if (ring or lv.noise * 8 > swing) else HOLDOFF_MIN_NS
        adv.holdoff_ns = _clamp_holdoff(hold)
        adv.reasons.append("periodic: " + ("hold-off 50 % of the period (ringing / noise)" if hold > HOLDOFF_MIN_NS
                                           else "no hold-off needed"))
        adv.confidence += 0.6
    else:
        adv.holdoff_ns = HOLDOFF_MIN_NS
        adv.confidence += 0.2
        adv.reasons.append("not periodic: plain edge trigger, no hold-off")
    adv.confidence = float(np.clip(adv.confidence + 0.2, 0.0, 1.0))
    return adv


def has_burst(info):
    c = info.get("burst")
    return info.burst is not None and c is not None and c.confidence >= 0.6


def _burst_advice(adv, info, lv):
    """Start of a block: overtime (or pulse) trigger on the idle gap, edge + hold-off as the alternative."""
    b = info.burst
    per = info.prep.period_ns
    t = info.prep.edges.t
    segs = b.segments
    gaps = [(segs[i + 1][0] - segs[i][1]) * per for i in range(len(segs) - 1)]
    if not gaps and b.repeat_ns:
        gaps = [b.repeat_ns - b.burst_ns]
    intra = 0.0
    for s, e in segs:
        sel = t[(t >= s) & (t <= e)]
        if len(sel) >= 2:
            intra = max(intra, float(np.max(np.diff(sel))) * per)
    idle_high = b.idle_level is not None and b.idle_level > lv.mid
    pol = "high" if idle_high else "low"
    start_slope = "fall" if idle_high else "rise"
    alt = TriggerAdvice(source=adv.source, mode="edge", slope=start_slope, level_counts=adv.level_counts,
                        hysteresis_counts=adv.hysteresis_counts, confidence=0.7)
    if b.repeat_ns:
        alt.holdoff_ns = _clamp_holdoff(min(0.95 * b.repeat_ns, b.burst_ns + 0.5 * (b.repeat_ns - b.burst_ns)))
        alt.reasons.append("edge on the first edge of the block with hold-off past the block end: the block start "
                           "sits exactly on the trigger point")
    else:
        alt.holdoff_ns = _clamp_holdoff(1.1 * b.burst_ns)
        alt.reasons.append("edge with hold-off 110 % of the block length (repeat time unknown)")
    adv.holdoff_ns = alt.holdoff_ns
    adv.slope = start_slope
    if gaps:
        gmin = min(gaps)
        lo_t, hi_t = 1.5 * max(intra, per), 0.8 * gmin
        if lo_t < hi_t:
            T = _tick(min(hi_t, max(lo_t, 0.4 * gmin)))
            main = TriggerAdvice(source=adv.source, mode="overtime", slope=None, level_counts=adv.level_counts,
                                 hysteresis_counts=adv.hysteresis_counts, holdoff_ns=HOLDOFF_MIN_NS,
                                 polarity=pol, cond=None, width_ns=T,
                                 block_start_after_ns=_tick(gmin - T), confidence=0.8)
            main.reasons.append(f"overtime {T / 1e3:.3g} us on the {pol} idle level (longest gap inside a block "
                                f"{intra / 1e3:.3g} us, shortest pause {gmin / 1e3:.3g} us): fires in the pause")
            main.reasons.append(f"the next block starts about {main.block_start_after_ns / 1e3:.3g} us after the trigger "
                                f"(varies with the pause)")
            main.alternatives = [alt, TriggerAdvice(source=adv.source, mode="pulse", slope=None,
                                                    level_counts=adv.level_counts, polarity=pol, cond=">",
                                                    width_ns=T, hysteresis_counts=adv.hysteresis_counts,
                                                    confidence=0.75, reasons=[f"pulse '>' {T / 1e3:.3g} us on the {pol} level"])]
            main.confidence = float(np.clip(0.4 + 0.5 * info.get("burst").confidence, 0, 1))
            main.reasons = adv.reasons + main.reasons
            for k in ("source", "mode", "slope", "level_counts", "hysteresis_counts", "holdoff_ns", "polarity", "cond",
                      "width_ns", "block_start_after_ns", "confidence", "reasons", "alternatives"):
                setattr(adv, k, getattr(main, k))
            return
        adv.reasons.append("no safe overtime time (gaps inside the block are too close to the pause): edge + hold-off")
    adv.alternatives = []
    adv.reasons += alt.reasons
    adv.confidence = max(adv.confidence, alt.confidence)
