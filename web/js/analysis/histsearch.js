// Search over stored records in the browser: glitches, runts, low frequency, text in the decoded bus data. Pure functions (no DOM).
// Glitch: a pulse of one or two samples that crosses the middle level, or a single-sample spike beyond both neighbours.
// Runt: an excursion that leaves its plateau by more than a quarter of the swing but does not reach the other plateau.
import { findLevels, median } from '../bus/sigprep.js';
import { frameMeasure } from '../dsp.js';
import { decodeFrame } from '../bus/detect.js';

/** Single-sample or two-sample pulses (and spikes) of a channel. Returns [{s, width, amp, kind: 'glitch'}] (s in samples). */
export function findGlitches(counts, { maxWidth = 2 } = {}) {
  const x = counts, n = x.length, out = [], lv = findLevels(x);
  if (lv.bimodal && lv.usable) {
    // runs of the Schmitt-digitized signal: a run of at most maxWidth samples between two long runs of the other level
    const hi = lv.mid + 0.08 * lv.swing, lo = lv.mid - 0.08 * lv.swing, d = new Int8Array(n);
    let st = x[0] > lv.mid ? 1 : 0;
    for (let i = 0; i < n; i++) { if (x[i] > hi) st = 1; else if (x[i] < lo) st = 0; d[i] = st; }
    const runs = []; let a = 0;
    for (let i = 1; i <= n; i++) if (i === n || d[i] !== d[a]) { runs.push([a, i, d[a]]); a = i; }
    for (let k = 1; k + 1 < runs.length; k++) {
      const [s, e] = runs[k], w = e - s;
      if (w <= maxWidth && runs[k - 1][1] - runs[k - 1][0] >= 8 && runs[k + 1][1] - runs[k + 1][0] >= 8)
        out.push({ s, width: w, amp: Math.abs(x[s] - x[s - 1]), kind: 'glitch' });
    }
  }
  const minAmp = Math.max(8, 6 * lv.noise, lv.bimodal ? 0.2 * lv.swing : 0);
  for (let i = 1; i < n - 1; i++) {
    const a = x[i - 1], b = x[i], c = x[i + 1];
    const dev = Math.min(Math.abs(b - a), Math.abs(b - c));
    if ((b - a) * (b - c) > 0 && dev >= minAmp && Math.abs(a - c) <= Math.max(3, 0.15 * dev, 3 * lv.noise) && !out.some((g) => Math.abs(g.s - i) <= 2)) out.push({ s: i, width: 1, amp: Math.abs(b - (a + c) / 2), kind: 'glitch' });
  }
  return out.sort((p, q) => p.s - q.s);
}

/** Excursions that leave a plateau but do not reach the other one. Returns [{s, width, amp (counts), frac (of the swing), kind: 'runt'}]. */
export function findRunts(counts, { leave = 0.25, reach = 0.75 } = {}) {
  const x = counts, n = x.length, lv = findLevels(x), out = [];
  if (!(lv.bimodal && lv.usable)) return out;
  const sw = lv.swing, nl = (v) => (v - lv.low) / sw;             // normalised 0 = low plateau, 1 = high plateau
  let state = nl(x[0]) > 0.5 ? 1 : 0, start = -1, peak = 0;
  for (let i = 0; i < n; i++) {
    const v = nl(x[i]), dist = state ? 1 - v : v;                  // distance from the plateau we are on (0 = on it)
    if (start < 0) {
      if (dist > leave) { start = i; peak = dist; }
    } else {
      peak = Math.max(peak, dist);
      if (dist <= leave * 0.6) {
        if (peak < reach && peak >= leave && i - start >= 2) out.push({ s: start, width: i - start, amp: peak * sw, frac: peak, kind: 'runt' });
        start = -1;
      } else if ((state ? 1 - v : v) >= 1 - leave * 0.6) { state = 1 - state; start = -1; }
    }
  }
  return out;
}

export const searchGlitch = (frame, ch, o) => findGlitches(frame.ch[ch].counts, o).map((g) => ({ ...g, ch, label: `glitch ${g.width} sample${g.width > 1 ? 's' : ''}` }));
export const searchRunt = (frame, ch, o) => findRunts(frame.ch[ch].counts, o).map((g) => ({ ...g, ch, label: `runt ${Math.round(g.frac * 100)} %` }));
/** Hit when the frequency of the channel is measurable and below hz. */
export function searchFreqBelow(frame, ch, hz) {
  const f = frameMeasure(frame, ch).freq;
  return Number.isFinite(f) && f < hz ? [{ s: 0, width: 0, ch, kind: 'freq', value: f, label: `${+f.toPrecision(4)} Hz` }] : [];
}
/** Text of the decoded bus data of a frame (best decode, both channels considered), cached on the frame. */
export function frameBusText(frame) {
  if (!frame.cache.has('bustext')) {
    let txt = '';
    try { const r = decodeFrame(frame).best; if (r && r.confidence >= 0.4) txt = r.packets.map((p) => `${p.summary} ${p.bytes.map((b) => (b >= 32 && b < 127 ? String.fromCharCode(b) : ' ')).join('')}`).join('\n'); } catch (_) { txt = ''; }
    frame.cache.set('bustext', txt);
  }
  return frame.cache.get('bustext');
}
export function searchText(frame, ch, text) {
  const t = String(text || '').toLowerCase();
  if (!t) return [];
  return frameBusText(frame).toLowerCase().includes(t) ? [{ s: 0, width: 0, ch, kind: 'text', label: `text "${text}"` }] : [];
}

export const SEARCH_KINDS = [['glitch', 'Glitch'], ['runt', 'Runt'], ['freq', 'Frequency below (Hz)'], ['text', 'Text in bus data']];
export function searchFrame(frame, kind, ch, value) {
  if (kind === 'glitch') return searchGlitch(frame, ch);
  if (kind === 'runt') return searchRunt(frame, ch);
  if (kind === 'freq') return searchFreqBelow(frame, ch, parseSi(value));
  if (kind === 'text') return searchText(frame, ch, value);
  return [];
}
/** Number with an optional SI suffix (k, M, G, m, u). NaN if not a number. */
export function parseSi(v) {
  const m = /^\s*([+-]?\d*\.?\d+(?:e[+-]?\d+)?)\s*([pnuµmkMG]?)(?:Hz|s|V)?\s*$/.exec(String(v));
  if (!m) return NaN;
  return +m[1] * ({ p: 1e-12, n: 1e-9, u: 1e-6, µ: 1e-6, m: 1e-3, k: 1e3, M: 1e6, G: 1e9 }[m[2]] || 1);
}
/** Searches stored items ({id, frame}); yields to the event loop between chunks. Returns Map id -> hits. */
export async function searchItems(items, kind, ch, value, { onProgress = () => {}, cancelled = () => false, chunk = 6 } = {}) {
  const out = new Map();
  for (let i = 0; i < items.length; i++) {
    if (cancelled()) break;
    const hits = searchFrame(items[i].frame, kind, ch, value);
    if (hits.length) out.set(items[i].id, hits);
    if (i % chunk === chunk - 1) { onProgress(i + 1, items.length); await new Promise((r) => setTimeout(r, 0)); }
  }
  onProgress(items.length, items.length);
  return out;
}
export { median };
