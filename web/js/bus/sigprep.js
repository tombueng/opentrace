// Signal preparation for the bus decoders: despike, levels, Schmitt trigger, sub-sample edges, bit-time estimate.
// Port of tools/analysis/signal.py (same algorithms, same constants) so that the browser and the Python library give the same results.
// Times are in samples (float) unless a name ends in Ns. Pure functions, no DOM.

export const MIN_SWING = 20;            // counts (0.8 div): below this a record has no usable edges

/** numpy.rint: round half to even. */
export function rint(x) { const r = Math.round(x); return Math.abs(x - Math.trunc(x)) === 0.5 && r % 2 !== 0 ? r - 1 : r; }

/** numpy.percentile (linear) of an unsorted array. */
export function pct(a, p) {
  const s = Float64Array.from(a).sort();
  if (!s.length) return NaN;
  const pos = (s.length - 1) * p / 100, lo = Math.floor(pos), hi = Math.ceil(pos);
  return s[lo] + (s[hi] - s[lo]) * (pos - lo);
}
export const median = (a) => pct(a, 50);
const mean = (a) => { let s = 0; for (const v of a) s += v; return a.length ? s / a.length : NaN; };
const std = (a) => { const m = mean(a); let s = 0; for (const v of a) s += (v - m) ** 2; return a.length ? Math.sqrt(s / a.length) : NaN; };
export { mean, std };

/** Removes single-sample outliers (a plateau with one wrong sample); extrema next to an edge stay. */
export function despike(x) {
  const n = x.length, y = Float64Array.from(x);
  for (let i = 1; i < n - 1; i++) {
    const a = x[i - 1], b = x[i], c = x[i + 1], lo = Math.min(a, c), hi = Math.max(a, c);
    const dev = Math.min(Math.abs(b - a), Math.abs(b - c));
    if ((b > hi || b < lo) && Math.abs(a - c) <= Math.max(0.5 * dev, 3.0)) y[i] = Math.min(Math.max(b, lo), hi);
  }
  return y;
}

/** Robust white-noise estimate in counts (4th difference and MAD). */
export function noiseRms(x) {
  const n = x.length;
  if (n < 8) return 0;
  const d = new Float64Array(n - 4);
  for (let i = 0; i < n - 4; i++) d[i] = x[i] - 4 * x[i + 1] + 6 * x[i + 2] - 4 * x[i + 3] + x[i + 4];
  const m = median(d), dev = d.map((v) => Math.abs(v - m));
  return 1.4826 * median(dev) / Math.sqrt(70);
}

/** Low / high plateau levels: the two largest histogram peaks at least minSep counts apart; bimodal = two plateaus hold most samples. */
export function findLevels(x, minSep = 20) {
  const xd = despike(x), n = xd.length, noise = noiseRms(x);
  const hist = new Float64Array(256), xi = new Int32Array(n);
  for (let i = 0; i < n; i++) { const k = Math.min(255, Math.max(0, rint(xd[i]) + 128)); xi[i] = k; hist[k]++; }
  const sm = new Float64Array(256);
  for (let i = 0; i < 256; i++) { let s = 0; for (let j = i - 2; j <= i + 2; j++) if (j >= 0 && j < 256) s += hist[j]; sm[i] = s; }
  let p1 = 0; for (let i = 1; i < 256; i++) if (sm[i] > sm[p1]) p1 = i;
  const half = Math.max(4, rint(2.5 * noise)), sep = Math.max(minSep, 2 * half + 1);
  let p2 = 0, best = -1;
  for (let i = 0; i < 256; i++) { const v = Math.abs(i - p1) >= sep ? sm[i] : 0; if (v > best) { best = v; p2 = i; } }
  const lo = Math.min(p1, p2), hi = Math.max(p1, p2);
  const frac = (p) => { let s = 0; for (let i = Math.max(0, p - half); i <= Math.min(255, p + half); i++) s += hist[i]; return s / n; };
  const fLo = frac(lo), fHi = frac(hi);
  const bimodal = best > 0 && fLo + fHi >= 0.55 && Math.min(fLo, fHi) >= 0.005;
  let low, high;
  if (bimodal) {
    const sel = (p) => { const v = []; for (let i = 0; i < n; i++) if (Math.abs(xi[i] - p) <= half + 2) v.push(xd[i]); return v; };
    low = median(sel(lo)); high = median(sel(hi));
  } else { low = pct(xd, 1); high = pct(xd, 99); }
  return { low, high, noise, bimodal, fracLow: bimodal ? fLo : 0, fracHigh: bimodal ? fHi : 0, mid: (low + high) / 2, swing: high - low, usable: high - low >= MIN_SWING };
}

/** Schmitt trigger. hyst is the total band as a fraction of the swing. Returns Uint8Array (1 = high). */
export function digitize(x, low, high, hyst = 0.16, minHalf = 0) {
  const mid = (low + high) / 2;
  let half = Math.max(0.5 * hyst * (high - low), minHalf);
  half = Math.min(half, 0.45 * (high - low));
  const n = x.length, out = new Uint8Array(n);
  let last = 0;
  for (let i = 0; i < n; i++) {
    if (x[i] > mid + half) last = 1; else if (x[i] < mid - half) last = -1;
    out[i] = last ? (last > 0 ? 1 : 0) : (x[i] > mid ? 1 : 0);
  }
  return out;
}

/** Sub-sample interpolated mid-level crossings for every switch of the digital signal: {t: number[], rising: boolean[]}. */
export function findEdges(x, dig, mid) {
  const ts = [], rs = [];
  for (let i = 1; i < dig.length; i++) {
    if (dig[i] === dig[i - 1]) continue;
    const rising = !!dig[i];
    let j = i - 1, steps = 0, ok;
    if (rising) { while (j > 0 && x[j] >= mid && steps < 64) { j--; steps++; } ok = x[j] < mid && mid <= x[j + 1]; }
    else { while (j > 0 && x[j] <= mid && steps < 64) { j--; steps++; } ok = x[j] > mid && mid >= x[j + 1]; }
    ts.push(ok && x[j + 1] !== x[j] ? j + (mid - x[j]) / (x[j + 1] - x[j]) : i - 0.5); rs.push(rising);
  }
  const idx = ts.map((_, i) => i).sort((a, b) => ts[a] - ts[b] || a - b);
  return { t: idx.map((i) => ts[i]), rising: idx.map((i) => rs[i]) };
}

/** Piecewise-constant logic waveform given by its edge times; level(t) at any time. */
export class Wave {
  constructor(init, t, n) { this.init = !!init; this.t = t; this.n = n; }
  /** number of edges at or before t */
  count(t) { let lo = 0, hi = this.t.length; while (lo < hi) { const m = (lo + hi) >> 1; if (this.t[m] <= t) lo = m + 1; else hi = m; } return lo; }
  level(t) { return this.init !== !!(this.count(t) & 1); }
  inverted() { return new Wave(!this.init, this.t, this.n); }
  edgeRising(k) { return !(this.init !== !!(k & 1)); }
  /** index of the first edge after t (or at it when inclusive), optionally of the given polarity; -1 if none */
  edgeAfter(t, rising = null, inclusive = false) {
    let lo = 0, hi = this.t.length;
    while (lo < hi) { const m = (lo + hi) >> 1; if (inclusive ? this.t[m] < t : this.t[m] <= t) lo = m + 1; else hi = m; }
    for (let k = lo; k < this.t.length; k++) if (rising === null || this.edgeRising(k) === rising) return k;
    return -1;
  }
  risingTimes() { return this.t.filter((_, k) => this.edgeRising(k)); }
  fallingTimes() { return this.t.filter((_, k) => !this.edgeRising(k)); }
  /** [start, end, level] of every constant run; the first and last run are clipped to the record */
  runs() {
    const b = [0, ...this.t, this.n], out = [];
    for (let k = 0; k < b.length - 1; k++) out.push([b[k], b[k + 1], this.init !== !!(k & 1)]);
    return out;
  }
}

/** Drops every pulse shorter than minWidth samples, shortest first (front-end spikes that cross the threshold). */
export function removeShortPulses(edges, minWidth) {
  const t = edges.t.slice(), r = edges.rising.slice();
  while (t.length >= 2) {
    let bi = 0, bd = Infinity;
    for (let i = 0; i + 1 < t.length; i++) { const d = t[i + 1] - t[i]; if (d < bd) { bd = d; bi = i; } }
    if (bd >= minWidth) break;
    t.splice(bi, 2); r.splice(bi, 2);
  }
  return { t, rising: r };
}

export class Prepared {
  constructor(raw, x, periodNs, levels, digital, edges, wave) { Object.assign(this, { raw, x, periodNs, levels, digital, edges, wave }); }
  get n() { return this.x.length; }
  cleaned(minWidth) {
    const ed = removeShortPulses(this.edges, minWidth);
    if (ed.t.length === this.edges.t.length) return this;
    return new Prepared(this.raw, this.x, this.periodNs, this.levels, this.digital, ed, new Wave(this.wave.init, ed.t, this.n));
  }
}

/** Despike, find the levels, Schmitt-digitize and interpolate the edges. x: samples (counts). */
export function prepare(x, periodNs, { hyst = 0.16, levels = null, invert = false } = {}) {
  const xd = despike(x), lv = levels || findLevels(x);
  let dig, ed;
  if (lv.swing < 4) { dig = new Uint8Array(xd.length); ed = { t: [], rising: [] }; }
  else { dig = digitize(xd, lv.low, lv.high, hyst, 3.0 * lv.noise); ed = findEdges(xd, dig, lv.mid); }
  if (invert) { dig = dig.map((v) => 1 - v); ed = { t: ed.t, rising: ed.rising.map((r) => !r) }; }
  return new Prepared(x, xd, periodNs, lv, dig, ed, new Wave(dig.length ? dig[0] : 0, ed.t, xd.length));
}

/** Least-squares NRZ bit time of a list of pulse widths (near integer multiples of T): {T, residual, n, t0} or null. */
export function estimateBitTime(widths) {
  let w = Array.from(widths).filter((v) => v > 0);
  if (!w.length) return null;
  let ws = Float64Array.from(w).sort();
  if (ws.length >= 4) {
    const need = Math.max(2, Math.ceil(0.1 * ws.length));
    for (const v of ws) {
      const sup = ws.filter((q) => Math.abs(q - v) <= 0.2 * v);
      if (sup.length >= need) {
        if (v > 0) { const med = median(sup), keep = w.filter((q) => q >= 0.6 * med); if (keep.length >= 3) { w = keep; ws = Float64Array.from(keep).sort(); } }
        break;
      }
    }
  }
  const k = Math.max(1, Math.floor(ws.length / 10)), t0 = median(ws.slice(0, k));
  let best = null;
  for (let i = 0; i <= 180; i++) {
    const T = t0 * (0.75 + (1.2 - 0.75) * i / 180);
    let cost = 0;
    for (const q of w) { const nn = Math.max(1, rint(q / T)); cost += ((q - nn * T) / T) ** 2; }
    cost /= w.length;
    if (best === null || cost < best[0] - 1e-9) best = [cost, T];
  }
  let T = best[1];
  for (let it = 0; it < 3; it++) {
    let a = 0, b = 0;
    for (const q of w) { const nn = Math.max(1, rint(q / T)); a += nn * q; b += nn * nn; }
    T = a / b;
  }
  let res = 0;
  for (const q of w) { const nn = Math.max(1, rint(q / T)); res += ((q - nn * T) / T) ** 2; }
  return { T, residual: Math.sqrt(res / w.length), n: w.length, t0 };
}

/** Nearest standard rate within tol (relative), else null. */
export function snapRate(rate, standard, tol = 0.03) {
  let best = standard[0];
  for (const s of standard) if (Math.abs(s - rate) / s < Math.abs(best - rate) / best) best = s;
  return Math.abs(best - rate) / best <= tol ? best : null;
}

export const diffWave = (a, b) => { const o = new Float64Array(a.length); for (let i = 0; i < a.length; i++) o[i] = a[i] - b[i]; return o; };

export function fmtRate(bps) {
  if (bps >= 1e6) return `${+(bps / 1e6).toPrecision(3)} Mbit/s`;
  if (bps >= 1e3) return `${+(bps / 1e3).toPrecision(6)} kbit/s`;
  return `${+bps.toPrecision(4)} bit/s`;
}
const ESC = { 10: '\\n', 13: '\\r', 9: '\\t', 0: '\\0' };
export const bytesToText = (data) => Array.from(data, (b) => (b >= 32 && b < 127 ? String.fromCharCode(b) : ESC[b] || `\\x${b.toString(16).toUpperCase().padStart(2, '0')}`)).join('');
