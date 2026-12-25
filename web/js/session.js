// Record and replay of a session (records plus the settings they were taken with). Pure parts (no DOM): the file format 'opentrace-session/1',
// its validation, the Recorder (collects the hub's records) and the Player (feeds stored records back through the hub with a clock that can be replaced in tests).
import { makeFrame, SAMPLES } from './frames.js';

export const SESSION_FORMAT = 'opentrace-session/1';
export const MAX_RECORDS = 2000;
export const MAX_FILE_BYTES = 40 * 1024 * 1024;
export const SPEEDS = [0.25, 0.5, 1, 2, 4, 8];

export function toB64(i8) {
  const u = new Uint8Array(i8.buffer, i8.byteOffset, i8.byteLength);
  let s = '';
  for (let i = 0; i < u.length; i += 8192) s += String.fromCharCode.apply(null, u.subarray(i, i + 8192));
  return btoa(s);
}
export function fromB64(text) {
  const s = atob(text), u = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) u[i] = s.charCodeAt(i);
  return new Int8Array(u.buffer);
}

const num = (v, d = 0) => (typeof v === 'number' && Number.isFinite(v) ? v : d);

/** The part of STATUS that a stored record needs to be displayed and measured again. */
export function statusSubset(st) {
  if (!st) return null;
  return { timebase: num(st.timebase), sample_period_ns: num(st.sample_period_ns), level: num(st.level), slope: num(st.slope), trigger_type: num(st.trigger_type), auto: num(st.auto), state: num(st.state),
    vert: Array.isArray(st.vert) ? st.vert.slice(0, 2).map((v) => ({ uv_per_count: num(v.uv_per_count), on: num(v.on, 1), range: num(v.range), probe: num(v.probe), coupling: num(v.coupling) })) : undefined };
}

/** Frame -> stored record; t0: time stamp (ms, Date.now() scale) of the start of the session. */
export function frameToRecord(frame, t0) {
  return { t: Math.max(0, Math.round((frame.time ?? Date.now()) - t0)), seq: frame.seq, triggered: !!frame.triggered, statusReg: frame.rec ? frame.rec.statusReg : 0,
    status: statusSubset(frame.status), ch1: toB64(frame.ch[0].counts), ch2: toB64(frame.ch[1].counts) };
}
/** Stored record -> frame, exactly as the live path builds it (makeFrame). */
export function recordToFrame(rec, seq = rec.seq) {
  const st = rec.status ? { ...rec.status } : null;
  const f = makeFrame({ ok: true, status: 0, statusReg: rec.statusReg || (rec.triggered ? 0x40 : 0), ch1: fromB64(rec.ch1), ch2: fromB64(rec.ch2) }, st, seq);
  f.time = rec.t;
  return f;
}

export function buildSession(records, { source = '', sim = false, settings = null, notes = '', version = '' } = {}) {
  return { format: SESSION_FORMAT, created: new Date().toISOString(), app: `OpenTrace Web ${version}`.trim(), source, sim: !!sim, settings, notes: String(notes).slice(0, 2000),
    samples: SAMPLES, count: records.length, durationMs: records.length ? records[records.length - 1].t : 0, records };
}

/** Checks a session file (text or object). Damaged records are dropped and listed in problems. Returns {ok, session, problems, dropped}. */
export function parseSession(input) {
  const problems = [];
  let obj = input;
  if (typeof input === 'string') {
    if (input.length > MAX_FILE_BYTES) return { ok: false, session: null, problems: [`file is larger than ${MAX_FILE_BYTES >> 20} MB`], dropped: 0 };
    try { obj = JSON.parse(input); } catch (e) { return { ok: false, session: null, problems: [`not valid JSON: ${e.message}`], dropped: 0 }; }
  }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return { ok: false, session: null, problems: ['not a session object'], dropped: 0 };
  if (typeof obj.format !== 'string' || !obj.format.startsWith('opentrace-session/')) return { ok: false, session: null, problems: ['not an OpenTrace session (format field missing)'], dropped: 0 };
  if (obj.format !== SESSION_FORMAT) problems.push(`session format ${obj.format} is newer than ${SESSION_FORMAT}; read as far as possible`);
  if (!Array.isArray(obj.records)) return { ok: false, session: null, problems: [...problems, 'no records list'], dropped: 0 };
  const records = []; let dropped = 0, last = 0;
  for (const [i, r] of obj.records.entries()) {
    if (records.length >= MAX_RECORDS) { problems.push(`more than ${MAX_RECORDS} records, the rest is ignored`); break; }
    try {
      if (!r || typeof r !== 'object' || typeof r.ch1 !== 'string' || typeof r.ch2 !== 'string') throw new Error('samples missing');
      if (r.ch1.length > 6000 || r.ch2.length > 6000) throw new Error('sample block too large');
      const a = fromB64(r.ch1), b = fromB64(r.ch2);
      if (a.length !== SAMPLES || b.length !== SAMPLES) throw new Error(`expected ${SAMPLES} samples per channel, got ${a.length} / ${b.length}`);
      const t = Math.max(last, num(r.t, last)); last = t;
      records.push({ t, seq: num(r.seq, records.length + 1), triggered: !!r.triggered, statusReg: num(r.statusReg), status: r.status && typeof r.status === 'object' ? statusSubset(r.status) : null, ch1: r.ch1, ch2: r.ch2 });
    } catch (e) { dropped++; if (dropped <= 3) problems.push(`record ${i + 1} dropped: ${e.message}`); }
  }
  if (dropped > 3) problems.push(`${dropped} records dropped in total`);
  if (!records.length) return { ok: false, session: null, problems: [...problems, 'no usable record in the file'], dropped };
  const session = { ...buildSession(records, { source: String(obj.source || '').slice(0, 60), sim: !!obj.sim, settings: obj.settings && typeof obj.settings === 'object' ? obj.settings : null, notes: typeof obj.notes === 'string' ? obj.notes : '' }),
    created: typeof obj.created === 'string' ? obj.created : '', app: typeof obj.app === 'string' ? obj.app.slice(0, 60) : '' };
  return { ok: true, session, problems, dropped };
}

/** Rough size of a session in bytes (the JSON text). */
export const sessionBytes = (records) => records.length * (2 * Math.ceil(SAMPLES * 4 / 3) + 420);

export class Recorder {
  /** hub: anything with on(ev, fn) -> off. opts: maxRecords, maxMs, onChange. */
  constructor(hub, { maxRecords = MAX_RECORDS, maxMs = 6 * 3600e3, onChange = () => {} } = {}) {
    Object.assign(this, { hub, maxRecords, maxMs, onChange });
    this.records = []; this.active = false; this.t0 = 0; this.off = null; this.settings = null; this.stoppedBy = '';
  }
  start() {
    if (this.active) return;
    this.records = []; this.t0 = 0; this.stoppedBy = ''; this.active = true;
    const st = this.hub.status;
    this.settings = st ? { timebase: st.timebase, slope: st.slope, level: st.level, trigger_type: st.trigger_type, auto: st.auto, vert: statusSubset(st).vert } : null;
    this.off = this.hub.on('record', (f) => this.add(f));
    this.onChange(this);
  }
  stop(why = '') { if (!this.active) return; this.active = false; this.stoppedBy = why; if (this.off) this.off(); this.off = null; this.onChange(this); }
  add(f) {
    if (!this.active || f.replay || f.shown) return false;
    const now = f.time ?? Date.now();
    if (!this.records.length) this.t0 = now;
    this.records.push(frameToRecord(f, this.t0));
    if (this.records.length >= this.maxRecords) this.stop(`limit of ${this.maxRecords} records reached`);
    else if (now - this.t0 >= this.maxMs) this.stop('time limit reached');
    this.onChange(this);
    return true;
  }
  get bytes() { return sessionBytes(this.records); }
  get durationMs() { return this.records.length ? this.records[this.records.length - 1].t : 0; }
  session(extra = {}) { return buildSession(this.records, { settings: this.settings, ...extra }); }
}

const realTimer = { setTimeout: (f, ms) => setTimeout(f, ms), clearTimeout: (h) => clearTimeout(h) };
export class Player {
  /** sink: {beginReplay(), endReplay(), pushFrame(frame, {replay})} (the hub). timer: {setTimeout, clearTimeout} (replaceable). */
  constructor(sink, records, { timer = realTimer, onChange = () => {}, minDelayMs = 15, maxDelayMs = 4000 } = {}) {
    Object.assign(this, { sink, records, timer, onChange, minDelayMs, maxDelayMs });
    this.index = -1; this.playing = false; this.speed = 1; this.loop = false; this.handle = null; this.began = false;
  }
  get length() { return this.records.length; }
  get durationMs() { return this.records.length ? this.records[this.records.length - 1].t : 0; }
  get timeMs() { return this.index >= 0 ? this.records[this.index].t : 0; }
  setSpeed(s) { this.speed = Math.max(0.25, Math.min(8, s)); this.onChange(this); }
  setLoop(v) { this.loop = !!v; this.onChange(this); }
  async _begin() { if (!this.began) { this.began = true; await this.sink.beginReplay(); } }
  /** Shows record i (clamped). */
  async seek(i) {
    await this._begin();
    this.index = Math.max(0, Math.min(this.records.length - 1, Math.floor(i)));
    this.sink.pushFrame(recordToFrame(this.records[this.index], this.index + 1), { replay: true });
    this.onChange(this);
  }
  async step(d) { this.pause(); return this.seek((this.index < 0 ? (d > 0 ? -1 : this.records.length) : this.index) + d); }
  async play() {
    if (this.playing || !this.records.length) return;
    this.playing = true; this.onChange(this);
    if (this.index < 0 || this.index >= this.records.length - 1) await this.seek(0); else await this._begin();
    this._schedule();
  }
  _schedule() {
    if (!this.playing) return;
    const cur = this.records[this.index], nxt = this.records[this.index + 1];
    if (!nxt && !this.loop) { this.pause(); return; }          // the last record is on the screen: done
    const gap = nxt ? nxt.t - cur.t : 0, delay = Math.max(this.minDelayMs, Math.min(this.maxDelayMs, gap / this.speed));
    this.handle = this.timer.setTimeout(() => this._tick(), delay);
  }
  async _tick() {
    this.handle = null;
    if (!this.playing) return;
    if (this.index >= this.records.length - 1) {
      if (this.loop) await this.seek(0); else { this.pause(); return; }
    } else await this.seek(this.index + 1);
    this._schedule();
  }
  pause() { if (this.handle !== null) this.timer.clearTimeout(this.handle); this.handle = null; if (this.playing) { this.playing = false; this.onChange(this); } }
  /** Stops and hands the views back to the live loop (the caller restarts it). */
  stop() { this.pause(); if (this.began) { this.began = false; this.sink.endReplay(); } this.index = -1; this.onChange(this); }
}

export function formatClock(ms) {
  const s = Math.max(0, ms) / 1000, m = Math.floor(s / 60);
  return `${m}:${(s - m * 60).toFixed(1).padStart(4, '0')}`;
}
