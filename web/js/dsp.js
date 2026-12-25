// Signal analysis done in the browser from the 8 bit samples: FFT, windows, peaks, THD / SNR / SINAD, measurements, histograms, stable statistics.
// Pure functions (no DOM); tested in tests/suite.js. Samples may be Int8Array (counts) or any numeric array.
import { formatSI } from './frames.js';


/** In-place radix-2 FFT of (re, im); the length must be a power of two. */
export function fft(re, im) {
  const n = re.length;
  if (n & (n - 1)) throw new Error('FFT length must be a power of two');
  for (let i = 1, j = 0; i < n; i++) {
    let bit = n >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) { let t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; }
  }
  for (let len = 2; len <= n; len <<= 1) {
    const ang = -2 * Math.PI / len, wr = Math.cos(ang), wi = Math.sin(ang), half = len >> 1;
    for (let i = 0; i < n; i += len) {
      let cr = 1, ci = 0;
      for (let k = 0; k < half; k++) {
        const a = i + k, b = a + half;
        const tr = re[b] * cr - im[b] * ci, ti = re[b] * ci + im[b] * cr;
        re[b] = re[a] - tr; im[b] = im[a] - ti; re[a] += tr; im[a] += ti;
        const nr = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = nr;
      }
    }
  }
}

export const WINDOWS = { rect: 'Rectangular', hann: 'Hann', hamming: 'Hamming', blackman: 'Blackman', bh: 'Blackman-Harris', flat: 'Flat top' };
/** Half width of the main lobe in bins (sums over a tone use this many bins on each side). */
export const WINDOW_LOBE = { rect: 2, hann: 2, hamming: 2, blackman: 3, bh: 4, flat: 5 };
const WCOEF = { hann: [0.5, 0.5], hamming: [0.54, 0.46], blackman: [0.42, 0.5, 0.08], bh: [0.35875, 0.48829, 0.14128, 0.01168], flat: [0.21557895, 0.41663158, 0.277263158, 0.083578947, 0.006947368] };

/** Window of length n (periodic form, right for spectrum analysis). */
export function makeWindow(name, n) {
  const w = new Float64Array(n);
  const c = WCOEF[name];
  if (!c) { if (name !== 'rect') throw new Error(`unknown window ${name}`); w.fill(1); return w; }
  for (let i = 0; i < n; i++) { let v = 0; for (let k = 0; k < c.length; k++) v += (k % 2 ? -1 : 1) * c[k] * Math.cos(2 * Math.PI * k * i / n); w[i] = v; }
  return w;
}

/** Equivalent noise bandwidth of a window in bins. */
export function enbw(w) { let s = 0, s2 = 0; for (const v of w) { s += v; s2 += v * v; } return w.length * s2 / (s * s); }

/** Amplitude spectrum. x: samples (the mean is removed), fs: sample rate, size: FFT length (power of two; shorter input is zero padded, longer is cut).
 *  mag[k] is the peak amplitude of a sine at bin k in the unit of x (a sine of amplitude A shows A), k = 0..size/2. */
export function spectrum(x, fs, { window = 'hann', size = 2048 } = {}) {
  const n = Math.min(x.length, size);
  let mean = 0; for (let i = 0; i < n; i++) mean += x[i];
  mean /= n;
  const w = makeWindow(window, n);
  const re = new Float64Array(size), im = new Float64Array(size);
  let sw = 0;
  for (let i = 0; i < n; i++) { re[i] = (x[i] - mean) * w[i]; sw += w[i]; }
  fft(re, im);
  const half = size / 2, mag = new Float64Array(half + 1);
  for (let k = 0; k <= half; k++) mag[k] = (k === 0 || k === half ? 1 : 2) * Math.hypot(re[k], im[k]) / sw;
  return { mag, df: fs / size, size, fs, enbw: enbw(w), used: n, mean, lobe: WINDOW_LOBE[window] ?? 3 };
}

/** Power average of several spectra (arrays of equal length); returns amplitudes again. */
export function averageSpectra(list) {
  const out = new Float64Array(list[0].length);
  for (const m of list) for (let k = 0; k < out.length; k++) out[k] += m[k] * m[k];
  for (let k = 0; k < out.length; k++) out[k] = Math.sqrt(out[k] / list.length);
  return out;
}

/** Local maxima of the spectrum, strongest first, with parabolic interpolation of frequency and amplitude.
 *  spread: bins on each side that must be lower (suppresses the lobes of a window); floorDb: ignore peaks this far below the strongest. */
export function findPeaks(mag, df, { count = 8, spread = 3, floorDb = 70, minBin = 1 } = {}) {
  let top = 0;
  for (let k = minBin; k < mag.length - 1; k++) if (mag[k] > top) top = mag[k];
  if (!(top > 0)) return [];
  const lim = top * 10 ** (-floorDb / 20), out = [];
  for (let k = Math.max(minBin, 1); k < mag.length - 1; k++) {
    const m = mag[k];
    if (m < lim || m < mag[k - 1] || m <= mag[k + 1]) continue;
    let isMax = true;
    for (let d = 2; d <= spread && isMax; d++) { if (k - d >= 0 && mag[k - d] > m) isMax = false; if (k + d < mag.length && mag[k + d] > m) isMax = false; }
    if (!isMax) continue;
    const a = Math.log(Math.max(mag[k - 1], 1e-300)), b = Math.log(m), c = Math.log(Math.max(mag[k + 1], 1e-300));
    const den = a - 2 * b + c, p = den === 0 ? 0 : 0.5 * (a - c) / den;
    out.push({ bin: k, freq: (k + p) * df, amp: Math.exp(b - 0.25 * (a - c) * p) });
  }
  out.sort((p, q) => q.amp - p.amp);
  return out.slice(0, count);
}

/** Harmonic analysis around the strongest peak (the fundamental). Power of a tone = sum of mag^2 over the bins of its lobe (+-lobe), the same measure
 *  for the fundamental, the harmonics and the rest, so the window's bandwidth cancels. If the lobes of fundamental and 2nd harmonic overlap (fundamental
 *  below 2 * lobe + 2 bins) the harmonics are not resolved: `resolved` is false and THD is NaN. Returns null if there is no usable fundamental. */
export function harmonics(mag, df, { maxHarm = 10, lobe = 3, f0 = null, minBin = 2 } = {}) {
  const peaks = findPeaks(mag, df, { count: 1, minBin });
  if (!peaks.length && f0 === null) return null;
  const fund = f0 !== null ? { freq: f0, amp: mag[Math.round(f0 / df)] || 0, bin: Math.round(f0 / df) } : peaks[0];
  const nyq = (mag.length - 1) * df;
  const lobeSum = (k0) => { let s = 0; for (let k = Math.max(1, k0 - lobe); k <= Math.min(mag.length - 1, k0 + lobe); k++) s += mag[k] * mag[k]; return s; };
  const resolved = fund.freq / df > 2 * lobe + 2;
  const hs = [];
  let hp = 0;
  if (resolved) {
    for (let h = 2; h <= maxHarm; h++) {
      const f = h * fund.freq;
      if (f > nyq - (lobe + 1) * df) break;
      const k0 = Math.round(f / df);
      let kb = k0, best = 0;
      for (let k = Math.max(1, k0 - 1); k <= Math.min(mag.length - 1, k0 + 1); k++) if (mag[k] > best) { best = mag[k]; kb = k; }
      hs.push({ n: h, freq: f, amp: best, bin: kb, rel: fund.amp > 0 ? best / fund.amp : 0 });
      hp += lobeSum(kb);
    }
  }
  const sigP = lobeSum(fund.bin);
  let total = 0; for (let k = Math.max(1, minBin - 1); k < mag.length; k++) total += mag[k] * mag[k];
  const noise = Math.max(total - sigP - hp, 1e-300), rest = Math.max(total - sigP, 1e-300);
  const db = (r) => 10 * Math.log10(r);
  return {
    f0: fund.freq, a0: fund.amp, harmonics: hs, resolved,
    thdPct: resolved && sigP > 0 ? 100 * Math.sqrt(hp / sigP) : NaN, thdDb: resolved && sigP > 0 && hp > 0 ? db(hp / sigP) : -Infinity,
    snrDb: db(sigP / noise), sinadDb: db(sigP / rest),
  };
}


export function percentile(sorted, p) {
  if (!sorted.length) return NaN;
  const pos = (sorted.length - 1) * p, lo = Math.floor(pos), hi = Math.ceil(pos);
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
}

/** Counts per bin of `bins` equal bins over [lo, hi]; values outside are ignored. */
export function histogram(x, bins, lo, hi) {
  const h = new Uint32Array(bins), s = bins / (hi - lo);
  for (let i = 0; i < x.length; i++) { const b = Math.floor((x[i] - lo) * s); if (b >= 0 && b < bins) h[b]++; else if (x[i] === hi) h[bins - 1]++; }
  return h;
}

/** Rolling statistics of the last `size` values (NaN is skipped). The median is the value to display; sd is the spread of the window. */
export class Stat {
  constructor(size = 20) { this.size = size; this.v = []; }
  add(x) { if (Number.isFinite(x)) { this.v.push(x); if (this.v.length > this.size) this.v.shift(); } }
  reset() { this.v = []; }
  get n() { return this.v.length; }
  get median() { return this.v.length ? percentile([...this.v].sort((a, b) => a - b), 0.5) : NaN; }
  get mean() { return this.v.length ? this.v.reduce((a, b) => a + b, 0) / this.v.length : NaN; }
  get sd() { const n = this.v.length; if (n < 2) return 0; const m = this.mean; return Math.sqrt(this.v.reduce((a, b) => a + (b - m) ** 2, 0) / (n - 1)); }
  get min() { return this.v.length ? Math.min(...this.v) : NaN; }
  get max() { return this.v.length ? Math.max(...this.v) : NaN; }
}


/** Crossings of the middle level with hysteresis, in (fractional) sample positions: {rising, falling, base, top, mid}. */
export function crossings(x, minAmp = 3) {
  const n = x.length;
  const sorted = Float64Array.from(x).sort();
  const base = percentile(sorted, 0.02), top = percentile(sorted, 0.98), amp = top - base, mid = (top + base) / 2;
  const out = { rising: [], falling: [], base, top, mid, amp };
  if (!(amp >= minAmp)) return out;
  const h = 0.15 * amp, hi = mid + h, lo = mid - h;
  let i = 0;
  while (i < n && x[i] < hi && x[i] > lo) i++;
  if (i >= n) return out;
  let state = x[i] >= hi ? 1 : 0;
  for (i++; i < n; i++) {
    if (state === 0 && x[i] >= hi) {
      let j = i - 1; while (j > 0 && x[j] >= mid) j--;
      if (x[j] < mid) out.rising.push(j + (mid - x[j]) / (x[j + 1] - x[j]));
      state = 1;
    } else if (state === 1 && x[i] <= lo) {
      let j = i - 1; while (j > 0 && x[j] <= mid) j--;
      if (x[j] > mid) out.falling.push(j + (x[j] - mid) / (x[j] - x[j + 1]));
      state = 0;
    }
  }
  return out;
}

const mean = (a) => (a.length ? a.reduce((s, v) => s + v, 0) / a.length : NaN);
const median = (a) => percentile([...a].sort((p, q) => p - q), 0.5);

/** Time (in samples) the signal needs to go from level a to level b around the edge at position `at`; NaN if the edge is not complete in the record. */
function edgeTime(x, at, a, b, rising, maxWalk) {
  const n = x.length;
  let j = Math.floor(at);
  const before = (v) => (rising ? v < a : v > a), after = (v) => (rising ? v >= b : v <= b);
  let steps = 0;
  while (j > 0 && !before(x[j])) { j--; if (++steps > maxWalk) return NaN; }
  if (!before(x[j])) return NaN;
  const ta = j + (a - x[j]) / (x[j + 1] - x[j]);
  let k = Math.ceil(at); steps = 0;
  while (k < n - 1 && !after(x[k])) { k++; if (++steps > maxWalk) return NaN; }
  if (!after(x[k])) return NaN;
  const tb = k - 1 + (b - x[k - 1]) / (x[k] - x[k - 1]);
  const d = tb - ta;
  return d > 0 ? d : NaN;
}

/** All measurements of one channel. x: samples, dt: sample period in s, scale: volts per count (or 1 for counts).
 *  Voltage quantities are multiplied by scale. Time quantities in s, freq in Hz, duty in percent. NaN = not measurable. */
export function measureAll(x, dt, scale = 1) {
  const n = x.length;
  let mn = Infinity, mx = -Infinity;
  for (let i = 0; i < n; i++) { const v = x[i]; if (v < mn) mn = v; if (v > mx) mx = v; }
  const c = crossings(x);
  const R = c.rising, F = c.falling;
  // integer number of periods for mean / rms
  let i0 = 0, i1 = n;
  if (R.length >= 2) { i0 = Math.ceil(R[0]); i1 = Math.max(i0 + 1, Math.floor(R[R.length - 1])); }
  let s = 0, s2 = 0; const m = i1 - i0;
  for (let i = i0; i < i1; i++) { s += x[i]; s2 += x[i] * x[i]; }
  const avg = s / m, rms = Math.sqrt(s2 / m);
  const periods = [];
  const src = R.length >= 2 ? R : F;
  for (let i = 1; i < src.length; i++) periods.push(src[i] - src[i - 1]);
  const period = periods.length ? mean(periods) * dt : NaN;
  let duty = NaN, widthPos = NaN;
  if (R.length >= 2) {
    const highs = [], ds = [];
    for (let k = 0; k + 1 < R.length; k++) {
      const f = F.find((t) => t > R[k]);
      if (f !== undefined && f < R[k + 1]) { highs.push(f - R[k]); ds.push((f - R[k]) / (R[k + 1] - R[k])); }
    }
    if (ds.length) { duty = 100 * mean(ds); widthPos = mean(highs) * dt; }
  }
  const edgeTimes = (list, rising) => {
    const a = c.base + 0.1 * c.amp, b = c.base + 0.9 * c.amp, v = [];
    const walk = Math.max(8, periods.length ? 0.5 * mean(periods) : 200);
    for (const t of list) { const d = rising ? edgeTime(x, t, a, b, true, walk) : edgeTime(x, t, b, a, false, walk); if (Number.isFinite(d)) v.push(d); }
    return v.length ? median(v) * dt : NaN;
  };
  let rise = c.amp > 0 ? edgeTimes(R, true) : NaN, fall = c.amp > 0 ? edgeTimes(F, false) : NaN;
  const res = {};
  if (Number.isFinite(rise) && rise < 1.5 * dt) { res.riseLimit = 2 * dt; rise = NaN; }
  if (Number.isFinite(fall) && fall < 1.5 * dt) { res.fallLimit = 2 * dt; fall = NaN; }
  const sc = scale;
  return Object.assign(res, {
    vpp: (mx - mn) * sc, vmax: mx * sc, vmin: mn * sc, vamp: c.amp * sc, mean: avg * sc, rms: rms * sc,
    freq: period > 0 ? 1 / period : NaN, period, duty, dutyneg: Number.isFinite(duty) ? 100 - duty : NaN,
    pwidth: widthPos, nwidth: Number.isFinite(widthPos) ? period - widthPos : NaN, rise, fall,
    edges: R.length + F.length, risingAt: R, fallingAt: F, mid: c.mid, base: c.base, top: c.top,
  });
}

/** What a measurement card shows: id, label, kind (unit class). */
export const QUANTITIES = [
  { id: 'freq', label: 'Frequency', kind: 'Hz' }, { id: 'period', label: 'Period', kind: 's' },
  { id: 'vpp', label: 'Pk-Pk', kind: 'V' }, { id: 'vamp', label: 'Amplitude', kind: 'V' }, { id: 'vmax', label: 'Max', kind: 'V' }, { id: 'vmin', label: 'Min', kind: 'V' },
  { id: 'mean', label: 'Mean', kind: 'V' }, { id: 'rms', label: 'RMS', kind: 'V' },
  { id: 'duty', label: 'Duty +', kind: '%' }, { id: 'dutyneg', label: 'Duty -', kind: '%' }, { id: 'pwidth', label: 'Width +', kind: 's' }, { id: 'nwidth', label: 'Width -', kind: 's' },
  { id: 'rise', label: 'Rise time', kind: 's' }, { id: 'fall', label: 'Fall time', kind: 's' },
];

/** Text of a value of the given kind; unit 'cnt' replaces V when the volts per count are unknown. */
export function formatQuantity(kind, v, voltUnit = 'V', digits = 4, pad = false) {
  if (!Number.isFinite(v)) return '-';
  if (kind === '%') return `${pad ? v.toPrecision(3) : +v.toPrecision(3)} %`;
  if (kind === 'V' && voltUnit === 'cnt') return `${pad ? v.toPrecision(digits) : +v.toPrecision(digits)} cnt`;
  return formatSI(v, kind, digits, pad);
}

/** Rough shape of a periodic signal from rms / peak ratio of the part without the mean: 'sine', 'square', 'triangle' or 'signal'. */
export function guessShape(x) {
  const n = x.length;
  let mn = Infinity, mx = -Infinity, s = 0;
  for (let i = 0; i < n; i++) { const v = x[i]; if (v < mn) mn = v; if (v > mx) mx = v; s += v; }
  const sorted = Float64Array.from(x).sort();
  const lo = percentile(sorted, 0.02), hi = percentile(sorted, 0.98);
  if (hi - lo < 4) return 'flat';
  const mid = (hi + lo) / 2, half = (hi - lo) / 2;
  let a = 0; for (let i = 0; i < n; i++) { const d = Math.max(-half * 1.2, Math.min(half * 1.2, x[i] - mid)); a += d * d; }
  const r = Math.sqrt(a / n) / half;
  if (Math.abs(r - Math.SQRT1_2) < 0.06) return 'sine';
  if (r > 0.88) return 'square';
  if (Math.abs(r - 0.577) < 0.04) return 'triangle';
  return 'signal';
}

/** Nearest crossing (rising or falling) to position `pos` (samples); null if there is none. */
export function nearestEdge(rising, falling, pos) {
  let best = null, bd = Infinity;
  for (const t of rising.concat(falling)) { const d = Math.abs(t - pos); if (d < bd) { bd = d; best = t; } }
  return best;
}

/** Position of the largest deviation from the mean within +-radius samples of pos (the nearest peak of either sign). */
export function nearestExtremum(x, pos, radius = 60) {
  const n = x.length, a = Math.max(0, Math.floor(pos - radius)), b = Math.min(n - 1, Math.ceil(pos + radius));
  if (b <= a) return pos;
  let m = 0; for (let i = a; i <= b; i++) m += x[i]; m /= (b - a + 1);
  let best = a, bv = -1;
  for (let i = a; i <= b; i++) { const d = Math.abs(x[i] - m); if (d > bv) { bv = d; best = i; } }
  return best;
}

/** Linear interpolation of x at a fractional position (clamped to the record). */
export function sampleAt(x, pos) {
  const p = Math.max(0, Math.min(x.length - 1, pos)), i = Math.floor(p), f = p - i;
  return i + 1 < x.length ? x[i] * (1 - f) + x[i + 1] * f : x[i];
}

import { memo, COUNTS_PER_DIV } from './frames.js';

/** Measurements of channel k of a frame (computed once per frame, shared by all widgets). Voltage values are in volts if the scale is known, else in counts. */
export function frameMeasure(frame, k) {
  return memo(frame, `m${k}`, () => measureAll(frame.ch[k].counts, frame.dt, frame.ch[k].vpc || 1));
}
export function frameShape(frame, k) { return memo(frame, `s${k}`, () => guessShape(frame.ch[k].counts)); }
export const clipped = (counts) => { let mn = 127, mx = -128; for (let i = 0; i < counts.length; i++) { if (counts[i] < mn) mn = counts[i]; if (counts[i] > mx) mx = counts[i]; } return mn <= -127 || mx >= 126; };
export { COUNTS_PER_DIV };
