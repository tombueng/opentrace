"""Transports: how Scope talks to a device.

    Transport          abstract: write_regs / read_regs / acquire / shell
    OwndTransport      the real scope through tools/ownd_client.py + tools/tbtrig.py (needs pyusb and the device)
    SimTransport       a simulator that behaves like the hardware (register model, 4064-sample records,
                       noise +-2, rare single-sample spikes, trigger point at index 2022, dead time)

Both return acquisitions as ``(info, ch1, ch2)`` exactly like ``tbtrig.acquire``: ``info`` is a dict with
``ok`` (False on timeout), ``status`` (bit 6 set = a real trigger, clear = forced by auto trigger), ``count``,
``cnt``; ``ch1``/``ch2`` are int8 arrays of 4064 samples (None on timeout).
"""
from __future__ import annotations

import abc
import re
import struct
import time

import numpy as np

from . import _tb
from .frontend_sim import FrontEndOff, SimFrontEnd
from .horizontal import SimHorizontal
from .sources import Source, make_source

NSAMP = _tb.NSAMP
TRIG = _tb.TRIGGER_INDEX
POST = NSAMP - TRIG


class TransportError(IOError):
    pass


NOT_AUTHORIZED = "not authorized (pair first)"
TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{8,128}")


class ShellNotAuthorized(TransportError):
    """The device service refuses shell commands (0x11) until this PC is paired (a firmware that asks for a pairing at the scope)."""

    def __init__(self, detail=NOT_AUTHORIZED):
        super().__init__(
            "the scope refuses shell commands: " + NOT_AUTHORIZED + ". Pair this PC with the scope first: "
            "`opentrace pair` (with --device), then press the blinking MATH key at the scope. The token is kept in ~/.config/opentrace/tokens.json and sent automatically; "
            "--shell-token or the environment variable OPENTRACE_SHELL_TOKEN gives one explicitly (32 hex digits).")
        self.detail = detail


def check_shell_reply(text):
    """Raise ShellNotAuthorized when a shell reply is the refusal of the device service (the whole reply, not a file that mentions it)."""
    t = (text or "")
    if t.startswith("\x00\x01"):                       # the firmware's own form: 00 01 and the text (error code 1)
        t = t[2:]
    t = t.strip().lower()
    if len(t) < 200 and t.startswith(NOT_AUTHORIZED[:14]) and NOT_AUTHORIZED in t:
        raise ShellNotAuthorized(t)
    return text


def shell_payload(command, token=None):
    """The command line as it goes into link command 0x11.  With a token the line is preceded by a shell comment line ``#<token>``:
    a firmware that checks the token reads it, a firmware that does not know tokens ignores it and runs the command."""
    if not token:
        return command
    if not TOKEN_RE.fullmatch(token):
        raise TransportError("the shell token must be 8 to 128 characters of A-Z a-z 0-9 _ . -")
    return f"#{token}\n{command}"


class Transport(abc.ABC):
    name = "transport"
    shell_token = None              # optional pairing token sent with every shell command (shell_payload); None = none

    def read_file(self, path):
        """Link command 0x10: the content of a file on the device (bytes).  Only the real device has it."""
        raise TransportError(f"read_file: not supported by {self.name}")

    @abc.abstractmethod
    def write_regs(self, items):
        """items: list of (register, value) or ('sleep', units of 10 us).  Raises IOError if refused."""

    @abc.abstractmethod
    def read_regs(self, first, count):
        """-> list of 16-bit values"""

    @abc.abstractmethod
    def acquire(self, delay_us=0, timeout_ms=3000):
        """-> (info dict, ch1, ch2); ch1/ch2 None on timeout"""

    @abc.abstractmethod
    def shell(self, command):
        """Run a shell command on the device; -> output text"""

    def history_request(self, payload):
        """Link command 0x75 HISTORY: payload -> reply payload.  Only the device service has a history."""
        raise TransportError(f"history: not supported by {self.name}")

    def pair_request(self, cmd, payload, token=None):
        """PAIR (0x51) of the device service: payload -> reply payload; with a token the request goes inside an AUTH frame (0x52).  See opentrace/pairing.py."""
        raise TransportError(f"pairing: not supported by {self.name}")

    def device_request(self, cmd, payload):
        """Any link command of the device service (0x76 LOG, 0x77 CURSOR ...): payload -> reply payload."""
        raise TransportError(f"command 0x{cmd:02x}: not supported by {self.name}")

    def status_payload(self):
        """STATUS of the device service (0x71): the payload bytes"""
        return self.device_request(0x71, b"")

    def afe_request(self, payload):
        """AFE command 0x7c of the device service (the gated writer of the analog stage): payload -> reply payload"""
        return self.device_request(0x7C, bytes(payload))

    def key_request(self, key):
        """UI_KEY 0x72: the logic of a front panel key (index in hantek.KEYS) -> result byte"""
        r = self.device_request(0x72, struct.pack("<H", int(key)))
        return r[0] if r else 0xFF

    def screen(self, rle=True):
        """The screen as a picture (link command 0x66, Experimental): screen.Screen. The device and the host build compose it from the back buffer of ui.c, never from /dev/fb0."""
        from .screen import fetch
        return fetch(lambda payload: self.device_request(0x66, payload), rle=rle)

    def sleep(self, seconds):
        """wait (the simulator advances its clock instead of waiting)"""
        time.sleep(seconds)

    def info(self):
        return {"transport": self.name}

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class OwndTransport(Transport):
    """The real scope.  Needs ownd running on the device and pyusb on the host.  Nothing is opened until the
    first call (or ``open()``), so constructing one is safe on a machine without the scope."""
    name = "device"
    reflects_device = True              # STATUS carries the settings of the scope: opentrace.Scope reads them instead of assuming its own

    def __init__(self, dso=None):
        self.dso = dso
        self._mods = None

    def _load(self):
        if self._mods is None:
            try:
                import hantek
                import ownd_client
                import tbtrig
            except Exception as exc:                       # missing pyusb, tools/ not importable ...
                raise TransportError(f"cannot load the device libraries (tools/hantek.py needs pyusb): {exc}") from exc
            self._mods = (hantek, ownd_client, tbtrig)
        return self._mods

    def open(self):
        hantek, _, _ = self._load()
        if self.dso is None:
            try:
                self.dso = hantek.HantekDSO()
            except Exception as exc:
                raise TransportError(f"no scope found: {exc}") from exc
        return self

    def _dso(self):
        return self.dso if self.dso is not None else self.open().dso

    def write_regs(self, items):
        self._load()[2].write_regs(self._dso(), list(items))

    def read_regs(self, first, count):
        return self._load()[2].read_regs(self._dso(), first, count)

    def acquire(self, delay_us=0, timeout_ms=3000):
        return self._load()[2].acquire(self._dso(), delay_us=delay_us, timeout_ms=timeout_ms)

    def sync_config(self, tb, slope, auto, level, sens, trigger=None, holdoff=None):
        """Tell the device service (otd, CONFIG 0x70) what was written to the registers, so that its display and
        measurements use the right timebase. Silently skipped when the service does not know the command."""
        import struct
        _, oc, _ = self._load()
        lv = 0x7FFF if level is None else int(round(level))
        pl = struct.pack("<BBhHBB", int(tb), int(slope), lv, 0xFFFF if sens is None else int(sens), 1 if auto else 0, 0xFF)
        tr = trigger or {}                      # optional bytes after the sleep field: type, neg, when, time_ns
        pl += struct.pack("<IBBBI", 0xFFFFFFFF, int(tr.get("type", 0)), int(tr.get("neg", 0)),
                          ["=", "!=", ">", "<"].index(tr.get("when", ">")), int(tr.get("time_ns", 1000)))
        if holdoff is not None:                 # the hold-off the script chose (offset 37; the tail fields 19 .. 36 stay as they are)
            pl += b"\xff" * 18 + struct.pack("<I", int(holdoff))
        try:
            oc._request(self._dso(), 0x70, pl, retries=1, timeout=600)
        except Exception:
            pass

    def shell(self, command):
        oc = self._load()[1]
        try:
            out = oc.shell(self._dso(), shell_payload(command, self.shell_token))      # ownd_client sends the stored token when the scope asks for one
        except IOError as e:
            if getattr(e, "otd_refusal", False):
                raise ShellNotAuthorized(str(e)) from None
            raise
        return check_shell_reply(out)

    def pair_request(self, cmd, payload, token=None):
        try:
            return self._load()[1]._request(self._dso(), cmd, bytes(payload), retries=2, timeout=3000, token=token)
        except TransportError:
            raise
        except Exception as exc:
            raise TransportError(f"pairing: no answer from the device service ({exc})") from exc

    def read_file(self, path):
        dso = self._dso()
        oc = self._load()[1]
        try:
            return oc.read_file(dso, path) if hasattr(oc, "read_file") else dso.read_file(path)      # ownd_client sends the stored token when the scope asks for one
        except IOError as e:
            if getattr(e, "otd_refusal", False):
                raise ShellNotAuthorized(str(e)) from None
            raise

    def history_request(self, payload):
        try:
            return self._load()[1]._request(self._dso(), 0x75, bytes(payload), retries=2, timeout=3000)
        except TransportError:
            raise
        except Exception as exc:
            raise TransportError(f"history: no answer from the device service ({exc})") from exc

    def device_request(self, cmd, payload):
        try:
            return self._load()[1]._request(self._dso(), cmd, bytes(payload), retries=2, timeout=3000)
        except TransportError:
            raise
        except Exception as exc:
            raise TransportError(f"command 0x{cmd:02x}: no answer from the device service ({exc})") from exc

    def info(self):
        return {"transport": self.name, "connected": self.dso is not None}


ALLOWED_WRITE = [(0x00, 0x15), (0x18, 0x1b), (0x22, 0x23), (0x2b, 0x2e)]      # ownd whitelist
READ_REFUSED = {0, 1, 2, 3, 0x0e}                                              # reading consumes data on the device
CHUNK = 8192
SEARCH_BUDGET = 600_000                    # samples the simulator looks through for a trigger event
READ_MS = 2.1                              # FIFO read on the device, measured
AUTO_TIMEOUT_NS = 50e6


class _SimPairing:
    """The pairing protocol of the firmware (target/otd/pairing.c, docs/host_api.md section 11) as far as the library uses it, for tests and ``opentrace --sim pair``.
    mode: "allow" (the user presses the key at the second look), "deny", "timeout" (nobody presses) or "locked" (three refusals in a row)."""

    def __init__(self, mode="allow", devid=b"SIMPAIR\x00"):
        self.mode, self.devid = mode, devid
        self.nonce = self.label = self.token = None
        self.looks = 0
        self.clients = {}                        # token -> label

    def _reply(self, status, secs=0, tail=b""):
        return bytes([status]) + self.devid + struct.pack("<H", secs) + tail

    def request(self, cmd, payload, token):
        if cmd != 0x51 or not payload:
            return b""
        op, body = payload[0], payload[1:]
        if op == 0:
            if len(body) < 17 or len(body) > 16 + 24:
                return self._reply(9, 0, b"bad request (nonce 16 bytes, label 1..24 printable characters)")
            if self.mode == "locked":
                return self._reply(4, 300, b"locked out, try later")
            self.nonce, self.label, self.looks, self.token = bytes(body[:16]), body[16:].decode("latin-1"), 0, None
            return self._reply(1, 30, b"waiting for the key at the scope")
        if op == 1:
            if self.nonce is None or bytes(body[:16]) != self.nonce:
                return self._reply(10, 0, b"no such request")
            self.looks += 1
            if self.mode == "deny":
                return self._reply(2, 0, b"denied at the scope")
            if self.mode == "timeout":
                return self._reply(3, 0, b"timed out") if self.looks >= 2 else self._reply(1, 15, b"waiting for the key at the scope")
            if self.looks < 2:
                return self._reply(1, 20, b"waiting for the key at the scope")
            if self.token is None:
                self.token = bytes((i * 7 + len(self.clients) + 1) & 255 for i in range(16))
                self.clients[self.token] = self.label
            return self._reply(0, 0, self.token)
        if token is None or bytes(token) not in self.clients:
            return self._reply(11, 0, b"not authorized (pair first)")
        if op == 2:
            rows = b"".join(struct.pack("<IIBB", 1_800_000_000, 1_800_000_000, 1 if t == bytes(token) else 0, len(lb)) + lb.encode("latin-1") for t, lb in self.clients.items())
            return bytes([0, len(self.clients)]) + struct.pack("<I", 1_800_000_100) + rows
        if op == 3:
            del self.clients[bytes(token)]
            return b"\x00"
        return self._reply(9, 0, b"unknown PAIR operation")


class SimTransport(Transport):
    """Hardware simulator.  The scope's state lives in a register file written by ``write_regs`` (the same
    sequences ``tbtrig.configure`` sends), so Scope code runs unchanged against it.

    source / source2 : name or Source for CH1 (and CH2 if the source has no second channel of its own)
    seed             : random generator seed (records are reproducible)
    noise, spike_rate, spike_amp : front-end noise (sigma, counts), rate of single-sample outliers per sample
    sync             : framed sources: arm in the idle gap (like a start-of-frame trigger would see it)
    usb_ms           : simulated request/response cost per record (device: ~10 ms)
    frontend         : simulated analog front end (vertical): 'closed' (default: the gate is closed, the state can be read, nothing
                       can be written), 'live' (like a scope started without the original program: everything works) or 'off'
                       (a firmware without the commands); see opentrace/frontend_sim.py. relay_window_s: the window of the relay limit
    """
    name = "sim"
    pair_mode = "allow"                         # what the simulated scope does with a pairing question (see _SimPairing); set before the first pairing call

    def __init__(self, source="sine", source2=None, seed=1, noise=0.8, spike_rate=1 / 6000.0, spike_amp=35.0,
                 sync=True, usb_ms=10.0, frontend="closed", relay_window_s=600.0, **source_opts):
        self.source = make_source(source, **source_opts)
        self.source2 = make_source(source2) if source2 is not None else None
        self.rng = np.random.default_rng(seed)
        self.noise, self.spike_rate, self.spike_amp = noise, spike_rate, spike_amp
        self.sync, self.usb_ms = sync, usb_ms
        self.now_ns = 0.0
        self.regs = {r: 0 for r in range(0x50)}
        self.regs[0x02], self.regs[0x03] = 0, 0
        self.regs[0x18] = self.regs[0x1a] = _tb.level_to_dac(0)
        self.regs[0x2e] = 1
        self.writes = 0
        self.acquisitions = 0
        self.log = []
        self._pairing = None                    # the pairing of the firmware, simulated on first use (pair_mode)
        self.fe = SimFrontEnd(frontend, now_ms=lambda: self.now_ns * 1e-6, relay_window_ms=int(relay_window_s * 1000))
        self.hz = SimHorizontal(self)           # horizontal position, zoom and hold-off of the display (link 0x77 ops 5 .. 7, hold-off of 0x70)

    @property
    def dead_time_s(self):
        """Time between the end of one record and the next arm: FIFO read-out + request / response (the scope is blind meanwhile)."""
        return (READ_MS + self.usb_ms) * 1e-3

    def set_source(self, source=None, **opts):
        """Replace the source (name) and/or change options of the current one (e.g. freq=2e3)."""
        if source is not None:
            self.source = make_source(source, **opts)
        else:
            self.source.set(**opts)

    @staticmethod
    def _allowed(reg):
        return any(a <= reg <= b for a, b in ALLOWED_WRITE)

    def write_regs(self, items):
        for i, (reg, val) in enumerate(items):
            if reg == "sleep":
                self.now_ns += val * 10e3
                continue
            if not self._allowed(reg):
                raise IOError(f"ownd refuses write access: [1, record {i}] (register {reg:#04x})")
            self.regs[reg] = val & 0xFFFF
            self.writes += 1
        self.log.append(list(items))

    def read_regs(self, first, count):
        if any(r in READ_REFUSED for r in range(first, first + count)):
            raise IOError("ownd refuses read access (FIFO / key register)")
        return [self.regs.get(r, 0) for r in range(first, first + count)]

    @property
    def period_ns(self):
        return float((((self.regs[0x03] << 16) | self.regs[0x02]) + 1) * 10)

    @property
    def slope(self):
        return (self.regs[0x00] >> 3) & 1            # 0 rising, 1 falling

    @property
    def auto(self):
        return bool(self.regs[0x2e] & 1)

    @property
    def level(self):
        return _tb.dac_to_level(self.regs[0x18])

    def _render(self, t):
        a, b = self.source.render_all(t)
        if b is None and self.source2 is not None:
            b = self.source2.render_all(t)[0]
        if b is None:
            b = np.zeros(len(t))
        return self.fe.transform(0, a), self.fe.transform(1, b)

    def _find_trigger(self, t0, p, limit_ns):
        if self.regs[0x00] & 7 in (1, 4):
            return self._find_pulse(t0, p, limit_ns)
        return self._find_edge(t0, p, limit_ns)

    def _find_pulse(self, t0, p, limit_ns):
        """Pulse (reg 0x00 type 1) / overtime (type 4) trigger from the registers 0x00, 0x04..0x09: the pulse of the
        selected polarity that meets the condition ends at the returned sample (first sample of the new level);
        overtime: first sample T after the signal went to the selected level."""
        r = self.regs
        typ, neg, when = r[0x00] & 7, (r[0x00] >> 4) & 1, (r[0x00] >> 5) & 3
        T = r[0x04] | (r[0x05] << 16)
        lo, hi = r[0x08] | (r[0x09] << 16), r[0x06] | (r[0x07] << 16)
        target = not neg
        lvl = self.level
        max_j = int(min(SEARCH_BUDGET, limit_ns / p))

        def match(w):                            # w in ticks of 10 ns
            return (lo <= w <= hi, not lo <= w <= hi, w > T, w < T)[when]

        start, state, j0 = None, None, 0
        while j0 < max_j:
            t = t0 + (j0 + np.arange(CHUNK)) * p
            b = self.fe.transform(0, self.source.render_all(t)[0]) >= lvl
            if state is None:
                state, start = bool(b[0]), (j0 if typ == 4 else None)
            for k in np.nonzero(b[1:] != b[:-1])[0] + 1:
                jk = j0 + int(k)
                if typ == 4 and state == target and start is not None and (jk - start) * p >= T * 10:
                    return start + int(np.ceil(T * 10 / p))
                if typ == 1 and state == target and start is not None and match(int((jk - start) * p) // 10):
                    return jk
                state, start = bool(b[k]), jk
            if typ == 4 and state == target and start is not None and (j0 + CHUNK - 1 - start) * p >= T * 10:
                return start + int(np.ceil(T * 10 / p))
            j0 += CHUNK - 1
        return None

    def _find_edge(self, t0, p, limit_ns):
        """First sample index j >= 0 (relative to t0) at which CH1 crosses the level in the set direction."""
        lvl, rising = self.level, self.slope == 0
        max_j = int(min(SEARCH_BUDGET, limit_ns / p))
        j0 = -1
        while j0 < max_j:
            n = CHUNK
            t = t0 + (j0 + np.arange(n)) * p
            a = self.fe.transform(0, self.source.render_all(t)[0])
            x0, x1 = a[:-1], a[1:]
            hit = (x0 < lvl) & (x1 >= lvl) if rising else (x0 > lvl) & (x1 <= lvl)
            idx = np.nonzero(hit)[0]
            idx = idx[(j0 + idx + 1) >= 0]
            if len(idx):
                return int(j0 + idx[0] + 1)
            j0 += n - 1
        return None

    def acquire(self, delay_us=0, timeout_ms=3000):
        p = self.period_ns
        pre_ns = TRIG * p
        arm = self.source.arm_time(self.now_ns, self.rng, pre_ns, self.sync)
        t0 = arm + pre_ns                                # triggers are accepted after the pre-trigger fill
        limit = AUTO_TIMEOUT_NS if self.auto else timeout_ms * 1e6
        limit = max(limit, 2 * NSAMP * p) if self.auto else limit
        j = self._find_trigger(t0, p, limit)
        triggered = j is not None
        if not triggered:
            if not self.auto:
                self.now_ns = max(arm + timeout_ms * 1e6, self.now_ns) + self.usb_ms * 1e6
                return {"ok": False, "status": 0}, None, None
            j = 0
        trig_t = t0 + j * p
        t = trig_t + (np.arange(NSAMP) - TRIG) * p
        a, b = self._render(t)
        out = []
        for v in (a, b):
            v = v + self.rng.normal(0, self.noise, NSAMP)
            if self.spike_rate:
                m = self.rng.random(NSAMP) < self.spike_rate
                v[m] += self.rng.choice([-1, 1], m.sum()) * self.rng.uniform(0.6, 1.0, m.sum()) * self.spike_amp
            out.append(np.clip(np.rint(v), -127, 127).astype(np.int8))
        self._last_rec = (out[0], out[1])
        end = trig_t + POST * p
        self.now_ns = end + (READ_MS + self.usb_ms) * 1e6 + delay_us * 1e3
        self.acquisitions += 1
        info = {"ok": True, "status": 0x40 if triggered else 0x00, "count": NSAMP, "void": 0, "tdc": 0,
                "cnt": POST, "time_ns": end, "forced": not triggered}
        return info, out[0], out[1]

    def history_request(self, payload):
        raise TransportError("history: not supported by simulator")

    def screen(self, rle=True):
        """The Python simulator has no firmware screen: a plain picture (grid and the last record), enough to test the path. The host build of otd (target/otd) has the real one."""
        from .screen import Screen, render_sim, rle_encode, RAW_BYTES
        rec = getattr(self, "_last_rec", (None, None))
        px = render_sim(*rec)
        n = len(rle_encode(px)) if rle else RAW_BYTES
        return Screen(px, {"transfer_bytes": n, "requests": 1, "rle": bool(rle), "raw_bytes": RAW_BYTES, "simulated": True})

    def device_request(self, cmd, payload):
        p = bytes(payload)
        if cmd == 0x77 and p[:1] in (b"\x05", b"\x06", b"\x07"):
            return self.hz.horizontal(p)
        if cmd == 0x70:
            r = self.hz.config(p)
            if r is not None:
                return r
        raise TransportError(f"command 0x{cmd:02x}: not supported by simulator")

    def pair_request(self, cmd, payload, token=None):
        if self._pairing is None:
            self._pairing = _SimPairing(self.pair_mode)
        return self._pairing.request(cmd, bytes(payload), token)

    def _fe(self, fn, *a):
        try:
            return fn(*a)
        except FrontEndOff as e:
            raise TransportError(str(e)) from None

    def status_payload(self):
        from .horizontal import span_of, start_of    # (the horizontal block of STATUS, offset 301: position, zoom, window, first sample, hold-off)
        b = self._fe(self.fe.status)
        self.hz.follow_time_base()
        return (b + struct.pack("<hBHHI", self.hz.position, self.hz.zoom, span_of(self.hz.zoom), start_of(self.hz.position, self.hz.zoom), self.hz.holdoff)
                + struct.pack("<BBI", 0, 1, 0))                   # the device profile block at 312: state 0 (the simulator is no device, nothing to protect), reason 1 = simulator, no fingerprint

    def afe_request(self, payload):
        return self._fe(self.fe.afe, payload)

    def key_request(self, key):
        return self._fe(self.fe.key, int(key))

    def sleep(self, seconds):
        self.now_ns += seconds * 1e9

    def shell(self, command):
        cmd = command.strip()
        if cmd.startswith("echo "):
            return cmd[5:] + "\n"
        if cmd == "uname -a":
            return "Linux dso 3.x armv5tejl (simulated)\n"
        if cmd.startswith("md5sum") or cmd.startswith("cat "):
            return "sim: no files\n"
        return f"sim: command not available: {cmd}\n"

    def info(self):
        return {"transport": self.name, "source": self.source.describe(), "sample_period_ns": self.period_ns,
                "slope": "fall" if self.slope else "rise", "auto": self.auto, "level_counts": round(self.level, 2),
                "sim_time_s": self.now_ns * 1e-9, "acquisitions": self.acquisitions}
