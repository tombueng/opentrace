"""Trigger control and event search for Scope (mixin): set_trigger, trigger_info, arm_event_trigger, count_events.

Two kinds of trigger, kept apart on purpose (docs/trigger_types.md):

* hardware trigger (FPGA, CH1 only): edge, pulse width (=, !=, >, <, either polarity), overtime / timeout.  It decides WHICH record is taken.
  ``set_trigger`` sets it, including the hold-off (100 ns .. 10 s, Experimental).  The firmware has no trigger coupling, no noise rejection and no other source than CH1;
  asking for them is refused with an explanation instead of being ignored.
* software trigger (events): wider, narrower, glitch, runt, edges, level, differs on CH1 or CH2.  It tests every record that was taken and
  decides which one is KEPT (stop on match) or counted.  Between two records the scope is blind (dead time); every result says how much of
  the time was not observed, so a rare event can be missed and the result tells how likely that is.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import numpy as np

from . import _tb, events as ev
from .events import EventParamError

SENSITIVITY = {"high": 0x5500, "mid": 0x4000, "low": 0x39C0}
DEVICE_DEAD_S = 0.012                  # read-out + USB turn-around + re-arm per record on the real scope (estimate; 3.2 .. 10.2 ms firmware blind time + link)
TRIG_ALIASES = {"timeout": "overtime"}
SOFTWARE_ONLY = ("glitch", "runt", "wider", "narrower", "edges", "level", "differs")
EVENT_BACKENDS = ("auto", "host", "device")


class TriggerError(ValueError):
    """A trigger setting that cannot be used; ``hint`` says what to do instead."""

    kind = "invalid_parameters"

    def __init__(self, message, hint=None):
        super().__init__(message)
        self.hint = hint


class TriggerUnsupported(TriggerError):
    """The hardware cannot do this (not a mistake in the value)."""

    kind = "not_supported_by_hardware"


def _hint_software(cond=None):
    c = cond or "glitch"
    return (f"the software trigger tests every record on CH1 or CH2 and stops on a match: arm_event_trigger(condition='{c}', ...) "
            f"(MCP: find_event, CLI: find-event); its result states the dead time between records")


@dataclass
class EventResult:
    condition: str
    params: dict
    channel: int
    matched: bool
    hits: list                              # one per record with events: {record_index, time_s, event_time_s, events, record}
    events: list                            # every event: {record_index, time_s (scope clock, at the event), ...}
    stats: dict
    note: str = ""
    extra: dict = field(default_factory=dict)

    def to_dict(self, samples="none", max_events=200):
        hits = []
        for h in self.hits:
            d = {k: v for k, v in h.items() if k != "record"}
            if h.get("record") is not None:
                d["record"] = h["record"].to_dict(samples)
            hits.append(d)
        out = {"condition": self.condition, "params": self.params, "channel": self.channel, "matched": self.matched, "hits": hits,
               "events_total": len(self.events), "events": self.events[:max_events], "events_truncated": len(self.events) > max_events,
               "stats": self.stats, "note": self.note}
        out.update(self.extra)
        return out


def _dead_note(st):
    f = st.get("observed_fraction")
    if f is None:
        return ""
    if st.get("mode") == "hardware_trigger":
        return (f"Between two records the scope is blind (read-out and re-arm, about {st['dead_time_per_record_s'] * 1e3:.1f} ms each, {st['dead_time_basis']}): "
                f"{100 * st['dead_time_fraction']:.1f} % of the {st['elapsed_s']:.2f} s were not observed. The hardware trigger watches the rest of the time at full sample rate.")
    return (f"Between two records the scope is blind: only {100 * f:.1f} % of the {st['elapsed_s']:.2f} s were looked at (records of "
            f"{st['record_ns'] * 1e-6:.3g} ms), {100 * st['dead_time_fraction']:.1f} % fell into the gaps. An event shorter than the gap is seen with a probability of "
            f"about {100 * f:.0f} % per occurrence"
            + (f"; to be 90 % sure to see a periodic event at least once it has to occur about {st['occurrences_for_90_percent']} times" if st.get("occurrences_for_90_percent") else "")
            + ". A narrow trigger (set_trigger pulse / overtime) has far less dead time.")


class TriggerMixin:
    def set_trigger(self, type=None, *, source=None, slope=None, mode=None, level=None, level_counts=None, level_v=None, sensitivity=None,
                    when=None, width_ns=None, width_us=None, width_ms=None, polarity=None, coupling=None, noise_reject=None,
                    holdoff_ns=None, holdoff_ms=None):
        """Set the hardware trigger and write it to the scope.  Only what is given changes; the result lists the whole trigger.

        type: 'edge' | 'pulse' | 'overtime' (alias 'timeout').  source: 'ch1' (the only one the hardware has).
        edge: slope 'rise' | 'fall', level_counts (-128 .. 127, 25 per division) or level_v (volts, with the volts per division of CH1) or
        level='auto', mode 'auto' | 'normal', sensitivity 'high' | 'mid' | 'low' (hysteresis) or a register value.
        pulse: when '<' | '>' | '=' | '!=' against width_ns (or width_us / width_ms; 20 ns .. 4 s in steps of 10 ns), polarity 'pos' (high pulse)
        | 'neg' (low pulse); '=' means a window of 95 .. 105 % of the width.
        overtime (timeout): the signal stays high ('pos') or low ('neg') for more than width_ns.
        holdoff_ns / holdoff_ms: the trigger hold-off, 100 ns .. 10 s in steps of 10 ns (default 500 ns; Experimental, see Scope.set_holdoff).
        Not available in the hardware (refused with an explanation): source ch2 / external, coupling, noise_reject, trigger types glitch / runt /
        slope / video / alternate (glitch and runt exist as SOFTWARE events: arm_event_trigger)."""
        if source is not None and str(source).lower() not in ("ch1", "1"):
            raise TriggerUnsupported(f"the hardware trigger source is CH1 only (asked for {source!r}): the FPGA trigger source register is not reachable",
                                     "put the signal of interest on CH1, or watch CH2 with the software trigger: arm_event_trigger(condition=..., channel=2)")
        if coupling is not None:
            raise TriggerUnsupported(f"no trigger coupling (asked for {coupling!r}): the firmware has no AC / DC / HF-reject / LF-reject setting for the trigger path",
                                     "the trigger follows the input coupling set with set_vertical(coupling=...); the edge trigger's 'sensitivity' (hysteresis) is the only noise filter")
        if noise_reject:
            raise TriggerUnsupported("no noise rejection switch in the trigger path", "use sensitivity='low' (wider hysteresis) or set a level in the middle of the swing")
        hold_ns = None
        if holdoff_ns is not None or holdoff_ms is not None:
            if holdoff_ns is not None and holdoff_ms is not None:
                raise TriggerError("give only one of holdoff_ns, holdoff_ms")
            k, v = ("holdoff_ns", holdoff_ns) if holdoff_ns is not None else ("holdoff_ms", holdoff_ms)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                raise TriggerError(f"{k} must be a number")
            hold_ns = float(v) * (1.0 if k == "holdoff_ns" else 1e6)
            if not self.HOLDOFF_MIN_NS <= round(hold_ns / 10) * 10 <= self.HOLDOFF_MAX_NS:
                raise TriggerError(f"{k} = {v:g} is outside the hold-off range of the hardware: 100 ns .. 10 s", "the step is 10 ns; the default is 500 ns")
        ty = None if type is None else TRIG_ALIASES.get(str(type).lower(), str(type).lower())
        if ty is not None and ty not in ("edge", "pulse", "overtime"):
            if ty in SOFTWARE_ONLY:
                raise TriggerUnsupported(f"{ty!r} is not a hardware trigger type (hardware: edge, pulse, overtime/timeout)", _hint_software(ty))
            if ty in ("slope", "video", "alternate", "window", "runt", "i2c", "uart", "can", "spi"):
                raise TriggerUnsupported(f"trigger type {ty!r} does not exist in this firmware (slope trigger: inconclusive on the device; video / alternate: untried; serial triggers: not done)",
                                         "hardware: edge, pulse, overtime. Software events: " + ", ".join(SOFTWARE_ONLY))
            raise TriggerError(f"unknown trigger type {type!r}; use edge, pulse or overtime (alias timeout)")
        eff = ty or self.trig_type
        switching = ty is not None and ty != self.trig_type
        trig = {}
        wsel = [(k, v) for k, v in (("width_ns", width_ns), ("width_us", width_us), ("width_ms", width_ms)) if v is not None]
        if len(wsel) > 1:
            raise TriggerError("give only one of width_ns, width_us, width_ms")
        if eff == "edge":
            bad = [k for k, v in (("when", when), ("polarity", polarity), ("width", wsel or None)) if v is not None]
            if bad:
                raise TriggerError(f"{bad} only apply to the pulse and overtime triggers, but the trigger type is edge", "set type='pulse' or 'overtime' in the same call")
        else:
            if slope is not None:
                raise TriggerError(f"slope only applies to the edge trigger (type is {eff}); pulse and overtime use 'polarity' (pos = high pulse, neg = low pulse)")
            if eff == "overtime" and when is not None and when != ">":
                raise TriggerError(f"the overtime trigger only knows 'longer than' (when '>'), asked for {when!r}",
                                   "for 'shorter than / exactly' use type='pulse' with when '<' or '='")
            if wsel:
                k, v = wsel[0]
                w = float(v) * {"width_ns": 1.0, "width_us": 1e3, "width_ms": 1e6}[k]
                if not _tb.TIME_MIN_NS <= w <= _tb.TIME_MAX_NS:
                    raise TriggerError(f"{k} = {v:g} is outside the range of the hardware: {_tb.TIME_MIN_NS} ns .. {_tb.TIME_MAX_NS / 1e9:g} s",
                                       "for longer times use the software timeout of count_events / find_event on a slower timebase" if w > _tb.TIME_MAX_NS else None)
                trig["width_ns"] = w
            elif switching:
                raise TriggerError(f"the {eff} trigger needs a width: width_ns (or width_us / width_ms), 20 ns .. 4 s",
                                   "example: set_trigger(type='pulse', when='>', width_ns=400, polarity='pos')")
            if polarity is not None:
                trig["polarity"] = polarity
            if when is not None:
                trig["when"] = when
            elif eff == "pulse" and switching:
                raise TriggerError("the pulse trigger needs 'when': '<' (narrower than), '>' (wider than), '=' (about equal, 95 .. 105 %) or '!=' (not equal)",
                                   "example: set_trigger(type='pulse', when='<', width_ns=100, polarity='pos')")
        if ty is not None:
            trig["type"] = ty
        if slope is not None:
            trig["slope"] = slope
        if mode is not None:
            trig["mode"] = mode
        if not self.sync_from_device():                # volts need the real V/div and position of CH1
            self.vertical_refresh()
        lsel = [(k, v) for k, v in (("level", level), ("level_counts", level_counts), ("level_v", level_v)) if v is not None]
        if len(lsel) > 1:
            raise TriggerError("give only one of level, level_counts, level_v")
        if lsel:
            k, v = lsel[0]
            if k == "level" and v == "auto":
                trig["level"] = "auto"
            else:
                if isinstance(v, str) or isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                    raise TriggerError(f"{k} must be a number" + (" or 'auto'" if k == "level" else ""), "level_counts is ADC counts (25 per division), level_v is volts")
                counts = float(v) / self.vdiv[0] * _tb.COUNTS_PER_DIV + self.vzero[0] if k == "level_v" else float(v)
                if not -128 <= counts <= 127:
                    lim_v = (127 - self.vzero[0]) / _tb.COUNTS_PER_DIV * self.vdiv[0]
                    raise TriggerError(f"{k} {v:g} is outside the range of the 8 bit converter ({(-128 - self.vzero[0]) / _tb.COUNTS_PER_DIV * self.vdiv[0]:.3g} .. {lim_v:.3g} V at {self.vdiv[0]:g} V/div, -128 .. 127 counts)",
                                       "25 counts are one division; a larger range needs set_vertical(vdiv_v=...)")
                trig["level"] = counts
        if sensitivity is not None:
            if isinstance(sensitivity, str):
                if sensitivity not in SENSITIVITY:
                    raise TriggerError(f"sensitivity must be one of {sorted(SENSITIVITY)} or a register value", "high = 0x5500, mid = 0x4000, low = 0x39C0 (the hysteresis of the edge trigger)")
                trig["sens"] = SENSITIVITY[sensitivity]
            else:
                trig["sens"] = int(sensitivity)
        if trig:
            try:
                self.configure(trigger=trig)
            except ValueError as e:
                raise TriggerError(str(e)) from None
        if hold_ns is not None:
            from .horizontal import HorizontalError, HorizontalUnsupported
            try:
                self.set_holdoff(ns=hold_ns)
            except HorizontalError as e:
                raise TriggerError(str(e), e.hint) from None
            except HorizontalUnsupported as e:
                raise TriggerUnsupported(str(e), e.hint) from None
        return self.trigger_info()

    def trigger_info(self):
        """The hardware trigger as the scope has it now: type, level in counts and volts, polarity / condition / width, and its limits."""
        lvl = self.level
        d = {"hardware": True, "source": "ch1", "type": self.trig_type, "mode": "auto" if self.auto else "normal",
             "level_counts": lvl, "level_v": None if lvl is None else round((lvl - self.vzero[0]) / _tb.COUNTS_PER_DIV * self.vdiv[0], 6),
             "sensitivity_register": self.sens,
             "sensitivity": next((k for k, v in SENSITIVITY.items() if v == self.sens), "custom"),
             "units": {"level_counts": "ADC counts, 25 per division", "level_v": "V (CH1, (level_counts - position) x volts per division / 25)", "width_ns": "ns"},
             "holdoff_ns": (50 if self.holdoff_clocks is None else self.holdoff_clocks) * 10,
             "limits": {"source": "CH1 only", "width_ns": [_tb.TIME_MIN_NS, _tb.TIME_MAX_NS], "width_step_ns": 10, "holdoff": "100 ns .. 10 s in steps of 10 ns (default 500 ns), set_trigger(holdoff_ns=) or set_holdoff",
                        "coupling": "none (follows the input coupling)", "noise_reject": "none (sensitivity = hysteresis)"}}
        w = []
        if self.trig_type == "edge":
            d["slope"] = "fall" if self.slope else "rise"
        else:
            d["polarity"] = "neg" if self.trig_neg else "pos"
            d["width_ns"] = self.trig_width_ns
            d["width_ns_effective"] = int(self.trig_width_ns) // 10 * 10
            if self.trig_type == "pulse":
                d["when"] = self.trig_when
                if self.trig_when == "=":
                    d["window_ns"] = [d["width_ns_effective"] * 95 // 100, d["width_ns_effective"] * 105 // 100]
            else:
                d["when"] = ">"
            if self.timebase is not None:
                pre = _tb.TRIGGER_INDEX * self.period_ns
                if self.trig_width_ns > pre:
                    w.append(f"the width ({self.trig_width_ns} ns) is longer than the part of the record before the trigger point ({pre:g} ns at timebase {self.timebase}): "
                             f"the pulse is not shown completely; choose a slower timebase")
            if self.trig_width_ns % 10:
                w.append(f"the width is rounded down to 10 ns steps ({d['width_ns_effective']} ns)")
            if self.auto:
                w.append("mode is auto: when no pulse / timeout happens within about 50 ms the scope takes a record anyway (flagged not triggered); use mode 'normal' to wait for the event")
        if self.timebase is not None:
            d["timebase"] = self.timebase
            d["sample_period_ns"] = self.period_ns
            d["record_ns"] = self.period_ns * _tb.NSAMP
        d["warnings"] = w
        return d

    def _dead_time_per_record_s(self):
        v = getattr(self.transport, "dead_time_s", None)
        return (float(v), "simulated read-out + USB time") if v is not None else (DEVICE_DEAD_S, "estimate for the real scope: read-out, USB turn-around and re-arm")

    def _event_backend(self, backend):
        if backend not in EVENT_BACKENDS:
            raise TriggerError(f"backend must be one of {list(EVENT_BACKENDS)}")
        from .transport import SimTransport
        if backend == "auto":
            if isinstance(self.transport, SimTransport) or not hasattr(self.transport, "history_request"):
                return "host"
            from .transport import Transport
            return "host" if type(self.transport).history_request is Transport.history_request else "device"
        return backend

    def _event_check(self, condition, params, channel):
        if channel not in (1, 2):
            raise EventParamError("channel must be 1 or 2")
        if isinstance(condition, str):
            condition = condition.strip().lower()
        self.vertical_refresh()
        params = dict(params or {})
        if condition == "level" and "level_v" in params and "level_counts" not in params and self.vdiv[channel - 1] > 0:
            params["level_counts"] = int(round(params.pop("level_v") / self.vdiv[channel - 1] * 25 + self.vzero[channel - 1]))
        return ev.check_params(condition, params, self.vdiv[channel - 1])

    def _record_events(self, condition, thr, rec, channel, prev):
        x = rec.channel(channel)
        pv = prev if prev is not None and prev[1] == rec.timebase else None
        return ev.find_events(condition, thr, x, rec.period_ns, None if pv is None else pv[0], rec.trigger_index)

    @staticmethod
    def _event_time_s(rec, e):
        end = rec.timestamp_s
        if e.get("index") is None:
            return end - (len(rec.ch1) - rec.trigger_index) * rec.period_ns * 1e-9
        return end - (len(rec.ch1) - e["index"]) * rec.period_ns * 1e-9

    def _stats(self, mode, t0, t1, n_rec, n_to, n_forced, n_trig, timeout_ms, backend, extra=None):
        rec_ns = float(self.period_ns) * _tb.NSAMP
        elapsed = max(t1 - t0, 1e-9)
        dead_s, basis = self._dead_time_per_record_s()
        if mode == "hardware_trigger":
            dead = min(elapsed, n_rec * dead_s)
            obs = max(elapsed - dead, 0.0)
            frac = obs / elapsed
        else:
            obs = n_rec * rec_ns * 1e-9 + n_to * timeout_ms * 1e-3
            frac = min(1.0, obs / elapsed)
            dead = elapsed - min(obs, elapsed)
        st = {"mode": mode, "backend": backend, "records_checked": n_rec, "records_triggered": n_trig, "records_forced": n_forced, "timeouts": n_to,
              "elapsed_s": round(elapsed, 6), "record_ns": rec_ns, "observed_s": round(obs, 6), "observed_fraction": round(frac, 4),
              "dead_time_s": round(dead, 6), "dead_time_fraction": round(1.0 - frac, 4),
              "dead_time_per_record_s": round(dead_s, 6), "dead_time_basis": basis if mode == "hardware_trigger" else "measured: elapsed scope time minus the time covered by records",
              "clock": "simulated scope time" if hasattr(self.transport, "now_ns") else "wall clock"}
        if 0 < frac < 1:
            st["occurrences_for_90_percent"] = int(math.ceil(math.log(0.1) / math.log(1.0 - frac))) if mode != "hardware_trigger" else None
        if extra:
            st.update(extra)
        st["units"] = {"elapsed_s": "s", "record_ns": "ns", "observed_s": "s", "dead_time_s": "s", "dead_time_per_record_s": "s", "observed_fraction": "0..1", "dead_time_fraction": "0..1"}
        return st

    def arm_event_trigger(self, condition, params=None, max_records=300, timeout_s=None, stop=True, channel=1, max_hits=1, holdoff_s=0.0,
                          timeout_ms=500, backend="auto", raw=True, every=0, resume=False, on_hit=None):
        """Software trigger with stop on match: take records until one holds the event, then return it (``stop=False`` keeps going and collects up to
        ``max_hits``).  condition: 'wider' | 'narrower' | 'glitch' (params {'width_ns': ..}), 'runt' ({'runt_pct': 10..99}), 'edges' ({'edge_count': n}),
        'level' ({'level_counts': n} or {'level_v': volts}), 'differs' ({'delta_counts': n}); the semantics are those of the device's software
        trigger (docs/trigger_types.md).  channel 1 or 2.  The budget is ``max_records`` records and ``timeout_s`` seconds of scope time.
        holdoff_s: events closer than this to the previous counted event are ignored (software hold-off).
        resume (device backend): go back to RUN after a stop on match instead of staying on the hit record.
        backend: 'host' (the PC takes every record over the link and tests it), 'device' (the firmware's software trigger runs in the scope's
        own loop: far less dead time; needs the device service) or 'auto'.
        Returns EventResult: ``matched``, ``hits`` (record + events with position in ns re. the trigger point + scope-clock time), ``stats`` with the
        records checked and the dead-time share: the scope is blind between two records, so a rare event can fall into the gap."""
        condition, thr, canon = self._event_check(condition, params, channel)
        if max_hits < 1 or max_records < 1:
            raise TriggerError("max_hits and max_records must be >= 1")
        be = self._event_backend(backend)
        if be == "device":
            return self._events_device(condition, thr, canon, channel, "stop" if stop else "count", timeout_s, max_hits, every, resume)
        return self._events_host(condition, thr, canon, channel, stop, max_records, timeout_s, max_hits, holdoff_s, timeout_ms, raw, on_hit)

    def _events_host(self, condition, thr, canon, channel, stop, max_records, timeout_s, max_hits, holdoff_s, timeout_ms, raw, on_hit, count_all=False):
        from .scope import AcquisitionTimeout
        if self.timebase is None:
            self.configure()
        t0 = self.clock()
        hits, evs, prev = [], [], None
        n = to = forced = trig = 0
        last_t = None
        while n + to < max_records:
            if timeout_s is not None and self.clock() - t0 >= timeout_s:
                break
            try:
                r = self._acquire_one(raw, timeout_ms)
            except AcquisitionTimeout:
                to += 1
                continue
            n += 1
            forced += not r.triggered
            trig += bool(r.triggered)
            found = []
            for e in self._record_events(condition, thr, r, channel, prev):
                te = self._event_time_s(r, e)
                if holdoff_s and last_t is not None and te - last_t < holdoff_s:
                    continue
                last_t = te
                e = dict(e, record_index=r.index, time_s=round(te, 9))
                found.append(e)
            prev = (r.channel(channel), r.timebase)
            if found:
                evs += found
                hit = {"record_index": r.index, "time_s": r.timestamp_s, "event_time_s": found[0]["time_s"], "events": found, "record": r}
                hits.append(hit)
                if on_hit:
                    on_hit(hit)
                if stop and len(hits) >= max_hits:
                    break
        t1 = self.clock()
        st = self._stats("software_events", t0, t1, n, to, forced, trig, timeout_ms, "host")
        note = _dead_note(st)
        if not hits:
            note = ("No event in the records looked at. " + note).strip()
        return EventResult(condition, canon, channel, bool(hits), hits, evs, st, note)

    def count_events(self, condition=None, params=None, duration_s=10.0, max_records=2000, channel=1, holdoff_s=0.0, timeout_ms=500,
                     backend="auto", raw=True, max_events=10000, on_event=None):
        """Count how often an event happens within ``duration_s`` seconds of scope time (or ``max_records``) and tell the rate and the gaps.
        condition: a software event (see arm_event_trigger), or None = count the records the HARDWARE trigger (set_trigger: pulse, overtime,
        edge) delivers in mode normal; each triggered record is one event and the scope is blind only for the read-out after each of them.
        Result: ``count``, ``rate_per_s_seen`` (events per second of elapsed time), ``rate_per_s_estimate`` (per second of OBSERVED time: the
        better guess of the true rate, with ``rate_uncertainty_per_s``), ``intervals_s`` {min, median, max, list} between the events seen (a missed
        event makes an interval a multiple of the true period), and ``stats`` with the dead-time share."""
        hw = condition is None
        if hw:
            if params:
                raise EventParamError("params need a condition; without a condition the hardware trigger is counted")
            thr, canon = None, {}
        else:
            condition, thr, canon = self._event_check(condition, params, channel)
        be = self._event_backend(backend)
        if be == "device" and not hw:
            res = self._events_device(condition, thr, canon, channel, "count", duration_s, 32, 0, False)
            return self._count_finish(res, hw, duration_s)
        if self.timebase is None:
            self.configure()
        if hw:
            res = self._events_hw(max_records, duration_s, holdoff_s, timeout_ms, raw, on_event)
        else:
            def cb(h):
                for e in h["events"]:
                    on_event(e)
            res = self._events_host(condition, thr, canon, channel, False, max_records, duration_s, max_records, holdoff_s, timeout_ms, raw,
                                    cb if on_event else None, count_all=True)
        res.events = res.events[:max_events]
        return self._count_finish(res, hw, duration_s)

    def _events_hw(self, max_records, duration_s, holdoff_s, timeout_ms, raw, on_event):
        from .scope import AcquisitionTimeout
        t0 = self.clock()
        hits, evs = [], []
        n = to = forced = trig = 0
        last_t = None
        while n + to < max_records:
            if duration_s is not None and self.clock() - t0 >= duration_s:
                break
            try:
                r = self._acquire_one(raw, timeout_ms)
            except AcquisitionTimeout:
                to += 1
                continue
            n += 1
            if not r.triggered:
                forced += 1
                continue
            trig += 1
            te = self._event_time_s(r, {"index": None})
            if holdoff_s and last_t is not None and te - last_t < holdoff_s:
                continue
            last_t = te
            e = {"kind": "trigger", "index": r.trigger_index, "time_ns": 0.0, "record_index": r.index, "time_s": round(te, 9)}
            evs.append(e)
            hits.append({"record_index": r.index, "time_s": r.timestamp_s, "event_time_s": te, "events": [e], "record": None})
            if on_event:
                on_event(e)
        t1 = self.clock()
        st = self._stats("hardware_trigger", t0, t1, n, to, forced, trig, timeout_ms, "host")
        info = self.trigger_info()
        note = _dead_note(st)
        if forced:
            note = (f"{forced} record(s) were forced by the auto trigger and are not counted: use set_trigger(mode='normal') to count only real trigger events. " + note)
        return EventResult("hardware:" + info["type"], {k: info[k] for k in ("type", "when", "width_ns", "polarity", "slope", "level_counts") if k in info}, 1,
                           bool(evs), hits, evs, st, note.strip())

    def _count_finish(self, res, hw, duration_s):
        evs = res.events
        st = res.stats
        n = int(st.get("hits_total", len(evs)))              # the device keeps only the last 32 hit records but counts them all
        obs = max(st["observed_s"], 1e-9)
        el = max(st["elapsed_s"], 1e-9)
        ts = [e["time_s"] for e in evs]
        gaps = [round(b - a, 9) for a, b in zip(ts[:-1], ts[1:])]
        hwm = st["mode"] == "hardware_trigger"
        m = n / el
        tau = st.get("dead_time_per_record_s") or 0.0
        out = {"count": n, "rate_per_s_seen": round(m, 6),
               "rate_per_s_estimate": round(m if hwm else (n / obs if n else 0.0), 6),
               "rate_uncertainty_per_s": round(math.sqrt(n) / (el if hwm else obs), 6) if n else None,
               "intervals_s": {"count": len(gaps), "min": min(gaps) if gaps else None, "median": float(np.median(gaps)) if gaps else None,
                               "max": max(gaps) if gaps else None, "list": gaps[:100]},
               "units": {"rate_per_s_seen": "1/s", "rate_per_s_estimate": "1/s", "intervals_s": "s"}}
        if hwm:
            if m * tau < 1:
                out["rate_per_s_if_random_arrival"] = round(m / (1.0 - m * tau), 6)
            out["rate_note"] = ("hardware trigger: every event that arrives while the scope is armed gives one record; after each record the scope is blind for the read-out "
                                f"(about {tau * 1e3:.1f} ms). rate_per_s_estimate = events seen per elapsed second (exact for events further apart than the blind time, e.g. periodic ones); "
                                "rate_per_s_if_random_arrival corrects for events that arrive at random and fall into the blind time. Events closer together than the blind time are lost.")
        else:
            out["rate_note"] = ("software events: rate_per_s_estimate = events per second of OBSERVED time (the blind gaps between records excluded), right when the event is not locked "
                                "to the scope's own timing; rate_per_s_seen = events per elapsed second. Intervals contain missed events as multiples of the true period.")
        res.extra.update(out)
        return res

    def _key(self, name):
        try:
            from hantek import KEY_INDEX
        except Exception as e:
            from .transport import TransportError
            raise TransportError(f"cannot press {name}: tools/hantek.py not importable ({e})") from None
        return KEY_INDEX[name]

    def _device_mode(self):
        r = self.transport.device_request(0x71, b"")
        return r[9] if r and len(r) > 9 else None

    def _ensure_running(self):
        m = self._device_mode()
        if m not in (None, 0):
            self.transport.key_request(self._key("CT-RS"))
            self.transport.sleep(0.2)

    def _events_device(self, condition, thr, canon, channel, mode, timeout_s, max_hits, every, resume):
        """The firmware tests every record of its run loop (no USB per record) and stops on a match ('stop') or counts ('count')."""
        from .transport import TransportError
        if timeout_s is None:
            timeout_s = 30.0
        self._ensure_running()
        self.history_live(mode, condition, thr, channel, every)
        t0 = time.time()
        info = None
        try:
            while True:
                info = self.history_live_info()
                if mode == "stop" and info["state"] == "matched":
                    break
                if time.time() - t0 >= timeout_s:
                    break
                self.transport.sleep(0.05)
            info = self.history_live_info()
            hits, evs = [], []
            for k in range(1, min(info["listed"], max_hits if mode == "stop" else 32) + 1):
                rec = self.history_live_get(k)
                found = [dict(e, record_index=rec.index, time_s=round(self._event_time_s(rec, e), 9)) for e in self._record_events(condition, thr, rec, channel, None)]
                evs += found
                hits.append({"record_index": rec.index, "time_s": rec.timestamp_s, "event_time_s": found[0]["time_s"] if found else rec.timestamp_s,
                             "events": found, "record": rec, "score": rec.info.get("score")})
        except TransportError:
            raise
        finally:
            try:
                self.history_live("off")
            except Exception:
                pass
        el = max(info["elapsed_s"], 1e-9)
        n_all = info["checked"] + info["skipped"]
        rec_ns = float(self.period_ns) * _tb.NSAMP if self.timebase is not None else float(hits[0]["record"].record_ns if hits else 0)
        blind = hits[0]["record"].info.get("blind_us", 0) * 1e-6 if hits else 0.0
        obs = min(el, n_all * rec_ns * 1e-9)
        st = {"mode": "software_events", "backend": "device", "records_checked": info["checked"], "records_skipped_untested": info["skipped"],
              "tested_every_nth_record": info["every"], "hits_total": info["hits"], "elapsed_s": el, "record_ns": rec_ns, "observed_s": round(obs, 6),
              "observed_fraction": round(obs / el, 4), "dead_time_s": round(el - obs, 6), "dead_time_fraction": round(1 - obs / el, 4),
              "dead_time_per_record_s": blind, "dead_time_basis": "measured by the scope (blind time of the hit record) and from the scope clock",
              "test_cost_us": info["cost_us"], "clock": "device clock",
              "units": {"elapsed_s": "s", "record_ns": "ns", "dead_time_s": "s", "dead_time_per_record_s": "s"}}
        note = _dead_note(st)
        if info["skipped"]:
            note += f" {info['skipped']} record(s) were not tested at all because the test would cost too much time (checks every {info['every']}th record)."
        if not info["hits"]:
            note = "No event in the records looked at. " + note
        res = EventResult(condition, canon, channel, bool(info["hits"]), hits, evs, st, note.strip())
        if mode == "stop" and hits:
            if resume:
                self._ensure_running()
                res.extra["device_state"] = "running again"
            else:
                res.extra["device_state"] = "stopped on the hit record (shown on the scope); resume_run() or RUN continues"
        return res

    def resume_run(self):
        """Put the scope back to RUN after a stop on match (device service only)."""
        self._ensure_running()
        return {"mode": self._device_mode()}
