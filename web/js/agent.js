// The agent port: window.opentraceAgent, a small API for an AI agent that drives this page. Calls go through the same guarded hub and scope
// as the user's clicks and are logged with origin 'agent'. Reads are always allowed; changing the scope (time base, trigger, RUN / STOP / SINGLE)
// needs the tick "Allow agent control" in the AI panel (off at every page load, never saved) and the scope's own control tick. No registers, no files.
import { explainState, SessionStats } from './explain.js';
import { MODES } from './protocol.js';
import { frameMeasure } from './dsp.js';

export class AgentPort {
  constructor(hub) {
    this.hub = hub; this.allowControl = false; this.calls = []; this.stats = new SessionStats(); this.listeners = new Set();
    this.stats.attach(hub);
  }
  onChange(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }
  setAllowControl(v) { this.allowControl = !!v; this._emit(); }
  _emit() { for (const f of this.listeners) f(this); }
  _note(name, args, ok, text) {
    this.calls.push({ time: Date.now(), name, args, ok, text }); if (this.calls.length > 100) this.calls.shift();
    // refused calls never reach the link, so they get their own line in the link log
    if (!ok) this.hub.logLink({ cmd: -1, text: `agent: ${name} refused (${text})`, ms: 0, ok: false, error: text, write: false, origin: 'agent' });
    this._emit();
  }
  _need(name, args) {
    if (!this.hub.connected) { this._note(name, args, false, 'not connected'); throw new Error('not connected'); }
    if (!this.allowControl) { this._note(name, args, false, 'the user has not allowed agent control'); throw new Error('agent control is not allowed (tick "Allow agent control" in the AI panel)'); }
    if (!this.hub.controlEnabled) { this._note(name, args, false, 'control is not enabled on the scope'); throw new Error('control is not enabled'); }
  }
  /** Plain-words state of the scope and the shown record (does not acquire). */
  explainState() {
    const h = this.hub, r = explainState({ status: h.status, frame: h.frame, connected: h.connected, sim: h.sim, stats: this.stats, mode: h.mode, held: !!h.held });
    this._note('explainState', {}, true, `${r.lines.length} lines`); return r;
  }
  getStatus() { const s = this.hub.status; this._note('getStatus', {}, true, s ? s.state_text : 'no status'); return s ? { ...s } : null; }
  /** Measurements of the shown record: ch 1, 2 or 'both'. */
  measure(ch = 'both') {
    const f = this.hub.frame;
    if (!f) { this._note('measure', { ch }, false, 'no record'); throw new Error('no record yet'); }
    const keys = ['vpp', 'vmax', 'vmin', 'mean', 'rms', 'freq', 'period', 'duty', 'rise', 'fall', 'edges'], out = {};
    for (const k of ch === 1 || ch === 'both' ? [0] : []) out.ch1 = pick(frameMeasure(f, k), keys, f.ch[k].unit);
    for (const k of ch === 2 || ch === 'both' ? [1] : []) out.ch2 = pick(frameMeasure(f, k), keys, f.ch[k].unit);
    this._note('measure', { ch }, true, Object.keys(out).join(', ')); return out;
  }
  /** Fetches one new record (ACQUIRE through the guarded link, logged as agent) and returns a summary. */
  async capture() {
    const h = this.hub;
    if (!h.connected) { this._note('capture', {}, false, 'not connected'); throw new Error('not connected'); }
    await h.cycle('agent');
    const f = h.lastRecord;
    this._note('capture', {}, true, f ? `record ${f.seq}` : 'no record');
    return f ? { seq: f.seq, triggered: f.triggered, samples: f.n, samplePeriodNs: f.dt * 1e9, measure: this.measure('both') } : null;
  }
  async setTimebase(tb) { this._need('setTimebase', { tb }); const r = await this.hub.configure({ tb: Math.max(9, Math.min(31, Math.round(tb))) }, { origin: 'agent' }); this._note('setTimebase', { tb }, r.ok, r.ok ? 'done' : `scope code ${r.code}`); return r; }
  async setTrigger(o = {}) {
    this._need('setTrigger', o);
    const f = { ...o }; if (typeof f.trigType === 'string') f.trigType = { edge: 0, pulse: 1, timeout: 4 }[f.trigType];
    const r = await this.hub.configure(f, { origin: 'agent' }); this._note('setTrigger', o, r.ok, r.ok ? 'done' : `scope code ${r.code}`); return r;
  }
  async setMode(name) {
    this._need('setMode', { name });
    if (!(name in MODES)) { this._note('setMode', { name }, false, 'unknown mode'); throw new Error('mode must be run, stop or single'); }
    const r = await this.hub.configure({ mode: MODES[name] }, { origin: 'agent' }); this._note('setMode', { name }, r.ok, r.ok ? 'done' : `scope code ${r.code}`); return r;
  }
  /** Names of the methods an agent may call (for a self-description). */
  get api() { return ['explainState', 'getStatus', 'measure', 'capture', 'setTimebase', 'setTrigger', 'setMode']; }
}
const pick = (m, keys, unit) => { const o = { unit }; for (const k of keys) o[k] = Number.isFinite(m[k]) ? m[k] : null; return o; };

/** Installs window.opentraceAgent (bound to the hub). Returns the port. */
export function installAgent(hub, win = globalThis) {
  const port = new AgentPort(hub); hub.agent = port;
  const api = {};
  for (const k of port.api) api[k] = (...a) => port[k](...a);
  api.allowed = () => port.allowControl;
  api.describe = () => ({ methods: port.api, controlAllowed: port.allowControl });
  win.opentraceAgent = Object.freeze(api);
  return port;
}
