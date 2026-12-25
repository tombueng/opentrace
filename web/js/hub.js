// Data hub: the one connection every widget shares. Runs the acquisition loop (STATUS + one ACQUIRE per cycle, serialized by the link),
// keeps the last frame, the shared cursors, the link log, and sends the few control commands the guard allows.
import { Scope, CMD, MODES, TRIG_TYPES } from './protocol.js';
import { makeFrame, TB_MIN, TB_MAX } from './frames.js';
import { HistoryStore } from './histstore.js';
import { Vertical, VerticalError, RANGES_INPUT_V, COUPLING_LABEL } from './vertical.js';
import { formatSI } from './frames.js';
import { plan as hzPlan, describe as hzDescribe, stepOf as hzStep, holdoffStep, HOLD_MIN, HOLD_MAX } from './horizontal.js';

const CMD_NAME = { 0x00: 'ECHO', 0x11: 'SHELL', 0x61: 'READ_REG', 0x62: 'ACQUIRE', 0x66: 'SCREEN', 0x70: 'CONFIG', 0x71: 'STATUS', 0x72: 'UI_KEY', 0x75: 'HISTORY', 0x76: 'LOG', 0x77: 'CURSOR', 0x7c: 'AFE' };
const POLLING = new Set([CMD.STATUS, CMD.ACQUIRE, CMD.SCREEN]);
const MAX_LOG = 400;

/** Plain-words summary of a CONFIG payload (only the fields that are not "keep"). */
export function describeConfig(p) {
  if (p.length < 19) return 'CONFIG';
  const v = new DataView(p.buffer, p.byteOffset, p.byteLength), t = [];
  if (p[0] !== 0xff) t.push(`tb=${p[0]}`);
  if (p[1] !== 0xff) t.push(p[1] ? 'fall' : 'rise');
  if (v.getInt16(2, true) !== 0x7fff) t.push(`level=${v.getInt16(2, true)}`);
  if (p[6] !== 0xff) t.push(p[6] ? 'auto' : 'normal');
  if (p[7] !== 0xff) t.push(['run', 'stop', 'single'][p[7]] || `mode ${p[7]}`);
  if (p[12] !== 0xff) t.push(`type=${p[12] === 0 ? 'edge' : p[12] === 1 ? 'pulse' : 'timeout'}`);
  if (p[13] !== 0xff) t.push(p[13] ? 'neg' : 'pos');
  if (p[14] !== 0xff) t.push(`when=${['=', '!=', '>', '<'][p[14]]}`);
  if (v.getUint32(15, true) !== 0xffffffff) t.push(`width=${v.getUint32(15, true)}ns`);
  if (p.length >= 41 && v.getUint32(37, true) !== 0xffffffff) t.push(`holdoff=${v.getUint32(37, true) * 10}ns`);
  return `CONFIG ${t.join(' ')}`;
}

const KEY_NAME = { 24: 'CH1 menu key', 30: 'CH2 menu key', 2: 'FN-2 (probe)', 3: 'FN-3 (invert)', 4: 'FN-4 (channel on / off)' };
/** Plain-words summary of an AFE payload (op 0 = read of the gate state; 5 .. 8 = the gated writes of the front end). */
export function describeAfe(p) {
  const ch = `CH${(p[1] ?? 0) + 1}`;
  if (p[0] === 0) return 'AFE gate status';
  if (p[0] === 5) return `AFE range ${ch} -> ${p[2]} (${formatSI(RANGES_INPUT_V[p[2]] ?? 0, 'V', 3)}/div at the input${p[3] ? ', sensitive allowed' : ''})`;
  if (p[0] === 6) return `AFE coupling ${ch} -> ${COUPLING_LABEL[['dc', 'ac', 'gnd'][p[2]]] ?? p[2]}`;
  if (p[0] === 7) return `AFE bandwidth limit ${ch} -> ${p[2] ? 'on' : 'off'}`;
  if (p[0] === 8) return `AFE position ${ch} -> ${((p[2] | (p[3] << 8)) << 16) >> 16} counts`;
  return `AFE op ${p[0]}`;
}
/** Plain-words summary of a CURSOR payload (the horizontal ops 5, 6, 7 are the only ones the app sends). */
export function describeCursor(p) {
  if (p[0] === 5) return 'HORIZONTAL read';
  if (p[0] === 7) return 'HORIZONTAL position 0';
  if (p[0] === 6) {
    const pos = ((p[1] | (p[2] << 8)) << 16) >> 16, t = [];
    if (pos !== 0x7fff) t.push(`position ${pos} samples`);
    if (p[3] !== 0xff) t.push(`zoom x${2 ** p[3]}`);
    return `HORIZONTAL set ${t.join(', ')}`;
  }
  return `CURSOR op ${p[0]}`;
}
export const describeKey = (p) => `UI_KEY ${KEY_NAME[p[0] | (p[1] << 8)] ?? p[0] | (p[1] << 8)}`;
const isWrite = (cmd, p) => cmd === CMD.CONFIG || cmd === CMD.UI_KEY || (cmd === CMD.AFE && p[0] >= 5) || (cmd === CMD.CURSOR && p[0] >= 6);
const describe = (cmd, p) => (cmd === CMD.CONFIG ? describeConfig(p) : cmd === CMD.CURSOR ? describeCursor(p) : cmd === CMD.AFE ? describeAfe(p) : cmd === CMD.UI_KEY ? describeKey(p) : CMD_NAME[cmd] || `0x${cmd.toString(16)}`);

class LoggedLink {
  constructor(link, hub) { this.link = link; this.hub = hub; }
  async request(head, cmd, payload, opts) {
    const t0 = performance.now(), origin = this.hub._origin;      // read synchronously: who started this request ('app', or 'agent' for the agent port)
    try {
      const r = await this.link.request(head, cmd, payload, opts);
      this.hub.logLink({ cmd, text: describe(cmd, payload), ms: performance.now() - t0, bytes: r.length, ok: true, write: isWrite(cmd, payload), poll: cmd === CMD.AFE && payload[0] === 0, origin });
      return r;
    } catch (e) {
      this.hub.logLink({ cmd, text: describe(cmd, payload), ms: performance.now() - t0, ok: false, error: String(e.message || e), write: isWrite(cmd, payload), poll: cmd === CMD.AFE && payload[0] === 0, origin });
      throw e;
    }
  }
}

export class Hub {
  constructor() {
    this.ls = new Map();
    this.link = null; this.scope = null; this.sim = false; this.simScope = null; this.deviceName = '';
    this.status = null; this.frame = null; this.seq = 0; this.noRecord = null;
    this.live = false; this.intervalMs = 500; this.busy = null; this.fetched = -1; this.lastState = -1;
    this.controlEnabled = false;
    this.hstate = null;                                // horizontal position, zoom window and hold-off of the display (horizontal.js), from STATUS
    this.vertical = null; this.vstate = null; this.vbase = null; this.vwatch = 0;   // vertical stage (vertical.js): the object, the last state, the state at the start of the session
    this.log = []; this.errors = 0; this.lastMs = 0;
    this.cursors = { t: { on: false, a: -200, b: 200 }, v: { on: false, a: -50, b: 50, ch: 0 } };
    this.tick = 0;
    // records: 'record' = every new record (live or replayed), 'frame' = the record the views show (the held one while a record is held)
    this.history = new HistoryStore();
    this.held = null; this.lastRecord = null; this.mode = 'live'; this.mark = null; this._origin = 'app';
  }

  on(ev, fn) { if (!this.ls.has(ev)) this.ls.set(ev, new Set()); this.ls.get(ev).add(fn); return () => this.ls.get(ev).delete(fn); }
  emit(ev, data) { for (const f of [...(this.ls.get(ev) || [])]) { try { f(data); } catch (e) { console.error(`hub listener ${ev}:`, e); } } }

  get connected() { return !!this.scope; }

  attach(link, { sim = false, simScope = null, name = '' } = {}) {
    this.link = link; this.scope = new Scope(new LoggedLink(link, this)); this.sim = sim; this.simScope = simScope; this.deviceName = name;
    this.status = null; this.frame = null; this.noRecord = null; this.fetched = -1; this.lastState = -1; this.errors = 0;
    this.controlEnabled = sim;
    this._attachVertical();
    this.emit('conn', { connected: true, sim, name });
  }
  async detach() {
    await this.pause();
    this.link = this.scope = this.simScope = null; this.sim = false; this.status = null; this.frame = null; this.noRecord = null; this.controlEnabled = false; this.vertical = null; this.vstate = null; this.vbase = null; this.hstate = null;
    this.emit('conn', { connected: false });
  }

  start() { if (this.live || !this.scope) return; this.live = true; this.emit('live', true); this._loop(); }
  /** Stops the loop and waits until the cycle in progress is done (diagnosis needs the link for itself). */
  async pause() { const was = this.live; this.live = false; if (was) this.emit('live', false); if (this.busy) await this.busy.catch(() => {}); }
  setInterval(ms) { this.intervalMs = ms; }

  async _loop() {
    while (this.live && this.scope) {
      const t0 = performance.now();
      await this.cycle();
      await new Promise((r) => setTimeout(r, Math.max(30, this.intervalMs - (performance.now() - t0))));
    }
  }

  /** One STATUS and, when the scope has a new record, one ACQUIRE. Never throws; a link error stops the loop and is emitted as 'error'. */
  cycle(origin = 'app') {
    if (!this.scope) return Promise.resolve();
    if (this.busy) return this.busy;
    const call = (fn) => { this._origin = origin; const p = fn(); this._origin = 'app'; return p; };
    this.busy = (async () => {
      try {
        const st = await call(() => this.scope.status());
        this.status = st; this.emit('status', st);
        await this._verticalFromStatus(st, call);
        this._horizontalFromStatus(st);
        const s = st.state;
        const newState = s !== this.lastState; this.lastState = s;
        // run and armed single: ask for a record; stopped or single done: only once after a change, then the held record stays on screen
        const want = s === 0 || s === 2 || newState || this.fetched !== st.records_total && !this.frame;
        if (want) {
          const rec = await call(() => this.scope.acquire({ timeoutMs: 1000 }));
          if (rec.ok) { this.noRecord = null; this.pushFrame(makeFrame(rec, st, ++this.seq)); } else { this.noRecord = rec; this.emit('norecord', rec); }
        }
      } catch (e) {
        this.errors++; this.live = false; this.emit('live', false); this.emit('error', e);
      } finally { this.busy = null; }
    })();
    return this.busy;
  }

  _horizontalFromStatus(st) {
    const h = st.horizontal, prev = this.hstate;
    if (!h) { if (prev) { this.hstate = null; this.emit('horizontal', { state: null, prev }); } return; }
    const s = hzDescribe({ position: h.position, zoom: h.zoom }, st.sample_period_ns || 1000, h.holdoff);
    this.hstate = s;
    if (!prev || prev.position !== s.position || prev.zoom !== s.zoom || prev.holdoff !== s.holdoff || prev.periodNs !== s.periodNs) this.emit('horizontal', { state: s, prev });
  }
  _horizontalGuard() {
    if (!this.scope) throw new Error('not connected');
    if (!this.controlEnabled) throw new Error('control is not enabled');
    if (!this.hstate) throw new Error('The scope does not report a horizontal position (old firmware: update otd).');
  }
  /** Sets the position (samples; the trigger point right of the screen centre) and / or the zoom index of the display window: a display setting of the scope, nothing is written to the FPGA.
   *  Throws an Error with the reason for a value the scope would refuse (nothing is sent then). Resolves to the new state. */
  async horizontalSet(patch, { origin = 'app' } = {}) {
    this._horizontalGuard();
    const r = hzPlan(this.hstate, patch);
    if (!r.ok) throw new Error(r.reason);
    this._origin = origin;
    const pr = this.scope.horizontalSet({ position: patch.position === undefined || patch.position === null ? undefined : r.position, zoom: patch.zoom === undefined || patch.zoom === null ? undefined : r.zoom });
    this._origin = 'app';
    const res = await pr;
    if (!res.ok) throw new Error(`The scope refused the horizontal setting (result ${res.result}).`);
    this._horizontalApply(res);
    return this.hstate;
  }
  _horizontalApply(res) {
    const prev = this.hstate, s = hzDescribe({ position: res.position, zoom: res.zoom }, res.periodNs, res.holdoff);
    this.hstate = s;
    this.emit('horizontal', { state: s, prev });
  }
  /** The knob: n codes (one pixel of the scope each, at least a sample; four codes are a detent) left (dir < 0) or right (dir > 0); stops at the ends of the record. */
  horizontalStep(dir, n = 1) {
    this._horizontalGuard();
    const cur = this.hstate;
    return this.horizontalSet({ position: Math.max(cur.min, Math.min(cur.max, cur.position + Math.sign(dir) * n * hzStep(cur.zoom))) });
  }
  /** The press of the knob: position 0 (the zoom stays). */
  async horizontalReset({ origin = 'app' } = {}) {
    this._horizontalGuard();
    this._origin = origin;
    const pr = this.scope.horizontalReset();
    this._origin = 'app';
    const res = await pr;
    if (!res.ok) throw new Error(`The scope refused the horizontal reset (result ${res.result}).`);
    this._horizontalApply(res);
    return this.hstate;
  }
  /** Trigger hold-off in clocks of 10 ns (10 .. 1e9 = 100 ns .. 10 s), through CONFIG: the registers 0x0a / 0x0b of the trigger. */
  async holdoffSet(clocks) {
    if (!Number.isInteger(clocks) || clocks < HOLD_MIN || clocks > HOLD_MAX) throw new Error('hold-off must be 100 ns .. 10 s (10 .. 1e9 clocks of 10 ns)');
    const r = await this.configure({ holdoff: clocks });
    if (!r.ok) throw new Error(`The scope refused the hold-off (code ${r.code}).`);
    if (this.hstate) { const prev = this.hstate; this.hstate = { ...prev, holdoff: clocks, holdoffNs: clocks * 10 }; this.emit('horizontal', { state: this.hstate, prev }); }   // the next STATUS says the same; the steps need it now
    return clocks;
  }
  holdoffStep(dir) { return this.holdoffSet(holdoffStep(this.hstate ? this.hstate.holdoff : 50, dir)); }

  _attachVertical() {
    this.vertical = new Vertical({ scope: this.scope, canWrite: () => this.controlEnabled, onChange: (e) => this.logLink({ cmd: CMD.AFE, text: e.text, ms: 0, ok: true, write: true, origin: 'app', summary: true }) });
    this.vstate = null; this.vbase = null;
  }
  /** The widgets that show the vertical stage call this; the live loop then also reads the gate (AFE op 0) every few seconds. Returns the function that ends it. */
  watchVertical() { this.vwatch++; return () => { this.vwatch--; }; }
  async _verticalFromStatus(st, call) {
    const v = this.vertical;
    if (!v) return;
    try {
      if (this.vwatch > 0 && !v.busy && (!v.gateT || Date.now() - v.gateT > 4000)) await call(() => v.readGate());
      this.vstate = v.fromStatus(st);
      if (!this.vbase) this.vbase = v.snapshotFrom(this.vstate);        // the settings the scope had when this page found it: what "Restore" goes back to
    } catch (e) { if (e instanceof VerticalError) { this.vstate = null; } else throw e; }
    this.emit('vertical', this.vstate);
  }
  /** Runs a vertical operation (a Vertical method) with the log, state and event handling. Errors are logged and re-thrown (VerticalError for the widgets). */
  async _vertical(label, fn) {
    if (!this.vertical) throw new VerticalError('Not connected.', 'unavailable');
    try {
      const r = await fn(this.vertical);
      const s = r && r.state;
      if (s) { this.vstate = s; this.emit('vertical', s); }
      this.lastState = -1; this.cycle();
      return r;
    } catch (e) {
      if (e instanceof VerticalError) {
        this.logLink({ cmd: CMD.AFE, text: `VERTICAL ${label} refused`, ms: 0, ok: false, error: `${e.kind}: ${e.message}`, write: true, origin: 'app', summary: true });
        if (e.state) { this.vstate = e.state; }
        this.emit('vertical', this.vstate); this.emit('verticalerror', e);
      }
      throw e;
    }
  }
  verticalSet(channel, change, opts) { return this._vertical(`CH${channel} ${Object.keys(change)[0]}`, (v) => v.set(channel, change, opts)); }
  verticalStep(channel, dir, opts) { return this._vertical(`CH${channel} V/div`, (v) => v.stepRange(channel, dir, opts)); }
  verticalRestore(snap = this.vbase) { return this._vertical('restore', (v) => v.restore(snap)); }
  verticalAutorange(channel, opts) { return this._vertical(`CH${channel} autorange`, (v) => v.autorange(channel, opts)); }
  /** Simulator only (not a link command): the gate state of the simulated front end ('open', 'closed', 'locked') and its relay quota. */
  async setSimGate(mode, relaysUsed) {
    const f = this.simScope && this.simScope.front;
    if (!f) return;
    if (mode) f.setMode(mode);
    if (relaysUsed !== undefined) f.fillRelays(relaysUsed);
    if (this.vertical) { await this.vertical.readGate(); }
    this.lastState = -1; await this.cycle();
  }

  /** A new record (from the scope, the history of the scope or a replay): stored in the browser history, announced as 'record', and shown unless a record is held. */
  pushFrame(f, { replay = false } = {}) {
    if (replay) { f.replay = true; if (f.status) { this.status = f.status; this.emit('status', f.status); } }
    this.lastRecord = f;
    this.history.add(f);
    this.emit('record', f);
    if (!this.held) { this.frame = f; this.emit('frame', f); }
    return f;
  }
  /** Shows a stored record in all views and keeps it there (live records keep arriving in the history but are not shown) until release(). */
  showFrame(f) {
    this.held = { ...f, shown: true };
    this.frame = this.held; this.emit('held', this.held); this.emit('frame', this.held);
  }
  release() {
    if (!this.held) return;
    this.held = null; this.frame = this.lastRecord; this.emit('held', null);
    if (this.frame) this.emit('frame', this.frame);
  }
  /** Scroll the scope views to a sample range {s0, s1} (in samples of the record); label for the tooltip. */
  jump(range) { this.emit('jump', range); }
  /** Marks a sample range in the scope views (a decoded field, an event); null removes it. */
  setMark(m) { this.mark = m; this.emit('mark', m); }
  /** Replay: stop the live loop and feed stored frames as records. */
  async beginReplay() { await this.pause(); this.mode = 'replay'; this.emit('mode', 'replay'); }
  endReplay() { this.mode = 'live'; this.emit('mode', 'live'); }

  /** Sends one CONFIG with the given fields (see buildConfig). Resolves to {ok, code}; code 1 = the scope refused a value. */
  async configure(fields, { origin = 'app' } = {}) {
    if (!this.scope) throw new Error('not connected');
    if (!this.controlEnabled) throw new Error('control is not enabled');
    this._origin = origin;
    const pr = this.scope.config(fields);
    this._origin = 'app';
    const code = await pr;
    if (code !== 0) this.emit('toast', { kind: 'bad', text: `The scope refused the setting (code ${code}).` });
    this.lastState = -1;
    this.cycle();
    return { ok: code === 0, code };
  }
  setMode(name) { return this.configure({ mode: MODES[name] }); }
  setTimebase(tb) { return this.configure({ tb: Math.max(TB_MIN, Math.min(TB_MAX, tb)) }); }
  setTrigger(o) { const f = { ...o }; if (typeof f.trigType === 'string') f.trigType = TRIG_TYPES[f.trigType]; return this.configure(f); }
  /** Presses any key of the panel (UI_KEY): the firmware decides what it does from the state the scope is in. Resolves to the firmware's answer (0 = done). */
  async pressKey(key) {
    if (!this.scope) throw new Error('not connected');
    if (!this.controlEnabled) throw new Error('control is not enabled');
    const code = await this.scope.uiKey(key);
    this.lastState = -1; this.cycle();
    return code;
  }
  setControlEnabled(v) { this.controlEnabled = !!v; this.emit('control', this.controlEnabled); }

  /** Simulator only (not a link command): switch the simulated signal and take its suggested time base and V/div. */
  setSimSource(name) {
    if (!this.simScope) return;
    this.simScope.setSource(name, true); this.lastState = -1; this.emit('simsource', name); this.cycle();
  }

  setCursors(patch) {
    if (patch.t) Object.assign(this.cursors.t, patch.t);
    if (patch.v) Object.assign(this.cursors.v, patch.v);
    this.emit('cursors', this.cursors);
  }

  logLink(e) {
    this.lastMs = e.ms; if (!e.ok) this.errors++;
    const polling = POLLING.has(e.cmd) || !!e.poll;
    // repeated requests of the live view are merged into one line with a counter; writes and errors are always listed
    const same = !e.write && e.ok ? this.log.slice(-8).reverse().find((l) => l.text === e.text && l.ok && l.origin === e.origin && l.polling === polling && (polling || l === this.log[this.log.length - 1])) : null;
    if (same) { same.count++; same.ms = e.ms; same.time = Date.now(); }
    else this.log.push({ ...e, polling, count: 1, time: Date.now() });
    if (this.log.length > MAX_LOG) this.log.splice(0, this.log.length - MAX_LOG);
    this.emit('log', this.log);
  }
  clearLog() { this.log = []; this.emit('log', this.log); }
}
