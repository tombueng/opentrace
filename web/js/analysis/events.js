// Event detection per record for the event table: glitch, runt, ringing and bus error frames. Pure (no DOM, except through decodeFrame, which is pure too).
import { findGlitches, findRunts } from './histsearch.js';
import { findLevels, prepare } from '../bus/sigprep.js';
import { decodeFrame } from '../bus/detect.js';
import { TRIG_INDEX } from '../frames.js';

export const EVENT_TYPES = [['glitch', 'Glitch'], ['runt', 'Runt'], ['ringing', 'Ringing'], ['error', 'Bus error']];

/** Ringing after edges: the signal overshoots its plateau by at least minPct of the swing and comes back through it. [{s, width, pct, kind: 'ringing'}] */
export function findRinging(counts, { minPct = 12, span = 120 } = {}) {
  const lv = findLevels(counts), out = [];
  if (!(lv.bimodal && lv.usable)) return out;
  const p = prepare(counts, 1, { levels: lv }), t = p.edges.t, r = p.edges.rising, x = counts, sw = lv.swing;
  for (let k = 0; k < t.length; k++) {
    const i0 = Math.ceil(t[k]) + 1, i1 = Math.min(x.length, k + 1 < t.length ? Math.floor(t[k + 1]) : x.length, i0 + span);
    if (i1 - i0 < 6) continue;
    const plateau = r[k] ? lv.high : lv.low, sgn = r[k] ? 1 : -1;
    let pk = -Infinity, pi = i0;
    for (let i = i0; i < i1; i++) { const d = sgn * (x[i] - plateau); if (d > pk) { pk = d; pi = i; } }
    let back = Infinity;
    for (let i = pi; i < i1; i++) back = Math.min(back, sgn * (x[i] - plateau));
    const pct = Math.max(pk, -back) / sw * 100;
    if (pk / sw * 100 >= minPct && -back / sw * 100 >= minPct * 0.4) out.push({ s: Math.round(t[k]), width: i1 - i0, pct, kind: 'ringing' });
  }
  return out;
}

/** All events of one frame: [{type, ch, s, width, size (text), pct?}]. opts: {types: Set, busErrors: bool, ringPct}. */
export function detectEvents(frame, { types = new Set(['glitch', 'runt', 'ringing', 'error']), busErrors = true, ringPct = 12 } = {}) {
  const out = [];
  for (let ch = 0; ch < 2; ch++) {
    if (!frame.ch[ch].on) continue;
    const c = frame.ch[ch].counts, vpc = frame.ch[ch].vpc, vol = (cnt) => (vpc ? `${+(cnt * vpc).toPrecision(3)} V` : `${Math.round(cnt)} cnt`);
    if (types.has('glitch')) for (const g of findGlitches(c)) out.push({ type: 'glitch', ch, s: g.s, width: g.width, size: `${g.width} sample${g.width > 1 ? 's' : ''}, ${vol(g.amp)}` });
    if (types.has('runt')) for (const g of findRunts(c)) out.push({ type: 'runt', ch, s: g.s, width: g.width, size: `${Math.round(g.frac * 100)} % of the swing` });
    if (types.has('ringing')) for (const g of findRinging(c, { minPct: ringPct })) out.push({ type: 'ringing', ch, s: g.s, width: g.width, size: `${g.pct.toFixed(0)} % of the swing` });
  }
  if (types.has('error') && busErrors) {
    let r = null;
    try { r = decodeFrame(frame).best; } catch (_) { r = null; }
    const structural = r && r.confidence >= 0.3 && ['CAN', 'CAN FD', 'LIN', 'Modbus'].includes(r.protocol) && r.packets.some((p) => p.errors.some((x) => /CRC|stuff|checksum|parity/i.test(x)));
    if (r && (r.confidence >= 0.5 || structural)) for (const p of r.packets) if (p.errors.length) out.push({ type: 'error', ch: r.source === 'ch2' ? 1 : 0, s: p.s, width: Math.max(1, p.e - p.s), size: `${r.protocol}: ${p.errors[0]}` });
  }
  return out.sort((a, b) => a.s - b.s);
}

/** CSV text of event rows [{n, type, ch, tRel (s), tAbs (ms), size}]. */
export function eventsCsv(rows) {
  const q = (v) => { const s = String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  return `n,type,channel,time_rel_trigger_s,time_iso,detail\n${rows.map((r) => [r.n, r.type, `CH${r.ch + 1}`, r.tRel.toExponential(6), new Date(r.tAbs).toISOString(), r.size].map(q).join(',')).join('\n')}${rows.length ? '\n' : ''}`;
}
export const eventTime = (frame, s) => (s - TRIG_INDEX) * frame.dt;
