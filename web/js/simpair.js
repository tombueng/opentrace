// The pairing gate of otd as the simulator and the install mock answer it (docs/host_api.md section 11; the C code is target/otd/pairing.c). DOM free.
// One class, used by js/sim.js (the simulated scope of the page) and by web/tests/install_mock.js (the installer's mock device), so that both lock the
// same commands, ask the same question and fail the same ways as the scope.
//
//   decision: what "the user at the scope" does when a question is on the screen
//     'allow' | 'deny'    press the blinking key / another key, after `decideAfterMs`
//     'timeout'           nobody presses anything (the question runs out after `askMs`)
//     'manual'            wait for press(true | false) (the simulator buttons of the page)
//   fault (fail closed, status of PAIR_REQUEST): null | 'storage' (7) | 'norandom' (8) | 'full' (6) | 'locked' (4) | 'busy' (5)
// Times are in milliseconds of `now()`; tests inject a fake clock and small limits.

import { HEAD_NORMAL } from './frame.js';

export const REFUSAL_TEXT = 'not authorized (pair first)';
const LOCKED = new Set([0x10, 0x11, 0x50, 0x7d, 0x7e]);
const enc = new TextEncoder();
const hex = (u8) => Array.from(u8, (b) => b.toString(16).padStart(2, '0')).join('');
const u32le = (n) => [n & 255, (n >>> 8) & 255, (n >>> 16) & 255, (n >>> 24) & 255];

export class SimPairing {
  constructor(opts = {}) {
    this.now = opts.now ?? (() => performance.now());
    this.decision = opts.decision ?? 'manual';
    this.decideAfterMs = opts.decideAfterMs ?? 1500;
    this.askMs = opts.askMs ?? 30000;            // the question stays up this long (30 s)
    this.gapMs = opts.gapMs ?? 10000;            // at most one question in 10 s
    this.lockMs = opts.lockMs ?? 300000;         // three unanswered or refused questions in a row: 5 minutes without a new question
    this.max = opts.max ?? 8;
    this.fault = opts.fault ?? null;
    this.authDisabled = !!opts.authDisabled;     // OTD_AUTH_DISABLE=1 of the host build: everything is served
    this.clockSet = opts.clockSet ?? true;
    this.devid = opts.devid ? Uint8Array.from(opts.devid) : crypto.getRandomValues(new Uint8Array(8));
    this.clients = [];                           // {token: hex, label, created, last}
    this.req = null;                             // {nonce, label, t0, state: 'ask'|'ok'|'denied'|'timeout', token, decidedAt, deliveredAt}
    this.fails = 0; this.lockUntil = 0; this.lastAskAt = -Infinity;
    this.log = [];
    this.refused = 0;
  }

  locks(cmd) { return !this.authDisabled && LOCKED.has(cmd); }
  valid(token) {
    const h = hex(token);
    const c = this.clients.find((x) => x.token === h);
    if (c) c.last = this._wall();
    return !!c;
  }
  _wall() { return this.clockSet ? Math.floor(Date.now() / 1000) : 0; }
  /** The normal reply of a locked command without a valid token: 00 01 "not authorized (pair first)" (S 0x90: 03 01 ... for the file read). */
  refusal(cmd) {
    this.refused++;
    return Uint8Array.from([cmd === 0x10 ? 3 : 0, 1, ...enc.encode(REFUSAL_TEXT)]);
  }

  /**
   * One request frame. `inner(head, cmd, payload)` serves every command that is not PAIR or AUTH (and returns its reply payload).
   * Returns { cmd, out }: the command number the reply carries (the inner one for AUTH) and the reply payload.
   */
  handleFrame(head, cmd, p, inner) {
    this._tick();
    if (cmd === 0x51) return { cmd, out: this._op(p, null) };
    if (cmd === 0x52) {
      if (p.length < 17 || p[16] === 0x52) return { cmd, out: Uint8Array.from([2, ...enc.encode('bad AUTH frame')]) };
      const token = p.subarray(0, 16), ic = p[16], ip = p.subarray(17);
      const authed = this.valid(token);
      if (ic === 0x51) return { cmd: ic, out: this._op(ip, authed ? token : null) };
      if (this.locks(ic) && !authed) return { cmd: ic, out: this.refusal(ic) };
      return { cmd: ic, out: inner(head, ic, ip) };
    }
    if (this.locks(cmd)) return { cmd, out: this.refusal(cmd) };
    return { cmd, out: inner(head, cmd, p) };
  }

  /** The user at the scope: the blinking key (true) or another key (false). Only while a question is on the screen. */
  press(allow) {
    this._tick();
    const r = this.req;
    if (!r || r.state !== 'ask') return false;
    if (allow) this._approve(r); else this._deny(r, 'denied');
    return true;
  }
  get asking() { this._tick(); return !!(this.req && this.req.state === 'ask'); }
  get secondsLeft() { const r = this.req; return r && r.state === 'ask' ? Math.max(0, Math.ceil((r.t0 + this.askMs - this.now()) / 1000)) : 0; }
  get askingLabel() { return this.asking ? this.req.label : null; }
  get lockedOut() { return this.now() < this.lockUntil; }
  revokeAll() { this.clients = []; }                                            // the REVOKE ALL entry of the System page at the scope
  revokeLabel(label) { this.clients = this.clients.filter((c) => c.label !== label); }

  _tick() {
    const r = this.req, t = this.now();
    if (!r || r.state !== 'ask') return;
    if (t >= r.t0 + this.askMs) { this._deny(r, 'timeout'); return; }
    if ((this.decision === 'allow' || this.decision === 'deny') && t >= r.t0 + this.decideAfterMs) {
      if (this.decision === 'allow') this._approve(r); else this._deny(r, 'denied');
    }
  }
  _approve(r) {
    const token = crypto.getRandomValues(new Uint8Array(16));
    r.token = token; r.state = 'ok'; r.decidedAt = this.now(); r.deliveredAt = null;
    const w = this._wall();
    this.clients.push({ token: hex(token), label: r.label, created: w, last: w });
    this.fails = 0;
  }
  _deny(r, why) {
    r.state = why; r.decidedAt = this.now();
    if (++this.fails >= 3) { this.lockUntil = this.now() + this.lockMs; this.fails = 0; }
  }

  _reply(status, secs, tail) {
    const t = typeof tail === 'string' ? enc.encode(tail) : tail;
    return Uint8Array.from([status, ...this.devid, secs & 255, (secs >> 8) & 255, ...t]);
  }
  _op(p, token) {
    const op = p.length ? p[0] : -1;
    this.log.push(op);
    const rest = p.subarray(1);
    if (op === 4) return Uint8Array.from([0, (this.authDisabled ? 0 : 1) | (this.asking ? 2 : 0) | (this.lockedOut ? 4 : 0) | 8, this.clients.length, ...this.devid]);
    if (op === 0) return this._request(rest);
    if (op === 1) return this._status(rest);
    if (op === 2 || op === 3) {
      if (!token) return this._reply(11, 0, REFUSAL_TEXT);
      const h = hex(token);
      if (op === 3) {
        this.clients = this.clients.filter((c) => c.token !== h);
        return Uint8Array.from([this.fault === 'storage' ? 7 : 0]);
      }
      const out = [0, this.clients.length, ...u32le(this._wall())];
      for (const c of this.clients) { const l = enc.encode(c.label); out.push(...u32le(c.created), ...u32le(c.last), c.token === h ? 1 : 0, l.length, ...l); }
      return Uint8Array.from(out);
    }
    return this._reply(9, 0, 'unknown PAIR operation');
  }
  _request(b) {
    if (b.length < 17 || b.length > 16 + 24) return this._reply(9, 0, 'bad request');
    const label = new TextDecoder().decode(b.subarray(16));
    if (!/^[\x20-\x7e]{1,24}$/.test(label) || !label.trim()) return this._reply(9, 0, 'bad label');
    const nonce = hex(b.subarray(0, 16)), t = this.now();
    const r = this.req;
    if (r && r.nonce === nonce) return this._status(b.subarray(0, 16));      // idempotent: the same nonce again is the same question
    if (this.fault === 'norandom') return this._reply(8, 0, 'no random source: pairing refused');
    if (this.fault === 'storage') return this._reply(7, 0, 'pairing file not writable: read-only file system');
    if (this.fault === 'full' || this.clients.length >= this.max) return this._reply(6, 0, 'list full: revoke one on the scope');
    if (this.fault === 'locked' || t < this.lockUntil) return this._reply(4, Math.ceil(Math.max(0, this.lockUntil - t) / 1000) || 300, 'locked out, try later');
    if (r && r.state === 'ask') return this._reply(5, this.secondsLeft, 'busy: another question is on the screen');
    if (this.fault === 'busy' || t - this.lastAskAt < this.gapMs) return this._reply(5, Math.ceil(Math.max(0, this.lastAskAt + this.gapMs - t) / 1000) || 10, 'too soon, try again later');
    this.lastAskAt = t;
    this.req = { nonce, label, t0: t, state: 'ask', token: null, decidedAt: 0, deliveredAt: null };
    return this._reply(1, Math.ceil(this.askMs / 1000), 'waiting for the key at the scope');
  }
  _status(b) {
    const r = this.req, nonce = hex(b.subarray(0, 16));
    if (!r || r.nonce !== nonce) return this._reply(10, 0, 'no such request');
    const t = this.now();
    switch (r.state) {
      case 'ask': return this._reply(1, this.secondsLeft, 'waiting for the key at the scope');
      case 'denied': return this._reply(2, 0, 'denied at the scope');
      case 'timeout': return this._reply(3, 0, 'timed out');
      case 'ok': {
        if (r.deliveredAt === null) r.deliveredAt = t;
        // the token can be collected again for a short time (15 s after the first delivery, 60 s after the decision), then it is gone
        if (t - r.deliveredAt > 15000 || t - r.decidedAt > 60000 || !r.token) { r.token = null; return this._reply(10, 0, 'no such request'); }
        return this._reply(0, 0, r.token);
      }
      default: return this._reply(10, 0, 'no such request');
    }
  }
}

/** A head byte of the request: S for the file read, C for everything else (docs/host_api.md section 11.1). */
export const headOf = (cmd) => (cmd === 0x10 ? HEAD_NORMAL : 0x43);
