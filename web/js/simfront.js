// Simulated analog front end of the scope: the rules of target/otd/analog.c and vert.c as the Python simulator (tools/opentrace/frontend_sim.py) models them.
// It answers what the web app may send (AFE ops 0, 5 .. 8 and the UI_KEY of the channel pages) with the same bytes as the device, so the real protocol code
// and the real vertical.js run against it. Pure (no DOM, no link); the clock is injected so tests can run a simulated time.
//
// Gate modes (the analog stage is controlled only on a scope started with -K; the simulator panel can switch the mode, for testing):
//   'open'     the scope was started with -K and the cold start is done: everything works ("live")
//   'closed'   default boot: the analog gate stays closed, refused as "gate closed"
//   'locked'   a hardware rule was hit earlier: every write is refused until otd is restarted

export const VDIV_UV = [2000, 5000, 10000, 20000, 50000, 100000, 200000, 500000, 1000000, 2000000, 5000000];     // microvolts per division at the input, range 0 .. 10
export const PROBE_X = [1, 10, 100];
export const VPOS_LIMIT = [5000, 2000, 1000, 500, 1000, 500, 250, 2000, 1000, 500, 250];
export const RELAY_LIMIT = 40, RELAY_WINDOW_MS = 600000, VB_GAP_MS = 100, DIVIDER_FROM = 7;
export const KEY_CH_MENU = { 24: 0, 30: 1 };           // VT-CH1-MENU, VT-CH2-MENU (index in hantek.KEYS) -> channel
export const PAGE_CH = [18, 19];
export const GATE_MODES = ['open', 'closed', 'locked'];

export class SimFront {
  constructor({ mode = 'open', now = () => performance.now(), vb = [5, 5], windowMs = RELAY_WINDOW_MS } = {}) {
    this.now = now; this.windowMs = windowMs;
    this.vb = [...vb]; this.pos = [0, 0]; this.couple = [0, 0]; this.bw = [0, 0];
    this.probe = [1, 1];                               // index into PROBE_X: 10x is the default of otd
    this.inv = [0, 0]; this.on = [1, 1]; this.menuPage = -1;
    this.relayT = []; this.vbMs = [0, 0];
    this.writes = 0; this.refused = 0; this.lastReason = 0; this.log = [];
    this.setMode(mode);
  }

  /** Simulator panel only: change the gate state (the web app has no such command). */
  setMode(mode) {
    if (!GATE_MODES.includes(mode)) throw new Error(`unknown gate mode ${mode}`);
    this.mode = mode;
    this.live = mode !== 'closed';
    this.armed = this.live;
    this.fault = mode === 'locked';
  }
  /** Simulator panel only: use up n of the relay quota (as if the knobs had been busy) or clear it. */
  fillRelays(n) { const t = this._now(); this.relayT = Array.from({ length: Math.max(0, n) }, (_, i) => t - i); }

  _now() { return Math.floor(this.now()) + 1; }
  _gateOk() { return this.fault ? 4 : !this.live ? 2 : 0; }
  relayUsed() { const t = this._now(); return this.relayT.slice(-RELAY_LIMIT).filter((x) => t - x < this.windowMs).length; }
  relayWaitS() {
    if (this.relayT.length < RELAY_LIMIT) return 0;
    const age = this._now() - this.relayT[this.relayT.length - RELAY_LIMIT];
    return age >= this.windowMs ? 0 : Math.floor((this.windowMs - age + 999) / 1000);
  }
  _relay() { if (this.relayWaitS()) return 17; this.relayT.push(this._now()); return 0; }
  _pre(ch) { const w = this._gateOk(); if (w) return w; if (!this.armed) return 13; return ch === 0 || ch === 1 ? 0 : 18; }

  setVb(ch, vb, allow) {
    const w = this._pre(ch); if (w) return w;
    if (vb < 0 || vb > 10) return 18;
    if (vb < 3 && !allow) return 15;
    const t = this._now();
    if (this.vbMs[ch] && t - this.vbMs[ch] < VB_GAP_MS) return 16;
    if ((this.vb[ch] >= DIVIDER_FROM) !== (vb >= DIVIDER_FROM)) { const r = this._relay(); if (r) return r; }
    this.vb[ch] = vb; this.vbMs[ch] = t;
    const lim = VPOS_LIMIT[vb]; this.pos[ch] = Math.max(-lim, Math.min(lim, this.pos[ch]));
    this.log.push(['vb', ch, vb]); this.writes++;
    return 0;
  }
  setCouple(ch, mode) {
    const w = this._pre(ch); if (w) return w;
    if (mode < 0 || mode > 2) return 18;
    while (this.couple[ch] !== mode) {                // one step at a time through AC, one relay bit each
      const nxt = this.couple[ch] === 1 ? mode : 1, r = this._relay();
      if (r) return r;
      this.couple[ch] = nxt; this.log.push(['couple', ch, nxt]); this.writes++;
    }
    return 0;
  }
  setBw(ch, on) {
    const w = this._pre(ch); if (w) return w;
    if (!!this.bw[ch] !== !!on) { const r = this._relay(); if (r) return r; }
    this.bw[ch] = on ? 1 : 0; this.log.push(['bw', ch, this.bw[ch]]); this.writes++;
    return 0;
  }
  setPos(ch, p) {
    const w = this._pre(ch); if (w) return w;
    if (Math.abs(p) > VPOS_LIMIT[this.vb[ch]]) return 18;
    this.pos[ch] = p; this.log.push(['pos', ch, p]); this.writes++;
    return 0;
  }

  /** 0x7c request -> reply payload (the commands the web app may send, op 10 state) */
  afe(p) {
    if (!p.length) return Uint8Array.of(0xff);
    const op = p[0], a1 = p[1] ?? 0, a2 = p[2] ?? 0, a3 = p[3] ?? 0;
    if (op === 0) {
      const b = new Uint8Array(22), v = new DataView(b.buffer);
      b[0] = 0; b[1] = this.live ? 1 : 0; b[2] = this.fault ? 1 : 0;
      v.setUint16(3, this.writes & 0xffff, true); v.setUint16(5, this.refused & 0xffff, true); b[7] = this.lastReason;
      v.setUint16(8, 0x7f00, true); v.setUint16(10, 0x8000, true);
      return b;
    }
    let r;
    if (op === 5) r = this.setVb(a1, a2, a3);
    else if (op === 6) r = this.setCouple(a1, a2);
    else if (op === 7) r = this.setBw(a1, a2);
    else if (op === 8) r = this.setPos(a1, ((p[2] | (p[3] << 8)) << 16) >> 16);
    else return Uint8Array.of(0xff);
    if (r) { this.refused++; this.lastReason = r; }
    return Uint8Array.of(r);
  }

  /** The vertical block (offset 272), the front end block (296) and the menu page (81) of STATUS, written into b / v */
  fillStatus(b, v) {
    b[81] = this.menuPage & 0xff;
    for (let c = 0; c < 2; c++) {
      const a = 272 + 12 * c;
      b[a] = this.vb[c]; b[a + 1] = this.couple[c]; b[a + 2] = this.bw[c]; b[a + 3] = this.probe[c]; b[a + 4] = this.inv[c]; b[a + 5] = this.on[c];
      v.setInt16(a + 6, this.pos[c], true); v.setUint32(a + 8, this.uvPerCount(c), true);
    }
    b[296] = this.live ? 1 : 0; b[297] = this.armed ? 1 : 0; b[298] = Math.min(255, this.relayUsed()); v.setUint16(299, Math.min(65535, this.relayWaitS()), true);
  }
  uvPerCount(c) { return Math.floor((VDIV_UV[this.vb[c]] * PROBE_X[this.probe[c]] * 1024 + 12800) / 25600); }

  /** 0x72 UI_KEY: the channel menu keys and the entries 2 .. 4 (probe, invert, channel on / off) of an open channel page */
  key(idx) {
    if (idx in KEY_CH_MENU) { const pg = PAGE_CH[KEY_CH_MENU[idx]]; this.menuPage = this.menuPage === pg ? -1 : pg; }
    else if (idx >= 0 && idx <= 7 && PAGE_CH.includes(this.menuPage)) {
      const c = this.menuPage - PAGE_CH[0];
      if (idx === 2) this.probe[c] = (this.probe[c] + 1) % 3;
      else if (idx === 3) this.inv[c] ^= 1;
      else if (idx === 4) this.on[c] ^= 1;
    }
    return 0;
  }

  /** Volts per ADC count at the input pins of channel c, before the probe: the range / 25 */
  inputVpc(c) { return VDIV_UV[this.vb[c]] * 1e-6 / 25; }

  /** Counts of channel c from samples in volts at the probe tip (physProbe = the attenuation of the probe that is really attached): gain of the range,
   *  coupling (AC takes the mean out, GND shows zero), invert, 20 MHz limit (one pole, period dtNs) and position. The ADC clipping is the caller's. */
  transform(c, volts, physProbe, dtNs) {
    const g = 1 / (this.inputVpc(c) * physProbe), n = volts.length, x = new Float64Array(n);
    if (this.couple[c] !== 2) {
      let mean = 0;
      if (this.couple[c] === 1) { for (let i = 0; i < n; i++) mean += volts[i]; mean /= n; }
      for (let i = 0; i < n; i++) x[i] = (volts[i] - mean) * g;
    }
    if (this.inv[c]) for (let i = 0; i < n; i++) x[i] = -x[i];
    if (this.bw[c]) { const a = dtNs / (dtNs + 1e9 / (2 * Math.PI * 20e6)); for (let i = 1; i < n; i++) x[i] = x[i - 1] + a * (x[i] - x[i - 1]); }
    for (let i = 0; i < n; i++) x[i] += this.pos[c];
    return x;
  }
}
