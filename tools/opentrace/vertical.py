"""Vertical front end: range (V/div), coupling, bandwidth limit, position, channel on / off, probe, invert (mixin of ``Scope``).

All changes go through the guarded firmware paths (``target/otd/analog.c`` behind ``vert.c``): AFE command 0x7c (ops 5 .. 10) for the analog stage and UI_KEY 0x72 for
software-only settings. The library has no register access. The analog stage is controlled only on a scope started with -K (otd writes the whole front end itself,
cold start); in the default boot the analog gate stays closed and every change is refused.

Channels are 1 and 2. Volts per division are the value shown on the scope (input range x probe factor).
"""
from __future__ import annotations

import contextlib
import struct
import warnings

import numpy as np

from . import _tb
from .frontend_sim import KEY_CH_MENU, PAGE_CH, PROBE_X, VDIV_UV, VPOS_LIMIT

RANGES_INPUT_V = tuple(round(u * 1e-6, 9) for u in VDIV_UV)          # volts per division at the input, range index 0 .. 10
SENSITIVE_BELOW = 3                                         # the ranges 0 .. 2 (< 20 mV/div) need allow_sensitive
RELAY_LIMIT = 40
RELAY_WINDOW_S = 600
DIVIDER_FROM = 7                                            # ranges >= 7 use the 1:25 divider relay
COUPLINGS = ("dc", "ac", "gnd")
POSITION_MAX_COUNTS = 100                                   # the visible grid: +-4 divisions
GRID_COUNTS = 8 * _tb.COUNTS_PER_DIV                        # height of the grid in counts
SETTLE_S = 0.15                                             # wait after a change (relays settle; the firmware itself keeps 100 ms between ranges)
STEP_GAP_S = 0.11                                           # between two range steps of one change (the firmware refuses less than 100 ms)
KEY_FN = {2: 2, 3: 3, 4: 4}                                 # entries of a channel page: PROBE, INVERT, CHANNEL (index of FN-n in hantek.KEYS = n)

_REASONS = {
    1: ("value_not_allowed", "bad channel"),
    2: ("gate_closed", "the front end is locked: the analog stage is controlled only on a scope started with -K (otd cold start / 'novendor' boot)"),
    3: ("gate_closed", "the front end is not initialised: it is written only after the cold start of a scope started with -K"),
    4: ("channel_locked", "the front end is locked after a hardware rule was hit: restart otd"),
    8: ("no_hardware", "no hardware"),
    11: ("channel_locked", "the front end is locked after a hardware rule was hit: restart otd"),
    13: ("not_armed", "the front end is not armed: it is armed by the cold start of a scope started with -K"),
    14: ("calibration_missing", "the calibration data of the scope is missing or implausible"),
    15: ("sensitive_range", "the three most sensitive ranges (2, 5 and 10 mV/div at the input) need allow_sensitive"),
    16: ("too_fast", "range changes of a channel must be at least 100 ms apart"),
    17: ("relay_limit", "relay limit reached: at most 40 relay changes in any 10 minutes"),
    18: ("value_not_allowed", "value outside the limits of the front end"),
}


class VerticalError(IOError):
    """A refusal or failure of a vertical change. ``kind``: gate_closed, not_armed, channel_locked, relay_limit, sensitive_range, session_limit, menu_busy,
    too_fast, calibration_missing, no_hardware, unavailable, verify_failed, value_not_allowed. ``state``: the state after the refusal when it is known."""

    def __init__(self, message, kind="unavailable", reason=None, hint=None, state=None):
        super().__init__(message)
        self.kind, self.reason, self.hint, self.state = kind, reason, hint, state


class VerticalValueError(VerticalError, ValueError):
    """The value is not allowed (nothing was sent to the scope)"""

    def __init__(self, message, hint=None, allowed=None):
        super().__init__(message, "value_not_allowed", None, hint)
        self.allowed = allowed


def reason_error(code, state=None, extra=""):
    kind, text = _REASONS.get(code, ("unavailable", f"front end refused, code {code}"))
    return VerticalError(f"{text}{extra}", kind, code, state=state)


def _ch(channel):
    if isinstance(channel, str) and channel.lower().startswith("ch"):
        channel = channel[2:]
    try:
        c = int(channel)
    except (TypeError, ValueError):
        c = 0
    if c not in (1, 2):
        raise VerticalValueError(f"channel must be 1 or 2, got {channel!r}", "channels are called 1 and 2")
    return c


def shown_vdiv_values(probe=10):
    """The V/div values the scope can show for a probe factor: the eleven ranges x probe"""
    return [round(v * probe, 9) for v in RANGES_INPUT_V]


def range_for(vdiv, probe):
    """Range index for a V/div as shown (input range x probe factor) or raise VerticalValueError"""
    try:
        v = float(vdiv)
    except (TypeError, ValueError):
        raise VerticalValueError(f"vdiv must be a number of volts per division, got {vdiv!r}") from None
    allowed = shown_vdiv_values(probe)
    for i, a in enumerate(allowed):
        if abs(v - a) <= 0.01 * a:
            return i
    raise VerticalValueError(f"vdiv {v:g} V/div is not a range of the scope (probe {probe}x)",
                             "the ranges follow 1-2-5: " + ", ".join(f"{a:g}" for a in allowed) + " V/div", allowed)


def relay_cost(param, cur, target):
    """Relay-bit changes a change costs (what the firmware counts against its 40 per 10 minutes)"""
    if param == "range":
        return 1 if (cur >= DIVIDER_FROM) != (target >= DIVIDER_FROM) else 0
    if param == "coupling":
        return abs(COUPLINGS.index(cur) - COUPLINGS.index(target))
    if param == "bw_limit":
        return 0 if bool(cur) == bool(target) else 1
    return 0


def parse_status(p):
    """vertical fields of a STATUS payload (0x71)"""
    if p is None or len(p) < 301:
        raise VerticalError(f"device service too old: STATUS has no vertical block (length {len(p or b'')})", "unavailable")
    chans = []
    for i in range(2):
        b = p[272 + 12 * i:284 + 12 * i]
        chans.append({"vb": b[0], "couple": b[1], "bw": b[2], "probe_i": b[3], "inv": b[4], "on": b[5],
                      "pos": struct.unpack("<h", b[6:8])[0], "uv": struct.unpack("<I", b[8:12])[0]})
    return {"menu_page": struct.unpack("<b", p[81:82])[0], "channels": chans, "live": bool(p[296]), "armed": bool(p[297]),
            "relay_used": p[298], "relay_wait_s": struct.unpack("<H", p[299:301])[0]}


def raw_zero(position_counts, vdiv_nominal_v, vdiv_v):
    """The raw ADC count that is 0 V.  The position is given in calibrated counts (25 = one division of the screen); a raw count is worth
    vdiv_v / 25, so the zero line sits at position x nominal / calibrated, rounded like the firmware does (away from zero)."""
    if not vdiv_v or not vdiv_nominal_v:
        return float(position_counts)
    n = abs(position_counts) * vdiv_nominal_v / vdiv_v
    return float(int(n + 0.5)) * (1.0 if position_counts >= 0 else -1.0)


class VerticalMixin:
    """Methods of Scope for the vertical front end (state in ``_v*`` attributes, set up by ``_vinit``)"""

    def _vinit(self, vdiv_manual):
        self.vdiv_manual = bool(vdiv_manual)        # the user gave V/div: used only while the range of the scope cannot be read
        self.vdiv_source = "software"               # 'device' once the real range was read
        self.vdiv_note = "V/div is the software value (1.0 unless set): the front end was not read yet"
        self.probe_known = None                     # probe factors read from the device (tuple) or None
        self.vzero = (0.0, 0.0)                     # the count that is 0 V per channel (vertical position), read from the scope
        self.vertical_max_age_s = 1.0               # a cached vertical state is refreshed when older than this (clock of the scope)
        self.vertical_change_limit = None           # at most this many hardware changes through this object (None = no limit)
        self.vertical_changes = 0                   # hardware changes made through set_vertical / autorange (restore is not counted)
        self.vertical_log = []                      # every change: time, channel, parameter, from, to
        self.vertical_restore_error = None
        self._vgen = 0
        self._vstate = None
        self._vstate_t = None
        self._vgone_until = None

    def _vread_raw(self):
        st = parse_status(self.transport.status_payload())
        gate = {"fault": None}
        try:
            r = self.transport.afe_request(bytes([0]))
            if r and len(r) >= 3:
                gate = {"fault": bool(r[2])}
        except Exception:                                   # an older firmware without op 0: the gate is unknown
            pass
        return st, gate

    def _vbuild(self, st, gate):
        live, armed = st["live"], st["armed"]
        fault = bool(gate["fault"])
        reason, writable = None, True
        if fault:
            reason, writable = "locked after a hardware rule was hit: restart otd (channel locked)", False
        elif not live:
            reason, writable = "gate closed: the analog stage is controlled only on a scope started with -K (the default boot leaves it locked)", False
        elif not armed:
            reason, writable = "not armed: the cold start of the front end has not completed", False
        used, wait = st["relay_used"], st["relay_wait_s"]
        known = bool(live or armed)
        chans = {}
        for i, c in enumerate(st["channels"]):
            probe = PROBE_X[c["probe_i"]] if c["probe_i"] < 3 else 1
            vb = c["vb"] if c["vb"] <= 10 else 10
            chans[f"ch{i + 1}"] = {
                "channel": i + 1, "range_index": vb, "input_vdiv_v": RANGES_INPUT_V[vb], "probe": probe, "vdiv_v": c["uv"] * 25e-6,
                "vdiv_nominal_v": RANGES_INPUT_V[vb] * probe, "volts_per_count": c["uv"] * 1e-6,
                "coupling": COUPLINGS[c["couple"]] if c["couple"] < 3 else "dc", "bw_limit": bool(c["bw"]), "position_counts": c["pos"],
                "position_div": c["pos"] / _tb.COUNTS_PER_DIV, "position_limit_counts": VPOS_LIMIT[vb], "enabled": bool(c["on"]),
                "invert": bool(c["inv"]), "range_known": known}
        return {"available": True, "channels": chans,
                "gate": {"writable": writable, "live": live, "armed": armed, "fault": fault,
                         "reason": reason,
                         "mode": "live (scope started with -K: cold start of the front end done)" if live
                         else "locked (default boot: the analog stage is not written)"},
                "relay": {"changes_in_window": used, "limit": RELAY_LIMIT, "remaining": max(0, RELAY_LIMIT - used), "window_s": RELAY_WINDOW_S,
                          "wait_s": wait},
                "menu_page": st["menu_page"],
                "session": {"changes_made": self.vertical_changes, "change_limit": self.vertical_change_limit},
                "range_known": known,
                "units": {"input_vdiv_v": "V per division at the instrument input", "vdiv_v": "V per division as shown on the scope (input range x probe, incl. calibration)",
                          "volts_per_count": "V per ADC count", "position_counts": "calibrated counts, 25 per division, + up", "position_div": "divisions",
                          "wait_s": "s until the next relay change is allowed (0 = now)"}}

    def _vsync(self, st, gate):
        """take over the real range and probe factors for the volt conversion (unless the user fixed vdiv)"""
        s = self._vbuild(st, gate)
        self._vstate, self._vstate_t = s, self.clock()
        ch = [s["channels"][f"ch{i}"] for i in (1, 2)]
        self.vzero = tuple(raw_zero(c["position_counts"], c["vdiv_nominal_v"] if s["range_known"] else 0, c["vdiv_v"] if s["range_known"] else 0) for c in ch)
        self.probe_known = tuple(float(s["channels"][f"ch{i}"]["probe"]) for i in (1, 2))
        if s["range_known"]:
            self.vdiv = tuple(float(s["channels"][f"ch{i}"]["vdiv_v"]) for i in (1, 2))
            self.vdiv_source = "device"
            self.vdiv_note = "V/div and probe factor read from the scope" + (" (a vdiv given by the user is only a fallback and is not used)" if self.vdiv_manual else "")
        else:
            self.vdiv_source = "software"
            self.vdiv_note = (("V/div given by the user" if self.vdiv_manual else "default V/div") + " (" + "/".join(f"{v:g}" for v in self.vdiv)
                              + " V): the range of the scope is not readable (front end not armed or gate closed); the probe factor set on the scope is "
                              + f"{self.probe_known[0]:g}x / {self.probe_known[1]:g}x (not included in this value)")
        return s

    def vertical_refresh(self, force=False):
        """Read the vertical state of the scope (cached for ``vertical_max_age_s``) and take over V/div and probe. Never raises: -> state dict or None"""
        now = self.clock()
        if not force and self._vstate is not None and self._vstate_t is not None and abs(now - self._vstate_t) < self.vertical_max_age_s:
            return self._vstate
        if not force and self._vgone_until is not None and now < self._vgone_until:
            return None
        try:
            s = self._vsync(*self._vread_raw())
            self._vgone_until = None
            return s
        except Exception as exc:
            self._vgone_until = now + 30.0
            self._vstate = None
            self.probe_known = None
            if not self.vdiv_manual:
                self.vdiv_source = "software"
            self.vdiv_note = f"device state not readable ({type(exc).__name__}): probe factor unknown, assuming 1x; V/div is the software value"
            return None

    def vdiv_info(self):
        """The scale used for volts: V/div per channel as shown, probe factors, where they come from"""
        return {"vdiv_v": list(self.vdiv), "probe": list(self.probe_known) if self.probe_known else None, "source": self.vdiv_source, "note": self.vdiv_note}

    def vertical_state(self, refresh=True):
        """Read only: range, coupling, bandwidth limit, position, channel on / off, probe and invert of both channels, the relay count and the rest of the
        quota, and whether the gate is open. Does not change anything on the scope."""
        s = self.vertical_refresh(force=refresh) if refresh else (self._vstate or self.vertical_refresh(force=True))
        if s is None:
            raise VerticalError("the vertical state is not available: " + self.vdiv_note, "unavailable",
                                hint="the scope service does not answer STATUS / AFE (old firmware, no connection) or the simulator has the front end 'off'")
        out = dict(s)
        out["session"] = {"changes_made": self.vertical_changes, "change_limit": self.vertical_change_limit}
        return out

    def _vwritable(self, s):
        g = s["gate"]
        if not g["writable"]:
            r = g["reason"] or ""
            kind = "channel_locked" if g["fault"] else ("not_armed" if "not armed" in r else "gate_closed")
            raise VerticalError(r, kind, state=s)

    def _vquota(self, s, need, max_relay=None):
        if need <= 0:
            return
        rem = s["relay"]["remaining"]
        if max_relay is not None and need > max_relay:
            raise VerticalValueError(f"this change needs {need} relay changes, more than max_relay_changes={max_relay}", "raise max_relay_changes or choose another value")
        if need > rem:
            w = s["relay"]["wait_s"]
            raise VerticalError(f"relay limit: this change needs {need} relay change(s), the quota has {rem} of {RELAY_LIMIT} left in the window of 10 minutes"
                                + (f"; the next relay change is possible in {w} s" if w else ""), "relay_limit", 17, state=s)

    def _vop(self, payload, s=None):
        r = self.transport.afe_request(bytes(payload))
        if not r:
            raise VerticalError("the scope did not answer the front-end command", "unavailable")
        if r[0]:
            raise reason_error(r[0], s)
        return r

    def _vmenu(self, ch, entry, presses):
        """press entry `entry` (2 probe, 3 invert, 4 channel on / off) of the channel page `presses` times, through the keys of the panel"""
        st = parse_status(self.transport.status_payload())
        if st["menu_page"] != -1:
            raise VerticalError("a menu is open on the scope: close it first (the keys of the panel are used for this setting)", "menu_busy")
        key_menu = [k for k, c in KEY_CH_MENU.items() if c == ch - 1][0]
        try:
            if self.transport.key_request(key_menu):
                raise VerticalError("the scope refused the menu key", "unavailable")
            if parse_status(self.transport.status_payload())["menu_page"] != PAGE_CH[ch - 1]:
                raise VerticalError("the channel page did not open", "unavailable")
            for _ in range(presses):
                if self.transport.key_request(KEY_FN[entry]):
                    raise VerticalError("the scope refused the entry key", "unavailable")
        finally:
            if parse_status(self.transport.status_payload())["menu_page"] == PAGE_CH[ch - 1]:
                self.transport.key_request(key_menu)

    def _vapply(self, ch, param, target, s, allow_sensitive=False):
        """write one parameter of one channel (target already validated and in the internal form); -> number of firmware calls"""
        c = ch - 1
        cur = s["channels"][f"ch{ch}"]
        if param == "range":
            vb, calls = cur["range_index"], 0
            while vb != target:
                nxt = vb + (1 if target > vb else -1)
                self._vop([5, c, nxt, 1 if allow_sensitive else 0], s)
                self.transport.sleep(STEP_GAP_S)
                vb, calls = nxt, calls + 1
            return calls
        if param == "coupling":
            self._vop([6, c, COUPLINGS.index(target)], s)
        elif param == "bw_limit":
            self._vop([7, c, 1 if target else 0], s)
        elif param == "position":
            self._vop([8, c, *struct.pack("<h", int(target))], s)
        elif param == "probe":
            self._vmenu(ch, 2, (PROBE_X.index(target) - PROBE_X.index(int(cur["probe"]))) % 3)
        elif param == "invert":
            self._vmenu(ch, 3, 1)
        elif param == "enabled":
            self._vmenu(ch, 4, 1)
        return 1

    def _vcurrent(self, ch, param, cur):
        return {"range": cur["range_index"], "coupling": cur["coupling"], "bw_limit": cur["bw_limit"], "position": cur["position_counts"], "probe": int(cur["probe"]),
                "invert": cur["invert"], "enabled": cur["enabled"]}[param]

    def _vcheck(self, ch, param, target, s_after):
        cur = s_after["channels"][f"ch{ch}"]
        got = self._vcurrent(ch, param, cur)
        if got != target:
            raise VerticalError(f"verification failed: CH{ch} {param} is {got!r}, expected {target!r}", "verify_failed", state=s_after)

    def _vsoftware(self, param):
        return param in ("probe", "invert", "enabled")

    def _vchange(self, ch, param, target, s, allow_sensitive=False, max_relay=None, settle_s=SETTLE_S, count=True, check_limit=True):
        """one validated change: gate, quota, write, wait, verify, log -> state with 'change'"""
        cur = s["channels"][f"ch{ch}"]
        old = self._vcurrent(ch, param, cur)
        if old == target:
            out = dict(s)
            out["change"] = {"param": param, "channel": ch, "changed": False, "from": old, "to": target, "relay_changes": 0, "note": "already set"}
            return out
        if self._vsoftware(param):
            if s["menu_page"] != -1:
                raise VerticalError("a menu is open on the scope: close it first", "menu_busy", state=s)
        else:
            self._vwritable(s)
            if param == "range" and target < SENSITIVE_BELOW and not allow_sensitive:
                raise VerticalError(f"{RANGES_INPUT_V[target] * 1e3:g} mV/div at the input is a sensitive range: it needs allow_sensitive", "sensitive_range", 15, state=s)
        if check_limit and self.vertical_change_limit is not None and self.vertical_changes >= self.vertical_change_limit:
            raise VerticalError(f"the limit of {self.vertical_change_limit} vertical changes per session is reached", "session_limit", state=s,
                                hint="a human raises the limit when the server is started (--max-vertical-changes)")
        need = relay_cost("range" if param == "range" else param, old, target) if param in ("range", "coupling", "bw_limit") else 0
        self._vquota(s, need, max_relay)
        used0 = s["relay"]["changes_in_window"]
        t0 = self.clock()
        try:
            calls = self._vapply(ch, param, target, s, allow_sensitive)
        except VerticalError as e:
            try:
                e.state = self.vertical_refresh(force=True)
            except Exception:
                pass
            self._vgen += 1
            raise
        if not self._vsoftware(param):
            self.transport.sleep(settle_s)
        after = self.vertical_refresh(force=True)
        for _ in range(10):                                  # the display logic of otd adopts a change within about 20 ms: read back until it shows
            if after is None or self._vcurrent(ch, param, after["channels"][f"ch{ch}"]) == target:
                break
            self.transport.sleep(0.05)
            after = self.vertical_refresh(force=True)
        if after is None:
            raise VerticalError("the state cannot be read back after the change", "verify_failed")
        self._vgen += 1
        self._vcheck(ch, param, target, after)
        if count:
            self.vertical_changes += 1
        entry = {"time_s": t0, "channel": ch, "param": param, "from": old, "to": target, "firmware_calls": calls,
                 "relay_changes": after["relay"]["changes_in_window"] - used0}
        self.vertical_log.append(entry)
        out = dict(after)
        out["session"] = {"changes_made": self.vertical_changes, "change_limit": self.vertical_change_limit}
        out["change"] = {"param": param, "channel": ch, "changed": True, "from": old, "to": target, "relay_changes": entry["relay_changes"], "firmware_calls": calls}
        return out

    def set_vertical(self, channel, vdiv=None, coupling=None, bw_limit=None, position=None, enabled=None, probe=None, invert=None, *,
                     position_counts=None, allow_sensitive=False, max_relay_changes=None, settle_s=SETTLE_S):
        """Change ONE setting of one channel through the guarded paths of the firmware, wait for the relays, read the state back and return it.

        vdiv: volts per division as shown on the scope (input range x probe factor): 1-2-5 values, e.g. 0.5 with a 10x probe is the 50 mV range.
        coupling 'dc' | 'ac' | 'gnd'; bw_limit True (20 MHz) / False; position in divisions (+ up, at most +-4) or position_counts (25 per division);
        enabled True / False (software: show the trace); probe 1 | 10 | 100 (what the scope assumes your probe is: scales volts); invert True / False.
        Exactly one of them per call. allow_sensitive: ranges below 20 mV/div at the input. max_relay_changes: refuse when the change needs more.
        Raises VerticalError (kind gate_closed, not_armed, channel_locked, relay_limit, sensitive_range, session_limit, menu_busy ...) or VerticalValueError
        (value not allowed; nothing was sent). The returned dict is vertical_state() plus ``change``."""
        ch = _ch(channel)
        given = {k: v for k, v in (("vdiv", vdiv), ("coupling", coupling), ("bw_limit", bw_limit), ("position", position), ("position_counts", position_counts),
                                   ("enabled", enabled), ("probe", probe), ("invert", invert)) if v is not None}
        if len(given) != 1:
            raise VerticalValueError(f"exactly one change per call, got {sorted(given) or 'none'}", "call set_vertical once per setting; restore_vertical goes back to a snapshot")
        s = self.vertical_state()
        cur = s["channels"][f"ch{ch}"]
        (k, v), = given.items()
        if k == "vdiv":
            param, target = "range", range_for(v, int(cur["probe"]))
        elif k == "coupling":
            if not isinstance(v, str) or v.lower() not in COUPLINGS:
                raise VerticalValueError(f"coupling must be one of {list(COUPLINGS)}, got {v!r}")
            param, target = "coupling", v.lower()
        elif k in ("bw_limit", "enabled", "invert"):
            if not isinstance(v, (bool, np.bool_)):
                raise VerticalValueError(f"{k} must be true or false, got {v!r}")
            param, target = k, bool(v)
        elif k in ("position", "position_counts"):
            try:
                n = int(round(float(v) * (_tb.COUNTS_PER_DIV if k == "position" else 1)))
            except (TypeError, ValueError):
                raise VerticalValueError(f"{k} must be a number") from None
            lim = min(POSITION_MAX_COUNTS, VPOS_LIMIT[cur["range_index"]])
            if abs(n) > lim:
                raise VerticalValueError(f"position {n / _tb.COUNTS_PER_DIV:g} div is outside +-{lim / _tb.COUNTS_PER_DIV:g} div (the visible grid) at this range",
                                         f"allowed: -{lim / _tb.COUNTS_PER_DIV:g} .. +{lim / _tb.COUNTS_PER_DIV:g} div ({lim} counts)")
            param, target = "position", n
        else:                                                   # probe
            if v not in PROBE_X:
                raise VerticalValueError(f"probe must be one of {list(PROBE_X)}, got {v!r}")
            param, target = "probe", int(v)
        return self._vchange(ch, param, target, s, allow_sensitive, max_relay_changes, settle_s)

    def vertical_snapshot(self):
        """The vertical settings of both channels as a plain dict (for ``restore_vertical``)"""
        s = self.vertical_state()
        return {"version": 1, "time_s": self.clock(), "range_known": s["range_known"],
                "channels": {k: {"range_index": c["range_index"], "vdiv_v": c["vdiv_v"], "probe": c["probe"], "coupling": c["coupling"], "bw_limit": c["bw_limit"],
                                 "position_counts": c["position_counts"], "enabled": c["enabled"], "invert": c["invert"]}
                             for k, c in s["channels"].items()}}

    _RESTORE_ORDER = ("probe", "invert", "enabled", "range", "bw_limit", "coupling", "position")

    def _vplan(self, snap, s):
        plan = []
        for ch in (1, 2):
            want = snap["channels"][f"ch{ch}"]
            cur = s["channels"][f"ch{ch}"]
            tg = {"probe": int(want["probe"]), "invert": bool(want["invert"]), "enabled": bool(want["enabled"]), "range": int(want["range_index"]),
                  "bw_limit": bool(want["bw_limit"]), "coupling": want["coupling"], "position": int(want["position_counts"])}
            for p in self._RESTORE_ORDER:
                if self._vcurrent(ch, p, cur) != tg[p]:
                    plan.append((ch, p, tg[p]))
        plan.sort(key=lambda t: self._RESTORE_ORDER.index(t[1]))
        return plan

    def restore_vertical(self, snapshot, settle_s=SETTLE_S):
        """Bring the front end back to a snapshot: one change at a time (software settings, range, bandwidth, coupling, position). Checks the relay quota
        for ALL changes first and changes nothing when it would not suffice. Not counted against the session limit. -> {'restored': [...], 'state': ...}"""
        if not isinstance(snapshot, dict) or snapshot.get("version") != 1 or "channels" not in snapshot:
            raise VerticalValueError("not a snapshot of vertical_snapshot()")
        s = self.vertical_state()
        plan = self._vplan(snapshot, s)
        if not plan:
            return {"restored": [], "changed": False, "state": s}
        hw = [p for p in plan if not self._vsoftware(p[1])]
        if hw:
            self._vwritable(s)
        need = 0
        cur = {ch: dict(s["channels"][f"ch{ch}"]) for ch in (1, 2)}
        for ch, p, t in plan:
            if p in ("range", "coupling", "bw_limit"):
                old = cur[ch]["range_index"] if p == "range" else cur[ch][p]
                need += relay_cost(p, old, t)
        self._vquota(s, need)
        done = []
        for ch, p, t in plan:
            s = self._vchange(ch, p, t, self.vertical_state(), allow_sensitive=True, settle_s=settle_s, count=False, check_limit=False)
            if s["change"]["changed"]:
                done.append(s["change"])
        return {"restored": done, "changed": bool(done), "state": self.vertical_state()}

    @contextlib.contextmanager
    def vertical_scope(self):
        """``with scope.vertical_scope():`` restores the vertical settings at the end, also after an exception (an error of the restore itself is raised
        only when the block was left normally; it is kept in ``vertical_restore_error``)."""
        snap = self.vertical_snapshot()
        ok = False
        self.vertical_restore_error = None
        try:
            yield snap
            ok = True
        finally:
            try:
                self.restore_vertical(snap)
            except Exception as exc:
                self.vertical_restore_error = exc
                if ok:
                    raise
                warnings.warn(f"vertical settings could not be restored: {exc}", RuntimeWarning, stacklevel=2)

    def _vmeasure(self, ch, records, discard):
        for _ in range(discard):
            self.grab(raw=True)
        pp, peak, clipped, frac = [], [], False, 0.0
        for _ in range(records):
            r = self.grab(raw=True)
            raw = r.channel(ch)
            from .measure import despike
            x = despike(raw)
            lo, hi = float(np.percentile(x, 0.2)), float(np.percentile(x, 99.8))
            pp.append(hi - lo)
            peak.append(max(abs(lo), abs(hi)))
            n_lim = int(np.sum((raw <= -127) | (raw >= 127)))
            frac = max(frac, n_lim / len(raw))
            clipped = clipped or n_lim >= 3
        return {"vpp_counts": float(np.mean(pp)), "peak_counts": float(np.max(peak)), "clipped": clipped, "clip_fraction": frac}

    def autorange(self, channel=1, max_changes=4, fill=(0.6, 0.8), records=2, allow_sensitive=False, use_last=True, max_relay_changes=None,
                  settle_s=SETTLE_S):
        """Choose V/div so that the signal fills 60 .. 80 % of the grid height without clipping.

        Measures the current record (the last record of this object when it was taken with the present settings, else fresh ones), predicts the peak to peak
        and the peak at every range from the gain ratios, and changes the range at most ``max_changes`` times (default 4; each change walks the ranges one
        step at a time, the relay of the divider counts against the firmware's quota). A clipped record steps one or two ranges up, a record below the
        small-signal limit (8 counts peak to peak) steps up the sensitivity at most twice and then reports ``no_signal``. Stops cleanly at the relay limit, the
        session limit and at the end of the usable ranges. Coupling, position, probe and the trigger are not touched.
        -> {'status', 'converged', 'changes', 'steps': [protocol], 'state', ...}; status: converged, best_available, no_signal, overdriven, max_changes,
        relay_limit, session_limit, no_record, refused."""
        ch = _ch(channel)
        lo_f, hi_f = float(fill[0]), float(fill[1])
        if not 0.1 <= lo_f < hi_f <= 0.95:
            raise VerticalValueError("fill must be (low, high) fractions of the grid height, 0.1 .. 0.95")
        if not isinstance(max_changes, int) or not 0 <= max_changes <= 10:
            raise VerticalValueError("max_changes must be an integer 0 .. 10")
        s = self.vertical_state()
        vb_min = 0 if allow_sensitive else SENSITIVE_BELOW
        steps, changes, small_ups = [], 0, 0
        relay0 = s["relay"]["changes_in_window"]
        status, message = None, ""

        def result(status, message):
            st = self.vertical_state()
            c = st["channels"][f"ch{ch}"]
            last = next((x for x in reversed(steps) if "vpp_counts" in x), None)
            return {"channel": ch, "status": status, "converged": status == "converged", "message": message, "changes": changes,
                    "relay_changes": st["relay"]["changes_in_window"] - relay0, "relay_remaining": st["relay"]["remaining"],
                    "vdiv_v": c["vdiv_v"], "range_index": c["range_index"], "fill_pct": last["fill_pct"] if last else None,
                    "steps": steps, "state": st, "units": {"vpp_counts": "ADC counts, 25 per division", "fill_pct": "% of the grid height (8 divisions = 200 counts)",
                                                           "vdiv_v": "V per division as shown"}}

        if not s["gate"]["writable"] and max_changes:
            try:
                self._vwritable(s)
            except VerticalError as e:
                steps.append({"step": 1, "action": "refused", "kind": e.kind, "message": str(e)})
                return result("refused", str(e))
        measured = None
        first = True
        for it in range(max_changes + 1):
            cur = s["channels"][f"ch{ch}"]
            vb = cur["range_index"]
            last = self.last
            try:
                if (first and use_last and last is not None and last.info.get("vgen") == self._vgen and last.channel(ch) is not None
                        and abs(last.vdiv[ch - 1] - cur["vdiv_v"]) < 1e-9):
                    from .measure import despike
                    raw = last.channel(ch)
                    x = despike(raw)
                    lo, hi = float(np.percentile(x, 0.2)), float(np.percentile(x, 99.8))
                    nl = int(np.sum((raw <= -127) | (raw >= 127)))
                    measured = {"vpp_counts": hi - lo, "peak_counts": max(abs(lo), abs(hi)), "clipped": nl >= 3, "clip_fraction": nl / len(raw)}
                    src = "last record"
                else:
                    measured = self._vmeasure(ch, records, 0 if first else 1)
                    src = f"{records} new records"
            except Exception as exc:
                from .scope import AcquisitionTimeout
                if isinstance(exc, AcquisitionTimeout):
                    steps.append({"step": len(steps) + 1, "action": "measure", "range_index": vb, "message": str(exc)})
                    return result("no_record", f"no record: {exc}")
                raise
            first = False
            m = measured
            fill_pct = 100 * m["vpp_counts"] / GRID_COUNTS
            step = {"step": len(steps) + 1, "action": "measure", "source": src, "range_index": vb, "vdiv_v": cur["vdiv_v"], "vpp_counts": round(m["vpp_counts"], 1),
                    "peak_counts": round(m["peak_counts"], 1), "clipped": m["clipped"], "fill_pct": round(fill_pct, 1)}
            steps.append(step)
            nxt, why = self._autorange_choice(vb, m, vb_min, lo_f, hi_f, small_ups)
            step["decision"] = why["text"]
            if nxt is None:
                return result(why["status"], why["text"])
            if changes >= max_changes:
                return result("max_changes", f"stopped after {changes} changes (max_changes); the best next range would be index {nxt} ({RANGES_INPUT_V[nxt] * int(cur['probe']):g} V/div)")
            if why.get("small"):
                small_ups += 1
            target_vdiv = RANGES_INPUT_V[nxt] * int(cur["probe"])
            try:
                s = self._vchange(ch, "range", nxt, self.vertical_state(), allow_sensitive=allow_sensitive, max_relay=max_relay_changes, settle_s=settle_s)
            except VerticalError as e:
                steps.append({"step": len(steps) + 1, "action": "set_range", "to_range_index": nxt, "to_vdiv_v": target_vdiv, "refused": True, "kind": e.kind, "message": str(e)})
                st = {"relay_limit": "relay_limit", "session_limit": "session_limit"}.get(e.kind, "refused")
                return result(st, f"stopped without a further change: {e}")
            changes += 1
            steps.append({"step": len(steps) + 1, "action": "set_range", "from_range_index": vb, "to_range_index": nxt, "to_vdiv_v": target_vdiv,
                          "relay_changes": s["change"]["relay_changes"]})
        return result("max_changes", "max_changes reached")

    @staticmethod
    def _autorange_choice(vb, m, vb_min, lo_f, hi_f, small_ups):
        """(next range index or None, {'status', 'text', 'small'}) for a measurement at range vb"""
        pp, peak = m["vpp_counts"], m["peak_counts"]
        lo_c, hi_c = lo_f * GRID_COUNTS, hi_f * GRID_COUNTS
        limit = 120.0                                            # largest peak that is surely not clipped (ADC range +-127)
        if m["clipped"]:
            if vb >= 10:
                return None, {"status": "overdriven", "text": "clipped at the largest range (5 V/div at the input): the signal is too large for this input"}
            ups = 2 if m["clip_fraction"] > 0.05 else 1
            return min(10, vb + ups), {"status": "continue", "text": f"clipped ({m['clip_fraction'] * 100:.1f} % of the samples at the ADC limit): {ups} range(s) larger"}
        if pp < 8:
            if small_ups >= 2 or vb <= vb_min:
                return None, {"status": "no_signal", "text": "no signal above the noise floor (under 8 counts peak to peak) at the most sensitive allowed range"
                                                           if vb <= vb_min else "no signal above the noise floor after two steps of higher sensitivity"}
            return max(vb_min, vb - 2), {"status": "continue", "small": True, "text": "below the small-signal limit (8 counts): two ranges more sensitive"}
        if lo_c <= pp <= hi_c and peak <= limit:
            return None, {"status": "converged", "text": f"signal fills {100 * pp / GRID_COUNTS:.0f} % of the grid: done"}
        # the most sensitive range that still fits
        fits = [c for c in range(vb_min, 11) if pp * VDIV_UV[vb] / VDIV_UV[c] <= hi_c and peak * VDIV_UV[vb] / VDIV_UV[c] <= limit]
        if not fits:                                             # even the largest range does not fit: take the largest
            best = 10
        else:
            best = min(fits)
        if best == vb:
            return None, {"status": "best_available", "text": f"the present range is the best available: signal fills {100 * pp / GRID_COUNTS:.0f} % of the grid"
                                                              + (" (limited by the offset of the signal: peak " + f"{peak:.0f} counts)" if peak > limit * 0.9 else "")}
        pred = pp * VDIV_UV[vb] / VDIV_UV[best] / GRID_COUNTS
        return best, {"status": "continue", "text": f"signal fills {100 * pp / GRID_COUNTS:.0f} % of the grid: range {best} would fill about {100 * pred:.0f} %"}
