"""Horizontal position, zoom window and trigger hold-off (mixin of ``Scope``) and their simulation (experimental).

The record holds 4064 samples per channel, trigger point at sample 2022; the screen shows a window of 3200 of them (16 divisions of 200 samples).

* ``position``: samples the trigger point sits right of the screen centre (positive: shows more of the time before the trigger). Full window: -442 .. +422 samples.
* ``zoom``: x1 .. x32 = window of 3200 / zoom samples around the screen centre.

This is a display setting of ``otd`` (link command 0x77, ops 5 get, 6 set, 7 position 0): acquisition and trigger are unchanged and measurements read the whole record.
A true trigger delay (FPGA pre/post-trigger counters) is not implemented and unconfirmed on the real scope.
The position is kept in time when the time base changes and saved in settings.cfg.

The hold-off (trigger registers 0x0a / 0x0b, 10 ns clocks, 100 ns .. 10 s) goes through CONFIG (0x70) with a hold-off field at offset 37; it is the only trigger register written here.
"""
from __future__ import annotations

import math
import struct

from . import _tb

NSAMP = _tb.NSAMP
CENTER = _tb.TRIGGER_INDEX
FULL_SPAN = 3200
SAMPLES_PER_DIV = 200
ZOOMS = (1, 2, 4, 8, 16, 32)
HOLD_MIN, HOLD_MAX, HOLD_DEFAULT = 10, 1_000_000_000, 50          # clocks of 10 ns: 100 ns .. 10 s, default 500 ns
CONFIG_HEAD = struct.pack("<BBhHBBIBBBI", 0xFF, 0xFF, 0x7FFF, 0xFFFF, 0xFF, 0xFF, 0xFFFFFFFF, 0xFF, 0xFF, 0xFF, 0xFFFFFFFF)


class HorizontalError(ValueError):
    """A value the scope would refuse (nothing was sent). ``hint`` says what is allowed."""

    def __init__(self, message, hint=None, allowed=None):
        super().__init__(message)
        self.hint, self.allowed = hint, allowed


class HorizontalUnsupported(IOError):
    """The scope does not answer the horizontal command (a firmware without it, or a transport that cannot carry it)."""

    def __init__(self, message, hint=None):
        super().__init__(message)
        self.hint = hint


def span_of(zoom):
    return FULL_SPAN // ZOOMS[zoom]


def limits_of(zoom):
    """(lowest, highest) position in samples at a zoom: the window stays inside the record."""
    span = span_of(zoom)
    return CENTER - span // 2 - (NSAMP - span), CENTER - span // 2


def start_of(position, zoom):
    span = span_of(zoom)
    return max(0, min(NSAMP - span, CENTER - position - span // 2))


def step_of(zoom):
    """one code of the knob (four per detent): 1/640 of the window = one pixel, at least one sample; a detent = 4 codes = 20 samples at x1"""
    return max(1, span_of(zoom) // 640)


def rescale(position, from_tb, to_tb, zoom):
    """the same time after a change of the time base (samples rescaled, truncated towards zero, clamped to the record)"""
    lo, hi = limits_of(zoom)
    po, pn = _tb.sample_period_ns(from_tb), _tb.sample_period_ns(to_tb) or 1
    return max(lo, min(hi, int(position * po / pn)))


def zoom_index(factor):
    """index of a zoom factor 1, 2, 4, 8, 16, 32 (or of an index given as 'x4')"""
    if isinstance(factor, str):
        factor = factor.strip().lower().lstrip("x")
    try:
        f = int(float(factor))
    except (TypeError, ValueError):
        raise HorizontalError(f"zoom must be one of {list(ZOOMS)} (asked for {factor!r})", allowed=list(ZOOMS)) from None
    if f not in ZOOMS:
        raise HorizontalError(f"zoom must be one of {list(ZOOMS)} (asked for {factor!r})", "the window shows 3200 / zoom samples", list(ZOOMS))
    return ZOOMS.index(f)


def holdoff_step(clocks, direction):
    """the next value of the 1-2-5 series from 100 ns to 10 s (clocks of 10 ns), longer for direction > 0"""
    series = [m * 10 ** d for d in range(10) for m in (1, 2, 5) if HOLD_MIN <= m * 10 ** d <= HOLD_MAX]
    if direction > 0:
        return next((v for v in series if v > clocks), HOLD_MAX)
    return next((v for v in reversed(series) if v < clocks), HOLD_MIN)


def format_position(ns):
    """'+12.4 us', '-1.25 ms', '0 ns': three significant digits with a sign (the readout of the scope)"""
    if not ns:
        return "0 ns"
    sign, v = ("-" if ns < 0 else "+"), abs(ns)
    div, unit = (1e9, "s") if v >= 1e9 else (1e6, "ms") if v >= 1e6 else (1e3, "us") if v >= 1e3 else (1, "ns")
    x = v / div
    txt = str(round(x)) if div == 1 or x >= 100 else f"{x:.1f}" if x >= 10 else f"{x:.2f}"
    return f"{sign}{txt} {unit}"


def _decode(r):
    """the 28 byte reply of 0x77 ops 5, 6, 7 (layout in target/otd/link.c do_cursor)"""
    if len(r) < 28:
        raise HorizontalUnsupported(f"horizontal position: short reply ({len(r)} bytes)", "the device service is too old: update otd on the scope")
    pos, zoom, span, start, lo, hi, per, pos_ns, hold = struct.unpack("<hBHHhhIqI", r[1:28])
    return {"position_samples": pos, "zoom_index": zoom, "window_samples": span, "first_sample": start, "min_samples": lo, "max_samples": hi,
            "sample_period_ns": per, "position_ns": pos_ns, "holdoff_clocks": hold}


def _info(d):
    zoom = ZOOMS[d["zoom_index"]]
    per = d["sample_period_ns"]
    ns = d["position_ns"]
    return {
        "position_samples": d["position_samples"], "position_s": ns * 1e-9, "position_div": d["position_samples"] / SAMPLES_PER_DIV,
        "delay_s": -ns * 1e-9, "position_text": format_position(ns),
        "zoom": zoom, "window_samples": d["window_samples"], "window_s": d["window_samples"] * per * 1e-9, "window_div": d["window_samples"] / SAMPLES_PER_DIV,
        "first_sample": d["first_sample"], "last_sample": d["first_sample"] + d["window_samples"] - 1,
        "trigger_sample": CENTER, "limits_samples": [d["min_samples"], d["max_samples"]],
        "limits_s": [d["min_samples"] * per * 1e-9, d["max_samples"] * per * 1e-9], "limits_div": [d["min_samples"] / SAMPLES_PER_DIV, d["max_samples"] / SAMPLES_PER_DIV],
        "sample_period_ns": per, "holdoff_ns": d["holdoff_clocks"] * 10,
        "meaning": "position: where the trigger point sits right of the screen centre (positive = the waveform moves right); delay_s = -position_s is the time at the screen "
                   "centre relative to the trigger. A display setting of the scope: the acquisition and the trigger are unchanged and measurements use the whole record.",
        "experimental": True,
        "not_confirmed": "a true trigger delay (FPGA pre- and post-trigger counters) is not part of this and is unconfirmed on the real scope",
    }


class HorizontalMixin:
    """Horizontal position / zoom window and the trigger hold-off of the scope (see the module text)."""

    HOLDOFF_MIN_NS, HOLDOFF_MAX_NS = HOLD_MIN * 10, HOLD_MAX * 10

    def _hz_request(self, payload, what):
        from .transport import TransportError
        try:
            r = self.transport.device_request(0x77, bytes(payload))
        except TransportError as e:
            raise HorizontalUnsupported(f"{what}: {e}", "the horizontal position needs the device service otd (or the simulator); update otd on the scope") from None
        if not r:
            raise HorizontalUnsupported(f"{what}: empty reply", "the device service is too old: update otd on the scope")
        if r[0] == 1:
            raise HorizontalError(f"{what}: the scope refused the value (out of range)", "see horizontal_info()['limits_samples'] for the range at this zoom")
        if r[0]:
            raise HorizontalUnsupported(f"{what}: refused (result {r[0]})", "the device service is too old: update otd on the scope")
        return _decode(r)

    def horizontal_info(self):
        """Horizontal position, zoom and window as the scope has them now (read only): position in samples / seconds / divisions, delay at the screen
        centre, the zoom, the visible samples, the limits at this zoom and the hold-off."""
        return _info(self._hz_request([5], "horizontal position"))

    def set_horizontal_position(self, position_div=None, *, position_s=None, position_samples=None, delay_s=None, zoom=None, center=False):
        """Move the window over the record (display only; Experimental). Only what is given changes; the result is ``horizontal_info()``.

        Give at most one of position_div (divisions, 200 samples each), position_s (seconds), position_samples or delay_s (= minus position_s: the time at the
        screen centre relative to the trigger point); positive position moves the waveform right and shows more of the time before the trigger. ``zoom`` is
        1, 2, 4, 8, 16 or 32 (window of 3200 / zoom samples around the centre of the screen). ``center=True`` is the press of the knob: position 0 (the zoom stays)."""
        given = [k for k, v in (("position_div", position_div), ("position_s", position_s), ("position_samples", position_samples), ("delay_s", delay_s)) if v is not None]
        if len(given) > 1:
            raise HorizontalError(f"give only one of position_div, position_s, position_samples, delay_s (got {given})")
        if center and given:
            raise HorizontalError("center=True is position 0: do not give a position as well")
        cur = self._hz_request([5], "horizontal position")
        per = cur["sample_period_ns"]
        z = cur["zoom_index"] if zoom is None else zoom_index(zoom)
        lo, hi = limits_of(z)
        samples = None
        if center:
            samples = 0
        elif given:
            k = given[0]
            v = {"position_div": position_div, "position_s": position_s, "position_samples": position_samples, "delay_s": delay_s}[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                raise HorizontalError(f"{k} must be a number")
            if k == "position_div":
                samples = round(float(v) * SAMPLES_PER_DIV)
            elif k == "position_s":
                samples = round(float(v) * 1e9 / per)
            elif k == "delay_s":
                samples = -round(float(v) * 1e9 / per)
            else:
                samples = round(float(v))
            if not lo <= samples <= hi:
                raise HorizontalError(f"{k} = {v:g} is outside the window of the record at zoom x{ZOOMS[z]}: {lo / SAMPLES_PER_DIV:+.2f} .. {hi / SAMPLES_PER_DIV:+.2f} divisions "
                                      f"({lo * per * 1e-9:+.6g} .. {hi * per * 1e-9:+.6g} s, {lo} .. {hi} samples at {per} ns)",
                                      "the record holds 2022 samples before the trigger point and 2042 after it; a larger zoom allows a larger range", [lo, hi])
        if samples is None and zoom is None:
            return _info(cur)
        if center and zoom is None:
            return _info(self._hz_request([7], "horizontal position"))
        payload = struct.pack("<BhB", 6, 0x7FFF if samples is None else samples, 0xFF if zoom is None else z)
        return _info(self._hz_request(payload, "horizontal position"))

    def reset_horizontal_position(self):
        """the press of the HORIZONTAL POSITION knob: position 0, the trigger point in the middle of the screen (the zoom stays)"""
        return _info(self._hz_request([7], "horizontal position"))

    def holdoff_info(self):
        """the trigger hold-off now: clocks, ns and the limits (read from the same block as the horizontal position)"""
        d = self._hz_request([5], "hold-off")
        return {"holdoff_ns": d["holdoff_clocks"] * 10, "holdoff_clocks": d["holdoff_clocks"], "limits_ns": [self.HOLDOFF_MIN_NS, self.HOLDOFF_MAX_NS], "step_ns": 10,
                "default_ns": HOLD_DEFAULT * 10, "registers": "0x0a / 0x0b (10 ns clocks), taken over by a pulse on bit 1 of register 0x2e"}

    def set_holdoff(self, ns=None, *, us=None, ms=None, s=None, step=None):
        """Set the trigger hold-off: after a trigger the next one is accepted only after this time. 100 ns .. 10 s in steps of 10 ns (default 500 ns); ``step=+1`` /
        ``-1`` goes to the next longer / shorter value of the 1-2-5 series. Writes the trigger hold-off registers only. Returns ``holdoff_info()``."""
        sel = [(k, v) for k, v in (("ns", ns), ("us", us), ("ms", ms), ("s", s)) if v is not None]
        if len(sel) + (step is not None) != 1:
            raise HorizontalError("give exactly one of ns, us, ms, s or step")
        if step is not None:
            cur = self._hz_request([5], "hold-off")["holdoff_clocks"]
            clocks = holdoff_step(cur, 1 if step > 0 else -1)
        else:
            k, v = sel[0]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                raise HorizontalError(f"{k} must be a number")
            ns_ = float(v) * {"ns": 1.0, "us": 1e3, "ms": 1e6, "s": 1e9}[k]
            clocks = round(ns_ / 10)
            if not HOLD_MIN <= clocks <= HOLD_MAX:
                raise HorizontalError(f"{k} = {v:g} is outside the hold-off range of the hardware: 100 ns .. 10 s", "the step is 10 ns; the default is 500 ns", [self.HOLDOFF_MIN_NS, self.HOLDOFF_MAX_NS])
        self.holdoff_clocks = clocks
        from .transport import TransportError
        try:
            r = self.transport.device_request(0x70, CONFIG_HEAD + b"\xff" * 18 + struct.pack("<I", clocks))
        except TransportError as e:
            raise HorizontalUnsupported(f"hold-off: {e}", "the hold-off needs the device service otd (or the simulator); update otd on the scope") from None
        if not r or r[0] == 1:
            raise HorizontalError("hold-off: the scope refused the value", "100 ns .. 10 s")
        if r[0]:
            raise HorizontalUnsupported(f"hold-off: refused (result {r[0]})", "the device service is too old: update otd on the scope")
        return self.holdoff_info()


class SimHorizontal:
    """The horizontal block of the simulated scope: the same answers as ``otd`` (link 0x77 ops 5, 6, 7 and the hold-off of 0x70)."""

    def __init__(self, transport):
        self.t = transport
        self.position, self.zoom, self.holdoff = 0, 0, HOLD_DEFAULT
        self._tb = None

    def _tb_now(self):
        per = int(self.t.period_ns)
        return per

    def follow_time_base(self):
        """a change of the sample period (time base): the position stays the same in time"""
        per = int(self.t.period_ns)
        if self._tb is not None and per != self._tb and self.position:
            lo, hi = limits_of(self.zoom)
            self.position = max(lo, min(hi, int(self.position * self._tb / per)))
        self._tb = per

    def horizontal(self, p):
        self.follow_time_base()
        op = p[0] if p else 0xFF
        if op == 6:
            if len(p) < 4:
                return b"\x01"
            pos = struct.unpack_from("<h", p, 1)[0]
            z = self.zoom if p[3] == 0xFF else p[3]
            if z >= len(ZOOMS):
                return b"\x01"
            lo, hi = limits_of(z)
            if pos != 0x7FFF and not lo <= pos <= hi:
                return b"\x01"
            self.position = max(lo, min(hi, self.position if pos == 0x7FFF else pos))
            self.zoom = z
        elif op == 7:
            self.position = 0
        elif op != 5:
            return b"\x03"
        lo, hi = limits_of(self.zoom)
        per = int(self.t.period_ns)
        return b"\x00" + struct.pack("<hBHHhhIqI", self.position, self.zoom, span_of(self.zoom), start_of(self.position, self.zoom), lo, hi, per, self.position * per, self.holdoff)

    def config(self, p):
        """0x70 with a hold-off field only (everything else kept): the registers 0x0a / 0x0b follow; any other CONFIG is not simulated"""
        if len(p) < 41 or p[:19] != CONFIG_HEAD[:19] or any(b != 0xFF for b in p[19:37]):
            return None
        hold = struct.unpack_from("<I", p, 37)[0]
        if hold == 0xFFFFFFFF:
            return b"\x00"
        if not HOLD_MIN <= hold <= HOLD_MAX:
            return b"\x01"
        self.holdoff = hold
        self.t.regs[0x0a], self.t.regs[0x0b] = hold & 0xFFFF, hold >> 16
        return b"\x00"
