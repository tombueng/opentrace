// Analysis of analog composite video (PAL and NTSC, luma only) in the records of the scope. Pure functions (no DOM); tested in tests/media_tests.js.
//   estimateLevels   sync tip, blanking level, white from the histogram of the record
//   findPulses       sync pulses (start, width), classified normal / equalising / broad
//   fitSlots         line frequency from the pulse times (all pulses lie on a grid of half lines)
//   parseVsync       field sync (broad pulses with equalising pulses before and after), field A or B, reference line
//   numberLines      line number inside the field for every normal pulse (from the field sync of the same record, or from a hint of a line trigger)
//   extractLine      one line resampled to the pixels of a picture row
//   ScanBuffer       slow scan: lines of many records collected into a picture, with coverage and age of every line
// The record is 4064 samples with dead time between records. Within one record the field sync is only found for a few percent of the records (the
// shorter the record in lines, the fewer), so a picture of a whole frame needs a line trigger or many records. Nothing here is real time.
import { NORMS } from './videosim.js';

const US = 1e-6;
const pct = (sorted, p) => sorted[Math.max(0, Math.min(sorted.length - 1, Math.floor(p * (sorted.length - 1))))];
const median = (a) => { if (!a.length) return NaN; const s = Float64Array.from(a).sort(); return s[s.length >> 1]; };

/** Levels of a video record in the unit of x: tip (sync tip), blank, white (99.5 %), sigma (noise, from the sample to sample differences). Returns null if x does not look like video.
 *  The sync tip is the lowest cluster of samples; the blanking level is the level 3.3 .. 4.4 us after the end of the low runs (the back porch, behind the burst), which
 *  does not depend on the picture. Without usable runs (sample period above about 1.5 us) the most frequent level above the tip is taken. */
export function estimateLevels(x, dt = 0) {
  const n = x.length, s = Float64Array.from(x).sort();
  const hi = pct(s, 0.995), tip = median(s.subarray(0, Math.max(3, Math.floor(0.025 * n))));
  const d = new Float64Array(n - 1); for (let i = 0; i < n - 1; i++) d[i] = Math.abs(x[i + 1] - x[i]);
  const sigma = Math.max(1e-9, median(d) * 1.05);
  const span = hi - tip;
  if (!(span > 12 * sigma)) return null;
  let blank = NaN;
  if (dt > 0 && dt < 1.3 * US) {
    const band = tip + Math.max(5 * sigma, 0.04 * span), vals = [], g0 = Math.round(3.3 * US / dt), g1 = Math.max(g0, Math.round(4.4 * US / dt));
    let i = 0;
    while (i < n) {
      if (x[i] >= band) { i++; continue; }
      let e = i; while (e < n && x[e] < band) e++;
      if (e < n && (e - i) * dt >= 0.8 * US && (e - i) * dt <= 40 * US && e + g1 < n) { const seg = Array.from(x.subarray(e + g0, e + g1 + 1)); vals.push(median(seg)); }
      i = e + 1;
    }
    if (vals.length >= 2) blank = median(vals);
  }
  if (!Number.isFinite(blank)) {
    const nb = 128, hist = new Float64Array(nb), lo0 = tip + Math.max(0.12 * span, 6 * sigma);
    for (let i = 0; i < n; i++) { const b = Math.floor((x[i] - tip) / span * (nb - 1)); if (b >= 0 && b < nb) hist[b]++; }
    let best = -1, bb = -1;
    for (let b = 1; b < nb - 1; b++) { const c = tip + (b + 0.5) / (nb - 1) * span; if (c < lo0) continue; const v = hist[b - 1] + hist[b] + hist[b + 1]; if (v > best) { best = v; bb = b; } }
    if (bb < 0) return null;
    blank = tip + (bb + 0.5) / (nb - 1) * span;
  }
  if (!(blank - tip > 5 * sigma)) return null;
  return { tip, blank, white: hi, sigma };
}

/** Sync pulses of a record. lv: levels (estimateLevels); dt: sample period in s. A pulse that is cut by the start or the end of the record is dropped.
 *  Returns [{t (start, s, at half height of the edge), w (width, s), kind 'normal' | 'eq' | 'broad', i (first sample)}]. */
export function findPulses(x, dt, lv) {
  const A = lv.blank - lv.tip, lo = lv.blank - 0.65 * A, hi = lv.blank - 0.35 * A, mid = lv.blank - 0.5 * A, n = x.length, out = [];
  let i = 0;
  while (i < n) {
    if (!(x[i] < lo)) { i++; continue; }
    let a = i; while (a > 0 && x[a - 1] < mid) a--;
    let e = i; while (e < n && x[e] < hi) e++;
    if (a === 0 || e >= n) { i = e + 1; continue; }
    let r = e; while (r - 1 > a && x[r - 1] >= mid) r--;
    const tf = (a - 1) + (x[a - 1] - mid) / (x[a - 1] - x[a]), tr = (r - 1) + (mid - x[r - 1]) / (x[r] - x[r - 1]), w = (tr - tf) * dt;
    if (w >= 0.8 * US && Number.isFinite(tf) && Number.isFinite(tr)) out.push({ t: tf * dt, w, kind: w < 3.5 * US ? 'eq' : w < 12 * US ? 'normal' : 'broad', i: a });
    i = e + 1;
  }
  return out;
}

/** Fits the grid of half lines to the pulses: every pulse starts at t0 + slot x h. Assigns pulse.slot (relative to the first pulse) and returns
 *  {h, lineHz, t0, rms (s, residual of the fit), n} or null when there are fewer than 3 pulses or no consistent spacing. */
export function fitSlots(p, dt) {
  if (p.length < 3) return null;
  const gaps = []; for (let k = 1; k < p.length; k++) gaps.push(p[k].t - p[k - 1].t);
  const half = gaps.filter((g) => g > 28 * US && g < 36 * US), full = gaps.filter((g) => g > 56 * US && g < 72 * US), m = median(gaps.filter((g) => g > 28 * US && g < 72 * US));
  let h0;
  if (Number.isFinite(m) && m < 48 * US && half.length) h0 = half.reduce((s, g) => s + g, 0) / half.length;
  else if (full.length) h0 = full.reduce((s, g) => s + g, 0) / full.length / 2;
  else if (half.length) h0 = half.reduce((s, g) => s + g, 0) / half.length;
  else return null;
  p[0].slot = 0;
  for (let k = 1; k < p.length; k++) {
    const q = (p[k].t - p[k - 1].t) / h0, r = Math.round(q);
    if (r < 1 || Math.abs(q - r) > 0.2) { for (const z of p) delete z.slot; return null; }
    p[k].slot = p[k - 1].slot + r;
  }
  let sx = 0, sy = 0, sxx = 0, sxy = 0; const m2 = p.length;
  for (const z of p) { sx += z.slot; sy += z.t; sxx += z.slot * z.slot; sxy += z.slot * z.t; }
  const den = m2 * sxx - sx * sx;
  if (den <= 0) return null;
  const h = (m2 * sxy - sx * sy) / den, t0 = (sy - h * sx) / m2;
  let e2 = 0; for (const z of p) { const r = z.t - (t0 + h * z.slot); e2 += r * r; }
  return { h, lineHz: 1 / (2 * h), t0, rms: Math.sqrt(e2 / m2), n: m2, dt };
}

/** Norm from the line frequency: {key, name, err (relative error of the line frequency), sure (the other norm is at least twice as far away and the error is below 0.35 %)}. */
export function normFromLineHz(f) {
  if (!(f > 0)) return null;
  const e = Object.values(NORMS).map((N) => ({ N, err: Math.abs(f - N.lineHz) / N.lineHz })).sort((a, b) => a.err - b.err);
  return { key: e[0].N.key, name: e[0].N.name, err: e[0].err, sure: e[0].err < 0.0035 && e[1].err > 2 * e[0].err };
}

const gapPre = { A: 1, B: 2 };                                          // slots between the last line before the field sync and its first pulse
/** Slots between the last equalising pulse after the field sync and the first line of the field. */
const gapPost = (N, f) => (N.key === 'pal' ? (f === 'A' ? 1 : 2) : (f === 'A' ? 2 : 1));

/** Field sync of a record with slots assigned. N: norm geometry (videosim NORMS entry).
 *  Returns {found, complete, field ('A' | 'B' | null), sRef (slot of line 0 of the field after the sync, or null), sFirst, sLast, nBroad, normBroad (norm suggested by the number of broad pulses, if all are visible), via} */
export function parseVsync(p, N) {
  const idx = p.map((q, i) => (q.kind === 'broad' ? i : -1)).filter((i) => i >= 0);
  if (!idx.length) return { found: false };
  // first group of consecutive broad pulses
  let g0 = idx[0], g1 = g0;
  for (const i of idx.slice(1)) { if (i === g1 + 1 && p[i].slot === p[g1].slot + 1) g1 = i; else break; }
  const cnt = g1 - g0 + 1, nP = N.nPulse;
  let normBroad = null, sB, sL;
  const first = g0 === 0, last = g1 === p.length - 1;
  if (cnt === 5 && !first && !last) normBroad = 'pal'; else if (cnt === 6 && !first && !last) normBroad = 'ntsc';
  if (cnt === nP) { sB = p[g0].slot; sL = p[g1].slot; }
  else if (cnt < nP && first && !last) { sL = p[g1].slot; sB = sL - nP + 1; }
  else if (cnt < nP && last && !first) { sB = p[g0].slot; sL = sB + nP - 1; }
  else return { found: true, complete: false, field: null, sRef: null, nBroad: cnt, normBroad, via: 'unclear' };
  const bySlot = new Map(p.map((q) => [q.slot, q]));
  let field = null, sRef = null, via = '';
  const post = [1, 2].map((g) => bySlot.get(sL + nP + g)).findIndex((q) => q && q.kind === 'normal');
  if (post >= 0) {
    const g = post + 1;
    field = N.key === 'pal' ? (g === 1 ? 'A' : 'B') : (g === 2 ? 'A' : 'B'); sRef = sL + nP + g; via = 'post';
  }
  const pre = [1, 2].findIndex((g) => { const q = bySlot.get(sB - nP - g); return q && q.kind === 'normal'; });
  if (pre >= 0) {
    const f2 = pre === 0 ? 'A' : 'B';
    if (field === null) { field = f2; sRef = sL + nP + gapPost(N, field); via = 'pre'; }
    else if (f2 !== field) via = 'inconsistent';
    else via = 'pre+post';
  }
  return { found: true, complete: field !== null, field, sRef, sFirst: sB, sLast: sL, nBroad: cnt, normBroad, via };
}

/** Line numbers of the normal pulses: sets pulse.field ('A' | 'B') and pulse.k (index of the line in its field, 0 = the first line after the field sync).
 *  By the field sync of the record (vs from parseVsync), or by hint {field, k, t (time of the triggered pulse, s), tol (s)} of a line trigger. Returns the number of numbered lines. */
export function numberLines(p, N, vs, hint = null) {
  for (const q of p) { q.field = null; q.k = null; }
  let cnt = 0;
  if (hint) {
    const cand = p.map((q, i) => ({ q, i })).filter(({ q }) => q.kind === 'normal').sort((a, b) => Math.abs(a.q.t - hint.t) - Math.abs(b.q.t - hint.t))[0];
    if (!cand || Math.abs(cand.q.t - hint.t) > (hint.tol ?? 3 * US)) return 0;
    const set = (q, k) => { if (k >= 0 && k < N[hint.field].lines) { q.field = hint.field; q.k = k; cnt++; } };
    set(cand.q, hint.k);
    for (let i = cand.i + 1; i < p.length && p[i].kind === 'normal' && p[i].slot - p[i - 1].slot === 2; i++) set(p[i], hint.k + (p[i].slot - cand.q.slot) / 2);
    for (let i = cand.i - 1; i >= 0 && p[i].kind === 'normal' && p[i + 1].slot - p[i].slot === 2; i--) set(p[i], hint.k - (cand.q.slot - p[i].slot) / 2);
    return cnt;
  }
  if (!vs || !vs.complete) return 0;
  const other = vs.field === 'A' ? 'B' : 'A', sPrevLast = vs.sFirst - N.nPulse - gapPre[vs.field];
  for (const q of p) {
    if (q.kind !== 'normal') continue;
    if (q.slot >= vs.sRef && (q.slot - vs.sRef) % 2 === 0) { const k = (q.slot - vs.sRef) / 2; if (k < N[vs.field].lines) { q.field = vs.field; q.k = k; cnt++; } }
    else if (q.slot <= sPrevLast && (sPrevLast - q.slot) % 2 === 0) { const k = N[other].lines - 1 - (sPrevLast - q.slot) / 2; if (k >= 0) { q.field = other; q.k = k; cnt++; } }
  }
  return cnt;
}

const avgOver = (x, dt, a, b) => {                                       // mean of x over the time span [a, b) in s, samples taken as point values (linear), box average
  const i0 = Math.max(0, Math.ceil(a / dt - 1e-9)), i1 = Math.min(x.length - 1, Math.floor(b / dt - 1e-9));
  if (i1 < i0) { const i = Math.max(0, Math.min(x.length - 1, Math.round((a + b) / 2 / dt))); return x[i]; }
  let s = 0; for (let i = i0; i <= i1; i++) s += x[i];
  return s / (i1 - i0 + 1);
};
const medOver = (x, dt, a, b) => { const i0 = Math.max(0, Math.ceil(a / dt - 1e-9)), i1 = Math.min(x.length - 1, Math.floor(b / dt - 1e-9)); if (i1 < i0) return NaN; return median(Array.from(x.subarray(i0, i1 + 1))); };

/** Level measurements around the sync pulse q: {tip, blank (back porch after the burst), syncAmp, burstRms, burstPresent (false when it cannot be resolved: fewer than 4 samples in the burst window,
 *  sample period above about 0.45 us), burstResolvable, burstPp (about, from the RMS), white (95 % of the active part)}, in the unit of x. */
export function measureLine(x, dt, q, N, lv) {
  const t0 = q.t, wEnd = t0 + q.w;
  const tip = medOver(x, dt, t0 + 0.9 * US, wEnd - 0.5 * US), blankBP = medOver(x, dt, wEnd + 3.3 * US, wEnd + 4.4 * US), blankFP = medOver(x, dt, t0 - 1.3 * US, t0 - 0.3 * US);
  const blank = Number.isFinite(blankBP) ? blankBP : blankFP;
  let burstRms = NaN, noise = lv ? lv.sigma : 0;
  const b0 = wEnd + 1.1 * US, b1 = wEnd + 2.9 * US, i0 = Math.max(0, Math.ceil(b0 / dt)), i1 = Math.min(x.length - 1, Math.floor(b1 / dt)), burstSamples = Math.max(0, i1 - i0 + 1);
  if (i1 >= i0 && Number.isFinite(blank)) { let s = 0; for (let i = i0; i <= i1; i++) s += (x[i] - blank) ** 2; burstRms = Math.sqrt(s / (i1 - i0 + 1)); }
  const syncAmp = Number.isFinite(tip) && Number.isFinite(blank) ? blank - tip : NaN;
  const burstResolvable = burstSamples >= 4, burstPresent = burstResolvable && Number.isFinite(burstRms) && burstRms > Math.max(3.5 * noise, 0.12 * (lv ? lv.blank - lv.tip : syncAmp));
  const a0 = t0 + N.activeStartUs * US, a1 = a0 + N.activeLenUs * US, j0 = Math.max(0, Math.ceil(a0 / dt)), j1 = Math.min(x.length - 1, Math.floor(a1 / dt));
  let white = NaN;
  if (j1 > j0 + 3) { const seg = Float64Array.from(x.subarray(j0, j1 + 1)).sort(); white = pct(seg, 0.95); }
  return { tip, blank, syncAmp, burstRms, burstPresent, burstResolvable, burstSamples, burstPp: burstPresent ? 2 * Math.SQRT2 * burstRms : 0, white, noise };
}

/** IRE (NTSC) or percent of the white level (PAL) of a sample value, from the measured sync amplitude and blanking level. */
export const toIre = (v, blank, syncAmp, N) => (v - blank) / syncAmp * -N.syncIre;
/** Luma 0 .. 1 from IRE / percent (NTSC: black is at 7.5 IRE). */
export const lumaOf = (ire, N) => Math.max(0, Math.min(1, N.key === 'ntsc' ? (ire - 7.5) / 92.5 : ire / 100));

/** The picture part of the line starting at sync pulse q, as W values (luma 0 .. 1, box average per pixel) or null when the line is not completely inside the record.
 *  ire: if set, the values are in IRE / percent instead. */
export function extractLine(x, dt, q, N, m, W, { ire = false } = {}) {
  const a0 = q.t + N.activeStartUs * US, a1 = a0 + N.activeLenUs * US;
  if (!(Number.isFinite(m.blank) && Number.isFinite(m.syncAmp) && m.syncAmp > 0) || a0 < 0 || a1 > (x.length - 1) * dt) return null;
  const out = new Float32Array(W), px = (a1 - a0) / W;
  for (let j = 0; j < W; j++) {
    const v = avgOver(x, dt, a0 + j * px, a0 + (j + 1) * px), r = toIre(v, m.blank, m.syncAmp, N);
    out[j] = ire ? r : lumaOf(r, N);
  }
  return out;
}

/** Moving average over n samples (n <= 1: the signal itself), same length, centred. */
export function boxcar(x, n) {
  if (n <= 1) return x;
  n = Math.min(n, 7) | 1;
  const h = n >> 1, y = new Float64Array(x.length);
  for (let i = 0; i < x.length; i++) { let a = 0, c = 0; for (let j = Math.max(0, i - h); j <= Math.min(x.length - 1, i + h); j++) { a += x[j]; c++; } y[i] = a / c; }
  return y;
}

/** The line as a curve for the line view: IRE / percent from 2 us before the sync pulse to 66 us after it. Returns {ire (Float32Array), t0 (s relative to the pulse start), dt} or null. */
export function lineWave(x, dt, q, N, m) {
  if (!(Number.isFinite(m.blank) && m.syncAmp > 0)) return null;
  const a = Math.ceil((q.t - 2 * US) / dt), b = Math.floor((q.t + 66 * US) / dt);
  if (a < 0 || b > x.length - 1 || b <= a) return null;
  const ire = new Float32Array(b - a + 1);
  for (let i = a; i <= b; i++) ire[i - a] = toIre(x[i], m.blank, m.syncAmp, N);
  return { ire, t0: a * dt - q.t, dt };
}

/** The whole analysis of a record.
 *  x: samples (counts or volts), dt: s. opts: norm ('auto' | 'pal' | 'ntsc': geometry to use), hint (line trigger: {field, k, t}), width (pixels per line, default 320).
 *  Returns {ok, reason, levels, pulses, grid ({h, lineHz, ...}), norm ({key, name, err, sure, forced}), vsync, numbered (count), lines: [{pulse, field, k, m (measureLine), luma (Float32Array W) | null}]}. */
export function analyzeRecord(x, dt, opts = {}) {
  const W = opts.width || 320, res = { ok: false, reason: '', levels: null, pulses: [], grid: null, norm: null, vsync: { found: false }, numbered: 0, lines: [] };
  if (dt > 1.25 * US) { res.reason = `sample period ${(dt * 1e6).toFixed(2)} us is too long: the 2.3 us equalising pulses need 1 us or less (time base 100 us/div or faster)`; return res; }
  const lv = estimateLevels(x, dt);
  if (!lv) { res.reason = 'no video signal: no sync tip below a blanking level'; return res; }
  res.levels = lv;
  const p = findPulses(boxcar(x, Math.round(0.5 * US / dt)), dt, lv);          // a short moving average against noise (not for coarse sampling: the narrow equalising pulses must survive)
  res.pulses = p;
  const normals = p.filter((q) => q.kind === 'normal').length;
  if (p.length < 3) { res.reason = `only ${p.length} sync pulse(s) in the record: time base too fast or no sync`; return res; }
  const grid = fitSlots(p, dt);
  if (!grid) { res.reason = 'sync pulses do not lie on a line grid'; return res; }
  res.grid = grid;
  const nf = normFromLineHz(grid.lineHz);
  res.norm = { ...nf, forced: false };
  let key = nf.key;
  if (opts.norm === 'pal' || opts.norm === 'ntsc') { key = opts.norm; res.norm = { ...nf, key, name: NORMS[key].name, forced: true, sure: nf.key === key && nf.sure }; }
  const N = NORMS[key];
  const vs = parseVsync(p, N);
  if (vs.normBroad && !res.norm.forced && vs.normBroad !== nf.key && !nf.sure) { res.norm = { key: vs.normBroad, name: NORMS[vs.normBroad].name, err: nf.err, sure: false, forced: false, byBroad: true }; }
  res.vsync = vs;
  const N2 = NORMS[res.norm.key];
  if (N2 !== N) { const vs2 = parseVsync(p, N2); res.vsync = vs2; }
  const hint = opts.hint ? { ...opts.hint, t: opts.hint.t } : null;
  res.numbered = numberLines(p, N2, res.vsync, hint);
  res.ok = normals > 0;
  if (!normals) res.reason = 'no normal line sync in the record';
  for (const q of p) {
    if (q.kind !== 'normal') continue;
    const m = measureLine(x, dt, q, N2, lv), luma = extractLine(x, dt, q, N2, m, W);
    res.lines.push({ pulse: q, field: q.field, k: q.k, m, luma, wave: lineWave(x, dt, q, N2, m) });
  }
  return res;
}

/** Collects lines of many records into a picture. A line is identified by (field, k); a newer capture replaces an older one. */
export class ScanBuffer {
  constructor(normKey = 'pal', width = 320) { this.setNorm(normKey, width); }
  setNorm(key, width = this.width) { this.N = NORMS[key]; this.width = width; this.reset(); }
  reset() { this.lines = new Map(); this.records = 0; this.numberedRecords = 0; this.linesSeen = 0; }
  _key(field, k) { return (field === 'A' ? 0 : 1) * 1024 + k; }
  /** Adds the numbered lines of an analysis (analyzeRecord, with the same width). now: time stamp in ms. Returns the number of lines stored. */
  add(an, now = Date.now()) {
    this.records++;
    let c = 0;
    for (const L of an.lines) { this.linesSeen++; if (L.k === null || !L.luma || L.luma.length !== this.width) continue; this.lines.set(this._key(L.field, L.k), { luma: L.luma, t: now, m: L.m, wave: L.wave }); c++; }
    if (c) this.numberedRecords++;
    return c;
  }
  rowOf(field, k) { const N = this.N, r = 2 * (k - N.activeFirst) + N.rowOffset[field]; return r >= 0 && r < 2 * N.activeLines ? r : -1; }
  get height() { return 2 * this.N.activeLines; }
  get(field, k) { return this.lines.get(this._key(field, k)) || null; }
  /** {captured (lines of the field grid, picture and blanking), total (norm: 625 / 525), picture (captured picture lines), pictureTotal (576 / 480), coverage (picture, 0 .. 1), newestMs, oldestMs} */
  stats(now = Date.now()) {
    const N = this.N; let picture = 0, newest = Infinity, oldest = 0;
    for (const [key, v] of this.lines) { const field = key < 1024 ? 'A' : 'B', k = key % 1024; if (this.rowOf(field, k) >= 0) picture++; newest = Math.min(newest, now - v.t); oldest = Math.max(oldest, now - v.t); }
    return { captured: this.lines.size, total: N.lines, picture, pictureTotal: this.height, coverage: picture / this.height, newestMs: this.lines.size ? newest : null, oldestMs: this.lines.size ? oldest : null, records: this.records, numberedRecords: this.numberedRecords };
  }
  /** RGBA picture (width x height). Lines that were never captured are `empty` (r, g, b); older lines are paler: fully visible when new, down to 25 % after ageMs.
   *  fields: 'both' | 'A' | 'B' (a field that is not shown leaves its rows empty). */
  render(now = Date.now(), { ageMs = 30000, empty = [26, 32, 40], fields = 'both' } = {}) {
    const W = this.width, H = this.height, data = new Uint8ClampedArray(W * H * 4);
    for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) { const o = (y * W + x) * 4; data[o] = empty[0]; data[o + 1] = empty[1]; data[o + 2] = empty[2]; data[o + 3] = 255; }
    for (const [key, v] of this.lines) {
      const field = key < 1024 ? 'A' : 'B', k = key % 1024, r = this.rowOf(field, k);
      if (r < 0 || (fields !== 'both' && fields !== field)) continue;
      const a = Math.max(0.25, 1 - 0.75 * Math.min(1, (now - v.t) / ageMs));
      for (let x = 0; x < W; x++) { const g = v.luma[x] * 255, o = (r * W + x) * 4; data[o] = empty[0] + (g - empty[0]) * a; data[o + 1] = empty[1] + (g - empty[1]) * a; data[o + 2] = empty[2] + (g - empty[2]) * a; }
    }
    return { width: W, height: H, data };
  }
}
