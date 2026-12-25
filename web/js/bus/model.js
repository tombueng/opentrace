// What the bus widget shows from a decode: table rows, filter and search, statistics, the CAN ID table, the DMX universe, terminal text,
// and the exports (CSV, JSON, VCD). Pure functions and small classes; no DOM.
import { TRIG_INDEX } from '../frames.js';
import { hex2, asc } from './common.js';

/** Seconds relative to the trigger point of a sample position. */
export const secOf = (dt, s) => (s - TRIG_INDEX) * dt;

export function packetRows(result, dt) {
  return result.packets.map((p, i) => {
    const idTxt = p.kind === 'can' || p.kind === 'canfd' ? (p.id !== undefined ? `0x${p.id.toString(16).toUpperCase()}${p.ext ? 'x' : ''}` : '') : p.addr !== undefined ? `0x${hex2(p.addr)}` : p.id !== undefined && p.id !== null ? `0x${hex2(p.id)}` : '';
    return { n: i + 1, packet: p, t: secOf(dt, p.s), dur: (p.e - p.s) * dt, kind: p.kind, id: idTxt, dir: p.dir || '', len: p.bytes.length, bytes: p.bytes.map(hex2).join(' '),
      text: p.bytes.map(asc).join(''), summary: p.summary, errors: p.errors.join('; '), ok: p.errors.length === 0 };
  });
}

/** Filter terms (space separated, all must match): id=0x123  addr=0x48  byte=AA  text=hello  err  ok  or plain text (matches everything shown). */
export function matchRow(row, query) {
  const q = (query || '').trim();
  if (!q) return true;
  const hay = `${row.kind} ${row.id} ${row.dir} ${row.bytes} ${row.text} ${row.summary} ${row.errors}`.toLowerCase();
  for (const term of q.toLowerCase().split(/\s+/)) {
    const m = /^(id|addr|byte|bytes|text|dir)=(.*)$/.exec(term);
    if (term === 'err' || term === 'error') { if (row.ok) return false; }
    else if (term === 'ok') { if (!row.ok) return false; }
    else if (m) {
      const [, key, v] = m, num = (x) => (/^(0x)?[0-9a-f]+$/i.test(x) ? parseInt(x.replace(/^0x/i, ''), 16) : NaN);
      if (key === 'id' || key === 'addr') { const want = num(v), got = num((row.id || '').replace(/x$/i, '').toLowerCase()); if (!(want === got)) return false; }
      else if (key === 'byte' || key === 'bytes') { const seq = v.replace(/[^0-9a-f]/gi, '').toLowerCase().match(/../g) || []; if (!seq.length || !row.bytes.toLowerCase().includes(seq.join(' '))) return false; }
      else if (key === 'text') { if (!row.text.toLowerCase().includes(v)) return false; }
      else if (key === 'dir') { if (row.dir.toLowerCase() !== v) return false; }
    } else if (!hay.includes(term)) return false;
  }
  return true;
}
export const filterRows = (rows, q) => rows.filter((r) => matchRow(r, q));

export function busStats(result, frame) {
  const dt = frame.dt, packets = result.packets, n = frame.n, errTypes = {};
  let errs = 0, busy = 0;
  for (const p of packets) { if (p.errors.length) errs++; for (const e of p.errors) errTypes[e] = (errTypes[e] || 0) + 1; busy += Math.max(0, p.e - p.s); }
  const bytes = packets.reduce((a, p) => a + p.bytes.length, 0);
  return { packets: packets.length, errors: errs, errorTypes: errTypes, bytes, busLoadPct: Math.min(100, 100 * busy / n), recordMs: n * dt * 1e3, bitrate: result.params.bitrate || result.params.baud || result.params.sclHz || result.params.clockHz || null,
    firstT: packets.length ? secOf(dt, packets[0].s) : null, errorPct: packets.length ? 100 * errs / packets.length : 0 };
}

const CTRL = { 0: '␀', 7: '␇', 8: '␈', 9: '␉', 10: '␊', 13: '␍', 27: '␛', 127: '␡' };
/** Terminal lines of a UART / Modbus decode: [{t, text, parts: [{ch, ctrl}]}]; a line ends at LF (CR is shown as a mark). */
export function terminalLines(result, dt, { merge = true } = {}) {
  const lines = []; let cur = null;
  const chars = result.protocol === 'UART' && result.frames ? result.frames : null;
  const list = chars ? chars.map((f) => ({ t: f.t, b: f.byte, ok: f.ok })) : result.packets.flatMap((p) => p.fields.filter((f) => f.kind === 'data').map((f) => ({ t: f.s, b: f.value, ok: !f.err })));
  for (const c of list) {
    if (!cur) { cur = { t: secOf(dt, c.t), parts: [] }; lines.push(cur); }
    const ctrl = c.b < 32 || c.b === 127, shown = !c.ok ? '�' : ctrl ? (CTRL[c.b] || `\\x${hex2(c.b)}`) : String.fromCharCode(c.b);
    cur.parts.push({ ch: shown, ctrl: ctrl || !c.ok, err: !c.ok, b: c.b });
    if (c.b === 10 && merge) cur = null;
  }
  for (const l of lines) l.text = l.parts.map((p) => p.ch).join('');
  return lines;
}

/** Accumulates frames per ID: count, period (median), last data, per byte stable / changing and a bit-change heat map. */
export class CanIdTable {
  constructor() { this.ids = new Map(); this.batch = 0; }
  reset() { this.ids.clear(); this.batch = 0; }
  /** packets: CAN packets of one record. The period of an ID is the median time between two frames of that ID inside one record (records are not contiguous in time). */
  add(packets, dt) {
    this.batch++;
    for (const p of packets) {
      if (p.id === undefined || !p.ok) continue;
      const key = `${p.id}${p.ext ? 'x' : ''}`, t = p.s * dt;
      let e = this.ids.get(key);
      if (!e) { e = { key, id: p.id, ext: !!p.ext, fd: !!p.fd, count: 0, deltas: [], lastT: null, lastBatch: -1, last: null, prev: null, heat: [], changedAt: [] }; this.ids.set(key, e); }
      e.count++;
      if (e.lastBatch === this.batch && e.lastT !== null) { e.deltas.push(t - e.lastT); if (e.deltas.length > 64) e.deltas.shift(); }
      e.lastT = t; e.lastBatch = this.batch;
      e.prev = e.last; e.last = p.bytes.slice(); e.fd = e.fd || !!p.fd;
      if (e.prev) for (let i = 0; i < e.last.length; i++) {
        const x = (e.prev[i] ?? e.last[i]) ^ e.last[i];
        e.heat[i] = e.heat[i] || new Array(8).fill(0);
        for (let b = 0; b < 8; b++) if ((x >> b) & 1) e.heat[i][b]++;
        if (x) e.changedAt[i] = (e.changedAt[i] || 0) + 1;
      }
    }
  }
  /** rows: [{key, id, ext, count, period (s | null), last, bytes: [{v, changed (vs previous frame), state: 'stable' | 'changing' | 'new', heat[8]}]}] */
  rows() {
    return [...this.ids.values()].map((e) => {
      const d = e.deltas.slice().sort((a, b) => a - b);
      const period = d.length ? d[Math.floor(d.length / 2)] : null;
      const bytes = (e.last || []).map((v, i) => {
        const ch = e.changedAt[i] || 0, prevV = e.prev ? e.prev[i] : undefined;
        return { v, changed: prevV !== undefined && prevV !== v, state: e.count < 2 ? 'new' : ch === 0 ? 'stable' : 'changing', heat: e.heat[i] || new Array(8).fill(0) };
      });
      return { key: e.key, id: e.id, ext: e.ext, fd: e.fd, count: e.count, period, last: e.last, bytes };
    });
  }
}

/** 512 slots: last value, how many records ago it was seen and a history of the last values. */
export class DmxUniverse {
  constructor() { this.reset(); }
  reset() { this.value = new Array(512).fill(null); this.seen = new Array(512).fill(0); this.hist = Array.from({ length: 512 }, () => []); this.startCode = null; this.records = 0; this.frames = 0; }
  add(slots, startCode = 0) {
    this.records++; this.startCode = startCode;
    if (!slots.length) return;
    this.frames++;
    for (let i = 0; i < Math.min(512, slots.length); i++) { this.value[i] = slots[i]; this.seen[i] = this.records; const h = this.hist[i]; h.push(slots[i]); if (h.length > 200) h.shift(); }
  }
  get count() { let n = 0; for (const v of this.value) if (v !== null) n++; return n; }
  get highest() { for (let i = 511; i >= 0; i--) if (this.value[i] !== null) return i + 1; return 0; }
}

const csvCell = (v) => { const s = String(v ?? ''); return /[",\n;]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
export function rowsToCsv(rows) {
  const head = ['n', 'time_s', 'duration_s', 'protocol_kind', 'id_or_addr', 'dir', 'length', 'bytes_hex', 'text', 'summary', 'errors'];
  return `${head.join(',')}\n${rows.map((r) => [r.n, r.t.toExponential(6), r.dur.toExponential(4), r.kind, r.id, r.dir, r.len, r.bytes, r.text, r.summary, r.errors].map(csvCell).join(',')).join('\n')}\n`;
}
export function resultToJson(result, frame) {
  const dt = frame.dt;
  return { format: 'opentrace-bus/1', protocol: result.protocol, variant: result.variant, confidence: +result.confidence.toFixed(3), source: result.source, partial: result.partial, sampleRateHz: 1 / dt, timeOrigin: 'trigger point',
    params: Object.fromEntries(Object.entries(result.params).filter(([, v]) => v === null || ['number', 'string', 'boolean'].includes(typeof v) || (Array.isArray(v) && v.length < 600 && v.every((x) => typeof x === 'number')))),
    reasons: result.reasons, notes: result.notes,
    packets: result.packets.map((p, i) => ({ n: i + 1, kind: p.kind, time_s: secOf(dt, p.s), end_s: secOf(dt, p.e), summary: p.summary, ok: p.errors.length === 0, errors: p.errors, bytes: p.bytes, id: p.id ?? null, addr: p.addr ?? null, dir: p.dir ?? null,
      fields: p.fields.map((f) => ({ kind: f.kind, name: f.name, time_s: secOf(dt, f.s), end_s: secOf(dt, f.e), value: f.value, text: f.text, error: f.err || null })) })) };
}

const VCD_IDS = '!"#$%&\'()*+,-./0123456789:;<=>?@';
/** Sigrok-compatible VCD: 1 ns timescale, the digitized lines (as the decoder saw them), the decoded bit values, a frame marker and an error marker. */
export function toVcd(result, frame, preps = {}, { comment = 'OpenTrace Web' } = {}) {
  const pn = frame.dt * 1e9, ns = (s) => Math.round(s * pn), sig = [];
  const lineOf = (name, prep) => {
    if (!prep) return;
    const ev = [[0, prep.wave.init ? 1 : 0]];
    prep.wave.t.forEach((t, k) => ev.push([ns(t), prep.wave.edgeRising(k) ? 1 : 0]));
    sig.push({ name, ev });
  };
  lineOf('ch1', preps.ch1); lineOf('ch2', preps.ch2);
  const bitEv = [[0, 0]];
  for (const b of [...result.bits].sort((a, c) => a.s - c.s)) bitEv.push([ns(b.s), b.v ? 1 : 0]);
  if (bitEv.length > 1) sig.push({ name: 'bits', ev: bitEv });
  const fr = [[0, 0]], er = [[0, 0]];
  for (const p of result.packets) { fr.push([ns(p.s), 1], [ns(p.e), 0]); if (p.errors.length) er.push([ns(p.s), 1], [ns(p.e), 0]); }
  if (result.packets.length) sig.push({ name: 'frame', ev: fr });
  if (result.packets.some((p) => p.errors.length)) sig.push({ name: 'error', ev: er });
  const out = ['$date', `  ${comment}, ${result.protocol}`, '$end', '$version', '  OpenTrace Web bus decoder', '$end', '$timescale 1 ns $end', '$scope module opentrace $end'];
  sig.forEach((s, i) => out.push(`$var wire 1 ${VCD_IDS[i]} ${s.name} $end`));
  out.push('$upscope $end', '$enddefinitions $end');
  const all = [];
  sig.forEach((s, i) => { let last = null; for (const [t, v] of s.ev) { if (v !== last || t === 0) all.push([t, i, v]); last = v; } });
  all.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  out.push('#0', '$dumpvars');
  let cur = 0;
  for (const [t, i, v] of all) {
    if (t !== cur) { if (cur === 0) out.push('$end'); out.push(`#${t}`); cur = t; }
    out.push(`${v}${VCD_IDS[i]}`);
  }
  if (cur === 0) out.push('$end');
  return `${out.join('\n')}\n`;
}
/** Parses a VCD written by toVcd (and simple VCD in general): {timescale, vars: {name: id}, changes: [{t, name, v}]}. */
export function parseVcd(text) {
  const vars = {}, ids = {}, changes = [];
  let t = 0, scale = null, inDefs = true;
  for (const raw of text.split('\n')) {
    const line = raw.trim();
    if (inDefs) {
      let m;
      if ((m = /^\$timescale\s+(.+?)\s*\$end/.exec(line))) scale = m[1];
      else if ((m = /^\$var\s+\w+\s+\d+\s+(\S+)\s+(\S+)/.exec(line))) { vars[m[2]] = m[1]; ids[m[1]] = m[2]; }
      else if (line.startsWith('$enddefinitions')) inDefs = false;
    } else if (line.startsWith('#')) t = +line.slice(1);
    else if (/^[01xz]\S+$/.test(line)) changes.push({ t, name: ids[line.slice(1)], v: line[0] });
  }
  return { timescale: scale, vars, changes };
}
