// Vertical front end from the browser: range (V/div), coupling, bandwidth limit, position, channel on / off, probe factor, invert.
// Port of tools/opentrace/vertical.py onto the AFE writer 0x7c and the channel-page keys (UI_KEY 0x72) of protocol.js. The device (analog.c)
// enforces the gate, relay order and relay budget; this module never opens the gate or cold-starts the front end (a closed gate is reported
// and nothing is sent). Channels are 1 and 2 in this API. Volts per division are the value shown on the scope (range at the input x probe factor).
// Every write is ONE change of ONE setting: checked against the gate, written one range at a time like the knob, waited for, read back from
// STATUS and logged. The relay quota the device reports (relayText()) is informational; the device refuses a write that would exceed it (reason 17).
import { COUNTS_PER_DIV, formatSI } from './frames.js';
import { UI_KEYS, CHANNEL_PAGES } from './protocol.js';

export const VDIV_UV = [2000, 5000, 10000, 20000, 50000, 100000, 200000, 500000, 1000000, 2000000, 5000000];     // per division at the input, range 0 .. 10
export const RANGES_INPUT_V = VDIV_UV.map((u) => +(u * 1e-6).toFixed(9));
export const PROBE_X = [1, 10, 100];
export const VPOS_LIMIT = [5000, 2000, 1000, 500, 1000, 500, 250, 2000, 1000, 500, 250];                       // counts per range (firmware limit)
export const COUPLINGS = ['dc', 'ac', 'gnd'];
export const COUPLING_LABEL = { dc: 'DC', ac: 'AC', gnd: 'GND' };
export const SENSITIVE_BELOW = 3;                      // the ranges 0 .. 2 (< 20 mV/div at the input) need the allow byte
export const RELAY_LIMIT = 40, RELAY_WINDOW_S = 600, DIVIDER_FROM = 7;
export const POSITION_MAX_COUNTS = 100;                // the visible grid: +-4 divisions
export const GRID_COUNTS = 8 * COUNTS_PER_DIV;
export const SETTLE_MS = 150, STEP_GAP_MS = 110;       // after a change (relays settle); between two range steps (the firmware refuses less than 100 ms)
export const MAX_AUTORANGE_CHANGES = 4;

// reason codes of the writer (analog.c) -> [kind, text]
const REASONS = {
  1: ['value_not_allowed', 'bad channel'],
  2: ['gate_closed', 'The front end is locked: the analog stage is controlled only on a scope started with -K (otd writes the whole front end itself, the "novendor" boot). In the default boot it stays closed.'],
  3: ['gate_closed', 'The front end is not initialised: it is written only after the cold start of a scope started with -K.'],
  4: ['channel_locked', 'The front end is locked after a hardware rule was hit. Restart otd on the scope.'],
  8: ['no_hardware', 'The scope reports no hardware.'],
  11: ['channel_locked', 'The front end is locked after a hardware rule was hit. Restart otd on the scope.'],
  13: ['not_armed', 'The front end is not armed: it is armed by the cold start of a scope started with -K.'],
  14: ['calibration_missing', 'The calibration data of the scope is missing or implausible.'],
  15: ['sensitive_range', 'The three most sensitive ranges (2, 5 and 10 mV/div at the input) need the sensitive-range permission.'],
  16: ['too_fast', 'Range changes of a channel must be at least 100 ms apart.'],
  17: ['relay_limit', 'Relay limit reached: at most 40 relay changes in any 10 minutes. Wait and try again.'],
  18: ['value_not_allowed', 'The value is outside the limits of the front end.'],
};

/** A refusal or failure of a vertical change. kind: control_disabled, gate_closed, not_armed, channel_locked, relay_limit, sensitive_range,
 *  menu_busy, too_fast, calibration_missing, no_hardware, unavailable, verify_failed, value_not_allowed. */
export class VerticalError extends Error {
  constructor(message, kind = 'unavailable', { reason = null, hint = null, state = null } = {}) {
    super(message); this.name = 'VerticalError'; this.kind = kind; this.reason = reason; this.hint = hint; this.state = state;
  }
}
export const reasonError = (code, state = null) => {
  const [kind, text] = REASONS[code] || ['unavailable', `The front end refused the command (code ${code}).`];
  return new VerticalError(text, kind, { reason: code, state });
};
const valueError = (msg, hint = null) => new VerticalError(msg, 'value_not_allowed', { hint });

export const shownVdivValues = (probe = 10) => RANGES_INPUT_V.map((v) => +(v * probe).toPrecision(9));
/** Range index for a V/div as shown (input range x probe factor), 1 % tolerance; throws a value error otherwise. */
export function rangeFor(vdiv, probe) {
  const v = Number(vdiv);
  if (!Number.isFinite(v)) throw valueError(`vdiv must be a number of volts per division, got ${vdiv}`);
  const allowed = shownVdivValues(probe), i = allowed.findIndex((a) => Math.abs(v - a) <= 0.01 * a);
  if (i < 0) throw valueError(`${v} V/div is not a range of the scope (probe ${probe}x)`, `The ranges follow 1-2-5: ${allowed.map((a) => +a.toPrecision(3)).join(', ')} V/div`);
  return i;
}
/** Relay-bit changes a change costs (what the firmware counts against its 40 per 10 minutes). */
export function relayCost(param, cur, target) {
  if (param === 'range') return (cur >= DIVIDER_FROM) !== (target >= DIVIDER_FROM) ? 1 : 0;
  if (param === 'coupling') return Math.abs(COUPLINGS.indexOf(cur) - COUPLINGS.indexOf(target));
  if (param === 'bwLimit') return !!cur === !!target ? 0 : 1;
  return 0;
}
export const positionLimit = (rangeIndex) => Math.min(POSITION_MAX_COUNTS, VPOS_LIMIT[rangeIndex] ?? POSITION_MAX_COUNTS);
const SOFTWARE = new Set(['probe', 'invert', 'enabled']);
const isSoftware = (p) => SOFTWARE.has(p);
const PARAM_NAME = { range: 'V/div', coupling: 'coupling', bwLimit: 'bandwidth limit', position: 'position', probe: 'probe', invert: 'invert', enabled: 'channel' };

/** The vertical state from a decoded STATUS (protocol.js decodeStatus) and the gate bytes of AFE op 0 ({gateFile, initialised, fault} or null).
 *  Throws a VerticalError('unavailable') when the scope's STATUS has no vertical block (old firmware). */
export function buildState(st, gate = null) {
  if (!st || !st.vert || !st.frontend) throw new VerticalError(`The device service is too old: STATUS has no vertical block (length ${st ? st.length : 0}).`, 'unavailable', { hint: 'Update otd on the scope.' });
  const live = !!st.frontend.live, armed = !!st.frontend.armed, g = gate || { gateFile: null, initialised: null, fault: null };
  let writable = true, kind = null, reason = null;
  if (g.fault) { writable = false; kind = 'channel_locked'; reason = REASONS[4][1]; }
  else if (!live) { writable = false; kind = 'gate_closed'; reason = REASONS[2][1]; }
  else if (!armed) { writable = false; kind = 'not_armed'; reason = REASONS[13][1]; }
  const used = st.frontend.relay_changes, channels = st.vert.map((c, i) => {
    const vb = Math.min(10, c.range), probe = c.probe < 3 ? PROBE_X[c.probe] : 1;
    return { channel: i + 1, rangeIndex: vb, inputVdiv: RANGES_INPUT_V[vb], probe, vdiv: +(c.uv_per_count * COUNTS_PER_DIV * 1e-6).toPrecision(9), vdivNominal: RANGES_INPUT_V[vb] * probe,
      voltsPerCount: +(c.uv_per_count * 1e-6).toPrecision(9), coupling: COUPLINGS[c.coupling] || 'dc', bwLimit: !!c.bwlimit, positionCounts: c.position, positionDiv: c.position / COUNTS_PER_DIV,
      positionLimit: VPOS_LIMIT[vb], enabled: !!c.on, invert: !!c.invert };
  });
  return {
    channels, menuPage: st.menu_page ?? -1,
    gate: { writable, live, armed, fault: !!g.fault, kind, reason,
      mode: live ? 'live (the scope was started with -K: cold start of the front end done)' : 'locked (default boot: the analog stage is not written)' },
    relay: { used, limit: RELAY_LIMIT, remaining: Math.max(0, RELAY_LIMIT - used), windowS: RELAY_WINDOW_S, waitS: st.frontend.wait_s },
  };
}

const defaultSleep = (ms) => new Promise((r) => setTimeout(r, ms));

export class Vertical {
  /** opts: scope (protocol.js Scope), canWrite() -> boolean (the "Enable control" tick), sleep(ms), clock() (ms), onChange(entry) for the log.
   *  The operations queue up: only one runs at a time (a wheel turned fast gives one change after the other, not a mixture). */
  constructor({ scope, canWrite = () => true, sleep = defaultSleep, clock = () => Date.now(), onChange = null, settleMs = SETTLE_MS, stepGapMs = STEP_GAP_MS } = {}) {
    this.scope = scope; this.canWrite = canWrite; this.sleep = sleep; this.clock = clock; this.onChange = onChange; this.settleMs = settleMs; this.stepGapMs = stepGapMs;
    this.log = []; this.gate = null; this.gateT = 0; this._q = Promise.resolve(); this.last = null; this.busy = 0;
  }
  _exclusive(fn) {
    this.busy++;
    const run = this._q.then(fn, fn);
    this._q = run.then(() => { this.busy--; }, () => { this.busy--; });
    return run;
  }

  /** Reads the gate bytes (AFE op 0). Never throws: unknown = null. */
  async readGate() {
    try { this.gate = await this.scope.afeGate(); } catch (_) { this.gate = null; }
    this.gateT = this.clock();
    return this.gate;
  }
  /** The state from a STATUS the caller already has (the live loop's), with the last gate bytes. Throws VerticalError('unavailable') without a vertical block. */
  fromStatus(st) { const s = buildState(st, this.gate); this.last = s; return s; }
  /** Read only: STATUS and the gate bytes from the scope, now. Changes nothing. */
  async state() {
    const [st, gate] = [await this.scope.status(), await this.readGate()];
    return this.fromStatus(st, gate);
  }

  _writable(s) {
    if (!this.canWrite()) throw new VerticalError('Control is not enabled. Tick "Enable control" first.', 'control_disabled', { state: s });
    if (!s.gate.writable) throw new VerticalError(s.gate.reason, s.gate.kind, { state: s, hint: 'The state can still be read; nothing was sent.' });
  }
  /** Presses entry (FN-2 probe, FN-3 invert, FN-4 channel on / off) of the channel page `presses` times; the page is closed again. */
  async _menu(ch, key, presses) {
    const status = async () => (await this.scope.status()).menu_page;
    if ((await status()) !== -1) throw new VerticalError('A menu is open on the scope: close it first (the keys of the panel are used for this setting).', 'menu_busy');
    const menuKey = ch === 1 ? UI_KEYS.CH1_MENU : UI_KEYS.CH2_MENU, page = CHANNEL_PAGES[ch - 1];
    try {
      if (await this.scope.uiKey(menuKey)) throw new VerticalError('The scope refused the menu key.');
      if ((await status()) !== page) throw new VerticalError('The channel page did not open on the scope.');
      for (let i = 0; i < presses; i++) if (await this.scope.uiKey(key)) throw new VerticalError('The scope refused the entry key.');
    } finally {
      try { if ((await status()) === page) await this.scope.uiKey(menuKey); } catch (_) { /* the page closes with the next menu key */ }
    }
  }

  async _apply(ch, param, target, s, allowSensitive) {
    const c = ch - 1, cur = s.channels[c], chk = (code) => { if (code) throw reasonError(code, s); };
    if (param === 'range') {
      let vb = cur.rangeIndex, calls = 0;
      while (vb !== target) {
        const nxt = vb + (target > vb ? 1 : -1);
        chk(await this.scope.afeSetRange(c, nxt, allowSensitive));
        await this.sleep(this.stepGapMs);
        vb = nxt; calls++;
      }
      return calls;
    }
    if (param === 'coupling') chk(await this.scope.afeSetCoupling(c, COUPLINGS.indexOf(target)));
    else if (param === 'bwLimit') chk(await this.scope.afeSetBandwidth(c, target));
    else if (param === 'position') chk(await this.scope.afeSetPosition(c, target));
    else if (param === 'probe') await this._menu(ch, UI_KEYS.FN_PROBE, (PROBE_X.indexOf(target) - PROBE_X.indexOf(cur.probe) + 3) % 3);
    else if (param === 'invert') await this._menu(ch, UI_KEYS.FN_INVERT, 1);
    else if (param === 'enabled') await this._menu(ch, UI_KEYS.FN_CHANNEL, 1);
    return 1;
  }
  static current(c, param) { return { range: c.rangeIndex, coupling: c.coupling, bwLimit: c.bwLimit, position: c.positionCounts, probe: c.probe, invert: c.invert, enabled: c.enabled }[param]; }

  /** One validated change: gate, write, wait, read back, log -> {state, change}. The device counts the relay budget and refuses a write that exceeds it (reason 17, relay_limit). */
  async _change(ch, param, target, s, { allowSensitive = false, settleMs = this.settleMs } = {}) {
    const old = Vertical.current(s.channels[ch - 1], param);
    if (old === target) return { state: s, change: { param, channel: ch, changed: false, from: old, to: target, relayChanges: 0, note: 'already set' } };
    if (!this.canWrite()) throw new VerticalError('Control is not enabled. Tick "Enable control" first.', 'control_disabled', { state: s });
    if (isSoftware(param)) { if (s.menuPage !== -1) throw new VerticalError('A menu is open on the scope: close it first.', 'menu_busy', { state: s }); }
    else {
      this._writable(s);
      if (param === 'range' && target < SENSITIVE_BELOW && !allowSensitive) {
        throw new VerticalError(`${formatSI(RANGES_INPUT_V[target], 'V')}/div at the input is a sensitive range: it needs the sensitive-range permission.`, 'sensitive_range', { reason: 15, state: s });
      }
    }
    const used0 = s.relay.used, t0 = this.clock();
    let calls;
    try { calls = await this._apply(ch, param, target, s, allowSensitive); } catch (e) {
      try { e.state = await this.state(); } catch (_) { /* keep the old one */ }
      throw e;
    }
    if (!isSoftware(param)) await this.sleep(settleMs);
    let after = await this.state();
    for (let i = 0; i < 10 && Vertical.current(after.channels[ch - 1], param) !== target; i++) { await this.sleep(50); after = await this.state(); }   // otd adopts a change within about 20 ms
    const got = Vertical.current(after.channels[ch - 1], param);
    if (got !== target) throw new VerticalError(`Verification failed: CH${ch} ${PARAM_NAME[param]} is ${got}, expected ${target}.`, 'verify_failed', { state: after });
    const entry = { time: t0, channel: ch, param, from: old, to: target, firmwareCalls: calls, relayChanges: after.relay.used - used0 };
    this.log.push(entry); if (this.log.length > 200) this.log.shift();
    if (this.onChange) this.onChange({ ...entry, text: describeChange(entry, s.channels[ch - 1]) });
    return { state: after, change: { ...entry, changed: true } };
  }

  /** Changes ONE setting of one channel (1 or 2): {vdiv} (volts per division as shown), {coupling: 'dc' | 'ac' | 'gnd'}, {bwLimit}, {position} (divisions, at most
   *  +-4) or {positionCounts}, {enabled}, {probe: 1 | 10 | 100}, {invert}. Options: allowSensitive (ranges below 20 mV/div at the input). Returns {state, change}. */
  set(channel, change, opts = {}) {
    return this._exclusive(async () => {
      const ch = Number(channel);
      if (ch !== 1 && ch !== 2) throw valueError(`Channel must be 1 or 2, got ${channel}`);
      const keys = Object.keys(change || {}).filter((k) => change[k] !== undefined && change[k] !== null);
      if (keys.length !== 1) throw valueError(`Exactly one change per call, got ${keys.length ? keys.join(', ') : 'none'}`, 'Call set() once per setting; restore() goes back to a snapshot.');
      const s = await this.state(), cur = s.channels[ch - 1], k = keys[0], v = change[k];
      let param, target;
      if (k === 'vdiv') { param = 'range'; target = rangeFor(v, cur.probe); }
      else if (k === 'range') { if (!Number.isInteger(v) || v < 0 || v > 10) throw valueError('Range index must be 0 .. 10'); param = 'range'; target = v; }
      else if (k === 'coupling') { if (typeof v !== 'string' || !COUPLINGS.includes(v.toLowerCase())) throw valueError(`Coupling must be one of ${COUPLINGS.join(', ')}, got ${v}`); param = 'coupling'; target = v.toLowerCase(); }
      else if (k === 'bwLimit' || k === 'enabled' || k === 'invert') { if (typeof v !== 'boolean') throw valueError(`${k} must be true or false, got ${v}`); param = k; target = v; }
      else if (k === 'position' || k === 'positionCounts') {
        const n = Math.round(Number(v) * (k === 'position' ? COUNTS_PER_DIV : 1));
        if (!Number.isFinite(n)) throw valueError(`${k} must be a number`);
        const lim = positionLimit(cur.rangeIndex);
        if (Math.abs(n) > lim) throw valueError(`Position ${+(n / COUNTS_PER_DIV).toFixed(2)} div is outside +-${lim / COUNTS_PER_DIV} div (the visible grid) at this range`, `Allowed: -${lim / COUNTS_PER_DIV} .. +${lim / COUNTS_PER_DIV} div (${lim} counts)`);
        param = 'position'; target = n;
      } else if (k === 'probe') { if (!PROBE_X.includes(v)) throw valueError(`Probe must be one of ${PROBE_X.join(', ')}, got ${v}`); param = 'probe'; target = v; }
      else throw valueError(`Unknown setting ${k}`);
      return (await this._change(ch, param, target, s, opts));
    });
  }
  /** One step of the V/div knob: dir +1 = larger V/div, -1 = more sensitive. At the end of the scale a VerticalError('value_not_allowed'). */
  stepRange(channel, dir, opts = {}) {
    return this._exclusive(async () => {
      const s = await this.state(), cur = s.channels[channel - 1], t = cur.rangeIndex + (dir > 0 ? 1 : -1);
      if (t < 0) throw valueError('This is the most sensitive range.');
      if (t > 10) throw valueError('This is the largest range.');
      return this._change(channel, 'range', t, s, opts);
    });
  }

  /** The vertical settings of both channels as a plain object (for restore). */
  async snapshot() { return this.snapshotFrom(await this.state()); }
  snapshotFrom(s) {
    return { version: 1, time: this.clock(), channels: s.channels.map((c) => ({ rangeIndex: c.rangeIndex, vdiv: c.vdiv, probe: c.probe, coupling: c.coupling, bwLimit: c.bwLimit, positionCounts: c.positionCounts, enabled: c.enabled, invert: c.invert })) };
  }
  /** The changes that bring `s` back to the snapshot, in a safe order: software settings, range, bandwidth, coupling, position. */
  static plan(snap, s) {
    const order = ['probe', 'invert', 'enabled', 'range', 'bwLimit', 'coupling', 'position'], plan = [];
    snap.channels.forEach((want, i) => {
      const tg = { probe: want.probe, invert: !!want.invert, enabled: !!want.enabled, range: want.rangeIndex, bwLimit: !!want.bwLimit, coupling: want.coupling, position: want.positionCounts };
      for (const p of order) if (Vertical.current(s.channels[i], p) !== tg[p]) plan.push([i + 1, p, tg[p]]);
    });
    return plan.sort((a, b) => order.indexOf(a[1]) - order.indexOf(b[1]));
  }
  /** Back to a snapshot, one change at a time; stops at the first change the device refuses. -> {restored: [change...], changed, state} */
  restore(snap) {
    return this._exclusive(async () => {
      if (!snap || snap.version !== 1 || !Array.isArray(snap.channels) || snap.channels.length !== 2) throw valueError('This is not a snapshot of the vertical settings.');
      let s = await this.state();
      const plan = Vertical.plan(snap, s);
      if (!plan.length) return { restored: [], changed: false, state: s };
      if (plan.some(([, p]) => !isSoftware(p))) this._writable(s); else if (!this.canWrite()) this._writable(s);
      const done = [];
      for (const [ch, p, t] of plan) {
        const r = await this._change(ch, p, t, await this.state(), { allowSensitive: true });
        s = r.state; if (r.change.changed) done.push(r.change);
      }
      return { restored: done, changed: done.length > 0, state: s };
    });
  }

  async _measure(ch, records, discard) {
    const rd = async () => { const r = await this.scope.acquire({ timeoutMs: 1000 }); if (!r.ok) throw new VerticalError(`No record: ${r.reason}.`, 'no_record'); return ch === 1 ? r.ch1 : r.ch2; };
    for (let i = 0; i < discard; i++) await rd();
    const pp = [], peak = []; let clipped = false, frac = 0;
    for (let i = 0; i < records; i++) {
      const raw = await rd(), x = despikeCounts(raw), sorted = Float64Array.from(x).sort(), n = sorted.length;
      const lo = sorted[Math.floor(0.002 * (n - 1))], hi = sorted[Math.ceil(0.998 * (n - 1))];
      pp.push(hi - lo); peak.push(Math.max(Math.abs(lo), Math.abs(hi)));
      let nl = 0; for (let j = 0; j < raw.length; j++) if (raw[j] <= -127 || raw[j] >= 127) nl++;
      frac = Math.max(frac, nl / raw.length); clipped = clipped || nl >= 3;
    }
    return { vppCounts: pp.reduce((a, b) => a + b, 0) / pp.length, peakCounts: Math.max(...peak), clipped, clipFraction: frac };
  }

  /** Chooses V/div so that the signal fills 60 .. 80 % of the grid height without clipping: measures, predicts the peak to peak and the peak at every range
   *  from the gain ratios and changes the range at most `maxChanges` (never more than 4) times, one range at a time. Stops cleanly at the relay limit the
   *  device itself reports and at the end of the usable ranges. Coupling, position, probe and trigger are not touched. Status: converged, best_available,
   *  no_signal, overdriven, max_changes, relay_limit, no_record, refused, cancelled. */
  autorange(channel, { maxChanges = MAX_AUTORANGE_CHANGES, fill = [0.6, 0.8], records = 2, allowSensitive = false, shouldStop = () => false } = {}) {
    return this._exclusive(async () => {
      const ch = Number(channel);
      if (ch !== 1 && ch !== 2) throw valueError(`Channel must be 1 or 2, got ${channel}`);
      if (!Number.isInteger(maxChanges) || maxChanges < 0 || maxChanges > MAX_AUTORANGE_CHANGES) throw valueError(`maxChanges must be an integer 0 .. ${MAX_AUTORANGE_CHANGES}`);
      const [loF, hiF] = fill;
      let s = await this.state();
      const vbMin = allowSensitive ? 0 : SENSITIVE_BELOW, steps = [], relay0 = s.relay.used;
      let changes = 0, smallUps = 0;
      const result = async (status, message) => {
        const st = await this.state(), c = st.channels[ch - 1], last = [...steps].reverse().find((x) => x.vppCounts !== undefined);
        return { channel: ch, status, converged: status === 'converged', message, changes, relayChanges: st.relay.used - relay0, relayRemaining: st.relay.remaining,
          vdiv: c.vdiv, rangeIndex: c.rangeIndex, fillPct: last ? last.fillPct : null, steps, state: st };
      };
      if (maxChanges && (!s.gate.writable || !this.canWrite())) {
        try { this._writable(s); } catch (e) { steps.push({ step: 1, action: 'refused', kind: e.kind, message: e.message }); return result('refused', e.message); }
      }
      for (let it = 0; it <= maxChanges; it++) {
        if (shouldStop()) return result('cancelled', 'Stopped.');
        const cur = s.channels[ch - 1], vb = cur.rangeIndex;
        let m;
        try { m = await this._measure(ch, records, it === 0 ? 0 : 1); } catch (e) {
          if (e.kind === 'no_record' || /No record|timeout/i.test(e.message)) { steps.push({ step: steps.length + 1, action: 'measure', rangeIndex: vb, message: e.message }); return result('no_record', e.message); }
          throw e;
        }
        const fillPct = 100 * m.vppCounts / GRID_COUNTS;
        const step = { step: steps.length + 1, action: 'measure', rangeIndex: vb, vdiv: cur.vdiv, vppCounts: +m.vppCounts.toFixed(1), peakCounts: +m.peakCounts.toFixed(1), clipped: m.clipped, fillPct: +fillPct.toFixed(1) };
        steps.push(step);
        const { next, why } = autorangeChoice(vb, m, vbMin, loF, hiF, smallUps);
        step.decision = why.text;
        if (next === null) return result(why.status, why.text);
        if (changes >= maxChanges) return result('max_changes', `Stopped after ${changes} changes; the best next range would be ${formatSI(RANGES_INPUT_V[next] * cur.probe, 'V')}/div.`);
        if (why.small) smallUps++;
        const toV = RANGES_INPUT_V[next] * cur.probe;
        try { s = (await this._change(ch, 'range', next, await this.state(), { allowSensitive })).state; } catch (e) {
          if (!(e instanceof VerticalError)) throw e;
          steps.push({ step: steps.length + 1, action: 'set_range', toRangeIndex: next, toVdiv: toV, refused: true, kind: e.kind, message: e.message });
          return result(e.kind === 'relay_limit' ? e.kind : 'refused', `Stopped without a further change: ${e.message}`);
        }
        changes++;
        steps.push({ step: steps.length + 1, action: 'set_range', fromRangeIndex: vb, toRangeIndex: next, toVdiv: toV });
      }
      return result('max_changes', 'maxChanges reached.');
    });
  }
}

/** Single-sample outliers (a plateau with one wrong sample) replaced by the neighbours' clip, like tools/analysis/signal.py despike; only where the
 *  sample is more than 12 counts away (tools/opentrace/scope.py). */
export function despikeCounts(x) {
  const n = x.length, out = Float64Array.from(x);
  for (let i = 1; i < n - 1; i++) {
    const a = x[i - 1], b = x[i], c = x[i + 1], lo = Math.min(a, c), hi = Math.max(a, c), dev = Math.min(Math.abs(b - a), Math.abs(b - c));
    if ((b > hi || b < lo) && Math.abs(a - c) <= Math.max(0.5 * dev, 3) && Math.abs(b - Math.min(hi, Math.max(lo, b))) > 12) out[i] = Math.min(hi, Math.max(lo, b));
  }
  return out;
}

/** (next range index or null, {status, text, small}) for a measurement at range vb. */
export function autorangeChoice(vb, m, vbMin, loF, hiF, smallUps) {
  const pp = m.vppCounts, peak = m.peakCounts, loC = loF * GRID_COUNTS, hiC = hiF * GRID_COUNTS, limit = 120;     // 120: the largest peak that is surely not clipped (ADC +-127)
  if (m.clipped) {
    if (vb >= 10) return { next: null, why: { status: 'overdriven', text: 'Clipped at the largest range (5 V/div at the input): the signal is too large for this input.' } };
    const ups = m.clipFraction > 0.05 ? 2 : 1;
    return { next: Math.min(10, vb + ups), why: { status: 'continue', text: `Clipped (${(m.clipFraction * 100).toFixed(1)} % of the samples at the ADC limit): ${ups} range${ups > 1 ? 's' : ''} larger.` } };
  }
  if (pp < 8) {
    if (smallUps >= 2 || vb <= vbMin) return { next: null, why: { status: 'no_signal', text: vb <= vbMin ? 'No signal above the noise floor (under 8 counts peak to peak) at the most sensitive allowed range.' : 'No signal above the noise floor after two steps of higher sensitivity.' } };
    return { next: Math.max(vbMin, vb - 2), why: { status: 'continue', small: true, text: 'Below the small-signal limit (8 counts): two ranges more sensitive.' } };
  }
  if (pp >= loC && pp <= hiC && peak <= limit) return { next: null, why: { status: 'converged', text: `The signal fills ${(100 * pp / GRID_COUNTS).toFixed(0)} % of the grid: done.` } };
  const fits = [];
  for (let c = vbMin; c <= 10; c++) if (pp * VDIV_UV[vb] / VDIV_UV[c] <= hiC && peak * VDIV_UV[vb] / VDIV_UV[c] <= limit) fits.push(c);
  const best = fits.length ? Math.min(...fits) : 10;
  if (best === vb) return { next: null, why: { status: 'best_available', text: `The present range is the best available: the signal fills ${(100 * pp / GRID_COUNTS).toFixed(0)} % of the grid${peak > limit * 0.9 ? ` (limited by the offset of the signal: peak ${peak.toFixed(0)} counts)` : ''}.` } };
  const pred = pp * VDIV_UV[vb] / VDIV_UV[best] / GRID_COUNTS;
  return { next: best, why: { status: 'continue', text: `The signal fills ${(100 * pp / GRID_COUNTS).toFixed(0)} % of the grid: range ${best} would fill about ${(100 * pred).toFixed(0)} %.` } };
}

const fmtParam = (p, v, probe) => (p === 'range' ? `${formatSI(RANGES_INPUT_V[v] * probe, 'V', 3)}/div` : p === 'coupling' ? COUPLING_LABEL[v] : p === 'position' ? `${(v / COUNTS_PER_DIV).toFixed(2)} div` : p === 'probe' ? `${v}x` : typeof v === 'boolean' ? (v ? 'on' : 'off') : String(v));
/** Plain words for the link log: "CH1 V/div 1 V/div -> 2 V/div". */
export function describeChange(e, chBefore) {
  const probe = chBefore ? chBefore.probe : 10, name = PARAM_NAME[e.param];
  return `VERTICAL CH${e.channel} ${name}: ${fmtParam(e.param, e.from, probe)} -> ${fmtParam(e.param, e.to, e.param === 'probe' ? e.to : probe)}${e.relayChanges ? ` (${e.relayChanges} relay change${e.relayChanges > 1 ? 's' : ''})` : ''}`;
}

/** The relay quota in words and a level for the colour: "34 of 40 changes left (10 min)", level ok | warn | bad. */
export function relayText(relay) {
  const level = relay.remaining === 0 ? 'bad' : relay.remaining <= 10 ? 'warn' : 'ok';
  return { text: `${relay.remaining} of ${relay.limit} changes left (10 min)${relay.remaining === 0 && relay.waitS ? `, next in ${relay.waitS} s` : ''}`, level };
}
