"""Event conditions of the software trigger ("find the rare glitch"), on the host.

The conditions and their thresholds are those of the device's software trigger and history search (target/otd/history.c, docs/trigger_types.md):

    wider      a complete high pulse is wider than ``width_ns``
    narrower   a complete high pulse is narrower than ``width_ns``
    glitch     a complete pulse of either polarity of at most ``width_ns`` that is at most a quarter as wide as both neighbours, or a single
               sample sticking out of both neighbours by at least half the swing
    runt       an excursion above 25 % of the swing (at least 2 samples) whose peak stays below ``runt_pct`` percent of the swing
    edges      more than ``edge_count`` edges in the record
    level      the maximum reaches ``level_counts`` (>= 0) or the minimum reaches it (< 0)
    differs    the largest deviation from the previous record of the same time base is at least ``delta_counts``

``analyze`` is a port of ``analyze()`` of history.c, so the host loop and the device give the same answer for the same record.  Unlike the
device (which keeps only the narrowest / widest one) ``find_events`` lists every event of a record with its position, so events can be counted.
"""
from __future__ import annotations

import numpy as np

NSAMP = 4064
MAXPH = 512
PULSE_MIN_NS, PULSE_MAX_NS = 20, 4_000_000_000

CONDITIONS = ("wider", "narrower", "glitch", "runt", "edges", "level", "differs")

# parameter of every condition: (name with unit, minimum, maximum, meaning)
PARAMS = {
    "wider": ("width_ns", PULSE_MIN_NS, PULSE_MAX_NS, "a complete high pulse is wider than this"),
    "narrower": ("width_ns", PULSE_MIN_NS, PULSE_MAX_NS, "a complete high pulse is narrower than this"),
    "glitch": ("width_ns", PULSE_MIN_NS, PULSE_MAX_NS, "a pulse of at most this width that is at most a quarter as wide as its neighbours"),
    "runt": ("runt_pct", 10, 99, "an excursion above 25 % of the swing whose peak stays below this percentage of the swing"),
    "edges": ("edge_count", 1, 4000, "more than this many edges in the record"),
    "level": ("level_counts", -127, 127, "the maximum reaches this value (>= 0) or the minimum reaches it (< 0); level_v works too"),
    "differs": ("delta_counts", 1, 254, "the largest deviation from the previous record is at least this"),
}
PARAM_NAMES = ("width_ns", "runt_pct", "edge_count", "level_counts", "level_v", "delta_counts")


class EventParamError(ValueError):
    """The condition or its parameters are not valid; the text says what is valid."""


def describe_conditions():
    return {c: {"parameter": n, "range": [lo, hi], "hit_if": txt} for c, (n, lo, hi, txt) in PARAMS.items()}


def check_params(condition, params, vdiv=1.0):
    """-> (condition, threshold number, canonical params dict).  ``vdiv``: volts per division of the channel (for level_v)."""
    if condition not in CONDITIONS:
        raise EventParamError(f"unknown event condition {condition!r}; use one of {list(CONDITIONS)}"
                              + (" (for 'forced', metric conditions like freq<1000 or bytes=TEXT use search())" if isinstance(condition, str) else ""))
    params = dict(params or {})
    name, lo, hi, _ = PARAMS[condition]
    unknown = set(params) - set(PARAM_NAMES)
    if unknown:
        raise EventParamError(f"unknown event parameter(s) {sorted(unknown)}; names carry their unit: {list(PARAM_NAMES)}")
    if condition == "level" and "level_v" in params:
        if "level_counts" in params:
            raise EventParamError("give either level_counts or level_v, not both")
        if vdiv is None or vdiv <= 0:
            raise EventParamError("level_v needs the volts per division of the channel (vdiv)")
        params["level_counts"] = int(round(params.pop("level_v") / vdiv * 25))
    other = [k for k in params if k != name]
    if other:
        raise EventParamError(f"condition {condition!r} takes {name} ({PARAMS[condition][3]}), not {sorted(other)}")
    if name not in params:
        raise EventParamError(f"condition {condition!r} needs {name} in the range {lo} .. {hi}: {PARAMS[condition][3]}")
    v = params[name]
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        raise EventParamError(f"{name} must be a number, got {v!r}")
    if name in ("runt_pct", "edge_count", "level_counts", "delta_counts") and float(v) != int(v):
        raise EventParamError(f"{name} must be a whole number, got {v!r}")
    if not lo <= v <= hi:
        extra = " (a level in volts: level_v)" if name == "level_counts" else ""
        raise EventParamError(f"{name} {v} is outside the range {lo} .. {hi} of the {condition!r} condition{extra}")
    v = int(round(v))
    return condition, v, {name: v}


def _ns(w, period):
    return min(int(w) * int(round(period)), 0xFFFFFFFF)


def analyze(x, runt_pct=70):
    """One channel of one record (port of analyze() in history.c).  -> dict: span, nedges, phases [(start, width, high)] of the complete
    phases, wmax / wmin (samples, complete high pulses), glitches [(index, width)], runts [(index, width, peak_counts)]"""
    s = np.asarray(x).astype(np.int64)
    n = len(s)
    vmin, vmax = int(s.min()), int(s.max())
    h = np.bincount(s + 128, minlength=256)
    lim = n // 50
    cum = np.cumsum(h)
    lo = int(np.argmax(cum > lim)) if (cum > lim).any() else 0
    cr = np.cumsum(h[::-1])
    hi = 255 - (int(np.argmax(cr > lim)) if (cr > lim).any() else 0)
    lo -= 128
    hi -= 128
    span = hi - lo
    flat = span < 12
    T = max(span // 2, 20)
    mid = int((lo + hi) / 2)                                          # C division truncates towards zero
    hyst = span // 8 + 1
    lowthr = lo + span * 25 // 100
    peakthr = lo + span * runt_pct // 100
    out = {"span": span, "low_counts": lo, "vmin": vmin, "vmax": vmax, "glitches": [], "runts": [], "phases": [], "wmax": 0, "wmin": 0, "nedges": 0,
           "wmax_at": None, "wmin_at": None}
    # single samples that stick out of both neighbours
    singles = []
    if n > 2:
        d1 = s[1:-1] - s[:-2]
        d2 = s[1:-1] - s[2:]
        m = ((d1 >= T) & (d2 >= T)) | ((d1 <= -T) & (d2 <= -T))
        singles = [int(i) + 1 for i in np.nonzero(m)[0]]
    out["singles"] = singles
    if flat:
        out["glitches"] = [(i, 1) for i in singles]
        return out
    # Schmitt trigger phases
    code = np.where(s >= mid + hyst, 1, np.where(s <= mid - hyst, 0, -1))
    defined = np.nonzero(code >= 0)[0]
    if len(defined) == 0:
        out["glitches"] = [(i, 1) for i in singles]
        return out
    i0 = int(defined[0])
    cd = code[defined]
    ch = np.nonzero(cd[1:] != cd[:-1])[0] + 1                       # first defined sample of every new phase
    starts = [i0] + [int(defined[k]) for k in ch]
    pol0 = int(cd[0])
    nph = len(starts) - 1                                           # completed phases
    widths = [starts[k + 1] - starts[k] for k in range(min(nph, MAXPH))]
    out["nedges"] = nph
    last_start = starts[-1]
    np_ = min(nph, MAXPH)
    glitches = [(i, 1) for i in singles]
    wmax = wmin = 0
    for k in range(1, np_):
        w, pol, prev = widths[k], pol0 ^ (k & 1), widths[k - 1]
        nxt = widths[k + 1] if k + 1 < np_ else (0x7FFF if k + 1 < nph else n - last_start)
        out["phases"].append((starts[k], w, pol))
        if pol:
            if not wmax or w > wmax:
                wmax, out["wmax_at"] = w, starts[k]
            if not wmin or w < wmin:
                wmin, out["wmin_at"] = w, starts[k]
        if w * 4 <= prev and w * 4 <= nxt:
            glitches.append((starts[k], w))
    out["wmax"], out["wmin"] = wmax, wmin
    out["glitches"] = sorted(set(glitches))
    # runts: excursions above 25 % of the swing that end below it again
    above = s > lowthr
    idx = np.nonzero(~above)[0]
    if len(idx):
        first_low = int(idx[0])
        i = first_low
        while i < n:
            if above[i]:
                j = i
                while j < n and above[j]:
                    j += 1
                if j < n and j - i >= 2:                              # ended by a sample at or below 25 %: a complete excursion
                    peak = int(s[i:j].max())
                    if peak < peakthr:
                        out["runts"].append((i, j - i, peak))
                i = j
            else:
                i += 1
    return out


def diff_score(a, b):
    """Largest deviation of record a from record b (each sample against the nearest of b[i-1], b[i], b[i+1]); history.c diff_score()."""
    a = np.asarray(a).astype(np.int64)
    b = np.asarray(b).astype(np.int64)
    v = a[1:-1]
    d = np.minimum(np.minimum(np.abs(v - b[1:-1]), np.abs(v - b[:-2])), np.abs(v - b[2:]))
    return int(d.max()) if len(d) else 0


def find_events(condition, threshold, x, period_ns, prev=None, trigger_index=2022):
    """All events of one channel of one record -> list of {index, time_ns (re. the trigger point), width_ns?, score, kind}; empty = no hit.
    The record counts as a hit exactly when the device's software trigger would say so (the list may hold several events of one record)."""
    s = np.asarray(x)
    t0 = lambda i: round((int(i) - trigger_index) * period_ns, 1)         # noqa: E731
    if condition == "level":
        mx, mn = int(s.max()), int(s.min())
        score = mx if threshold >= 0 else -mn
        hit = mx >= threshold if threshold >= 0 else mn <= threshold
        if not hit:
            return []
        i = int(np.argmax(s)) if threshold >= 0 else int(np.argmin(s))
        return [{"kind": "level", "index": i, "time_ns": t0(i), "score": score, "extreme_counts": int(s[i])}]
    if condition == "differs":
        if prev is None:
            return []
        sc = diff_score(s, prev)
        if sc < threshold:
            return []
        return [{"kind": "differs", "index": None, "time_ns": None, "score": sc}]
    a = analyze(s, threshold if condition == "runt" else 70)
    ev = []
    if condition == "wider":
        for st, w, pol in a["phases"]:
            if pol and _ns(w, period_ns) > threshold:
                ev.append({"kind": "wider", "index": st, "time_ns": t0(st), "width_ns": _ns(w, period_ns), "score": _ns(w, period_ns)})
    elif condition == "narrower":
        for st, w, pol in a["phases"]:
            if pol and _ns(w, period_ns) < threshold:
                ev.append({"kind": "narrower", "index": st, "time_ns": t0(st), "width_ns": _ns(w, period_ns), "score": _ns(w, period_ns)})
    elif condition == "glitch":
        for st, w in a["glitches"]:
            if _ns(w, period_ns) <= threshold:
                ev.append({"kind": "glitch", "index": st, "time_ns": t0(st), "width_ns": _ns(w, period_ns), "score": _ns(w, period_ns)})
    elif condition == "runt":
        for st, w, peak in a["runts"]:
            ev.append({"kind": "runt", "index": st, "time_ns": t0(st), "width_ns": _ns(w, period_ns), "peak_counts": peak,
                       "peak_pct_of_swing": round(100.0 * (peak - a["low_counts"]) / max(a["span"], 1), 1), "score": len(a["runts"])})
    elif condition == "edges":
        if a["nedges"] > threshold:
            ev.append({"kind": "edges", "index": None, "time_ns": None, "edges": a["nedges"], "score": a["nedges"]})
    return ev


def record_hit(condition, threshold, x, period_ns, prev=None):
    """Same decision as the device (test_rec of history.c) -> (hit, score)."""
    ev = find_events(condition, threshold, x, period_ns, prev)
    if not ev:
        return False, 0
    if condition in ("wider", "narrower", "glitch"):
        sc = [e["score"] for e in ev]
        return True, (min(sc) if condition != "wider" else max(sc))
    return True, ev[0]["score"]
