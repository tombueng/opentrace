"""Simulated analog front end of the scope: answers link commands 0x7c (AFE ops 0, 5 .. 10), 0x71 (STATUS, vertical block) and 0x72 (UI_KEY of the channel pages)
with the rules of ``target/otd/analog.c`` and ``vert.c``: gate, relay bit order, 100 ms between range changes of a channel, the three most sensitive ranges only
with ``allow``, relay rate limit of 40 changes per 10 minutes, position limits per range. Replies have the device's byte layout; time is simulated (``now_ms``).

Gate modes (the analog stage is controlled only on a scope started with -K):

    "live"    started with the cold start of the front end (option -K): everything works
    "closed"  normal start, the analog gate stays closed (default)
    "off"     old firmware without these commands (every request fails)
"""
from __future__ import annotations

import struct

VDIV_UV = (2000, 5000, 10000, 20000, 50000, 100000, 200000, 500000, 1000000, 2000000, 5000000)
PROBE_X = (1, 10, 100)
VPOS_LIMIT = (5000, 2000, 1000, 500, 1000, 500, 250, 2000, 1000, 500, 250)
RELAY_LIMIT = 40
RELAY_WINDOW_MS = 600_000
VB_GAP_MS = 100
REF_VB = 5                                    # a simulated source is defined as the signal at range 5 (100 mV/div), probe 10x
KEY_CH_MENU = {24: 0, 30: 1}                  # VT-CH1-MENU, VT-CH2-MENU (index in hantek.KEYS) -> channel
PAGE_CH = (18, 19)                            # PG_CH1, PG_CH2
STATUS_LEN = 301


class FrontEndOff(IOError):
    pass


class SimFrontEnd:
    def __init__(self, mode="closed", now_ms=lambda: 0.0, vb=(5, 5), relay_window_ms=RELAY_WINDOW_MS):
        if mode not in ("live", "closed", "off"):
            raise ValueError("frontend must be 'live', 'closed' or 'off'")
        self.mode = mode
        self.now_ms = now_ms
        self.live = mode == "live"
        self.armed = mode == "live"
        self.fault = False
        self.vb = list(vb)
        self.pos = [0, 0]
        self.couple = [0, 0]                        # 0 DC 1 AC 2 GND
        self.bw = [0, 0]
        self.probe = [1, 1]                         # index: 1x 10x 100x (10x is the default of otd)
        self.inv = [0, 0]
        self.on = [1, 1]
        self.menu_page = -1
        self.relay_t = []                           # time stamps (ms) of the counted relay changes
        self.vb_ms = [0, 0]
        self.writes = self.refused = self.last_reason = 0
        self.window_ms = relay_window_ms
        self.log = []                               # (what, ch, value) of every accepted write, oldest first

    def _now(self):
        return int(self.now_ms()) + 1

    def _gate_ok(self):
        if self.fault:
            return 4
        if not self.live:
            return 2
        return 0

    def relay_used(self):
        now = self._now()
        return sum(1 for t in self.relay_t[-RELAY_LIMIT:] if now - t < self.window_ms)

    def relay_wait_s(self):
        if len(self.relay_t) < RELAY_LIMIT:
            return 0
        age = self._now() - self.relay_t[-RELAY_LIMIT]
        return 0 if age >= self.window_ms else (self.window_ms - age + 999) // 1000

    def _relay(self):
        if self.relay_wait_s():
            return 17
        self.relay_t.append(self._now())
        return 0

    def _pre(self, ch):
        why = self._gate_ok()
        if why:
            return why
        if not self.armed:
            return 13
        return 18 if ch not in (0, 1) else 0

    def set_vb(self, ch, vb, allow):
        why = self._pre(ch)
        if why:
            return why
        if not 0 <= vb <= 10:
            return 18
        if vb < 3 and not allow:
            return 15
        now = self._now()
        if self.vb_ms[ch] and now - self.vb_ms[ch] < VB_GAP_MS:
            return 16
        old = self.vb[ch]
        if (old >= 7) != (vb >= 7):
            r = self._relay()
            if r:
                return r
        self.vb[ch] = vb
        self.vb_ms[ch] = now
        lim = VPOS_LIMIT[vb]
        self.pos[ch] = max(-lim, min(lim, self.pos[ch]))
        self.log.append(("vb", ch, vb))
        self.writes += 1
        return 0

    def set_couple(self, ch, mode):
        why = self._pre(ch)
        if why:
            return why
        if mode not in (0, 1, 2):
            return 18
        while self.couple[ch] != mode:                  # one step at a time through AC, one relay bit each
            cur = self.couple[ch]
            nxt = mode if cur == 1 else 1
            r = self._relay()
            if r:
                return r
            self.couple[ch] = nxt
            self.log.append(("couple", ch, nxt))
            self.writes += 1
        return 0

    def set_bw(self, ch, on):
        why = self._pre(ch)
        if why:
            return why
        if ch not in (0, 1):
            return 18
        if bool(self.bw[ch]) != bool(on):
            r = self._relay()
            if r:
                return r
        self.bw[ch] = 1 if on else 0
        self.log.append(("bw", ch, self.bw[ch]))
        self.writes += 1
        return 0

    def set_pos(self, ch, p):
        why = self._pre(ch)
        if why:
            return why
        if abs(p) > VPOS_LIMIT[self.vb[ch]]:
            return 18
        self.pos[ch] = p
        self.log.append(("pos", ch, p))
        self.writes += 1
        return 0

    def afe(self, payload):
        """0x7c request -> reply payload"""
        if self.mode == "off":
            raise FrontEndOff("command 0x7c: not supported by this firmware")
        p = bytes(payload)
        if not p:
            return b"\xff"
        op = p[0]
        a1 = p[1] if len(p) > 1 else 0
        a2 = p[2] if len(p) > 2 else 0
        a3 = p[3] if len(p) > 3 else 0
        if op == 0:
            w = (self.writes, self.refused, self.last_reason, 0, 0, 0, 0, 0, 0, 0)
            out = bytes([0, int(self.live), int(self.fault)]) + struct.pack("<HHB", w[0] & 0xFFFF, w[1] & 0xFFFF, w[2])
            return out + struct.pack("<7H", 0, 0, 0, 0, 0, 0, 0)
        if op == 9:
            return b""
        if op == 10:
            return (bytes([int(self.armed), *self.vb, *self.couple, *self.bw]) + struct.pack("<hh", *self.pos)
                    + struct.pack("<HH", self.relay_used(), len(self.log)))
        sv = struct.unpack("<h", p[2:4])[0] if len(p) > 3 else 0
        if op == 5:
            r = self.set_vb(a1, a2, a3)
        elif op == 6:
            r = self.set_couple(a1, a2)
        elif op == 7:
            r = self.set_bw(a1, a2)
        elif op == 8:
            r = self.set_pos(a1, sv)
        else:
            return b"\xff"
        if r:
            self.refused += 1
            self.last_reason = r
        return bytes([r])

    def status(self):
        """0x71 payload: only the fields this module owns are filled (menu page, vertical block, front end block); the rest is zero"""
        if self.mode == "off":
            raise FrontEndOff("command 0x71: not supported by this firmware")
        b = bytearray(STATUS_LEN)
        b[81] = self.menu_page & 0xFF
        for c in range(2):
            o = 272 + 12 * c
            b[o:o + 6] = bytes([self.vb[c], self.couple[c], self.bw[c], self.probe[c], self.inv[c], self.on[c]])
            struct.pack_into("<h", b, o + 6, self.pos[c])
            struct.pack_into("<I", b, o + 8, self.uv_per_count(c))
        b[296], b[297] = int(self.live), int(self.armed)
        b[298] = min(255, self.relay_used())
        struct.pack_into("<H", b, 299, min(65535, self.relay_wait_s()))
        return bytes(b)

    def uv_per_count(self, c):
        return (VDIV_UV[self.vb[c]] * PROBE_X[self.probe[c]] * 1024 + 12800) // 25600

    def key(self, idx):
        """0x72 UI_KEY: the channel menu keys and the entries 2 .. 4 (probe, invert, channel on / off) of an open channel page"""
        if self.mode == "off":
            raise FrontEndOff("command 0x72: not supported by this firmware")
        if idx in KEY_CH_MENU:
            pg = PAGE_CH[KEY_CH_MENU[idx]]
            self.menu_page = -1 if self.menu_page == pg else pg
        elif 0 <= idx <= 7 and self.menu_page in PAGE_CH:
            c = self.menu_page - PAGE_CH[0]
            if idx == 2:
                self.probe[c] = (self.probe[c] + 1) % 3
            elif idx == 3:
                self.inv[c] ^= 1
            elif idx == 4:
                self.on[c] ^= 1
        return 0

    def transform(self, c, x):
        """Samples of a source (defined at the reference range) as the front end shows them: gain of the range, coupling, invert, position"""
        import numpy as np
        x = np.asarray(x, dtype=float)
        if self.couple[c] == 2:
            x = np.zeros_like(x)
        else:
            x = x * (VDIV_UV[REF_VB] / VDIV_UV[self.vb[c]])
            if self.couple[c] == 1:
                x = x - x.mean()
        if self.inv[c]:
            x = -x
        return x + self.pos[c]
