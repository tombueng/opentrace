// Helpers of the spectrum widget: averaging modes, the waterfall buffer and colour maps. Pure (no DOM).
import { averageSpectra } from '../dsp.js';

export const AVG_MODES = { power: 'Power average (last N)', exp: 'Exponential (1/N)', max: 'Max hold (last N)', minmax: 'Min / max envelope (last N)' };

/** Combines successive spectra. add(mag) returns {mag, min, max} (min / max only in the envelope mode); mag is what the table and the peaks use. */
export class SpectrumAverager {
  constructor(mode = 'power', n = 1) { this.mode = mode; this.n = Math.max(1, n | 0); this.list = []; this.acc = null; this.count = 0; }
  configure(mode, n) { if (mode !== this.mode || n !== this.n) { this.mode = mode; this.n = Math.max(1, n | 0); this.reset(); } }
  reset() { this.list = []; this.acc = null; this.count = 0; }
  /** A view of the current result without adding anything (null before the first spectrum). */
  get result() { return this._last || null; }
  add(mag) {
    this.count++;
    if (this.mode === 'exp') {
      if (!this.acc || this.acc.length !== mag.length) this.acc = Float64Array.from(mag, (v) => v * v);
      else { const a = 1 / Math.min(this.count, this.n); for (let k = 0; k < mag.length; k++) this.acc[k] += a * (mag[k] * mag[k] - this.acc[k]); }
      this._last = { mag: Float64Array.from(this.acc, Math.sqrt), n: Math.min(this.count, this.n) };
      return this._last;
    }
    this.list.push(mag); if (this.list.length > this.n) this.list.splice(0, this.list.length - this.n);
    const n = this.list.length;
    if (this.mode === 'max' || this.mode === 'minmax') {
      const hi = new Float64Array(mag.length), lo = new Float64Array(mag.length).fill(Infinity);
      for (const m of this.list) for (let k = 0; k < m.length; k++) { if (m[k] > hi[k]) hi[k] = m[k]; if (m[k] < lo[k]) lo[k] = m[k]; }
      this._last = this.mode === 'max' ? { mag: hi, n } : { mag: hi, max: hi, min: lo, n };
    } else this._last = { mag: n > 1 ? averageSpectra(this.list) : mag, n };
    return this._last;
  }
}

/** Ring of the last N spectra (rows of the waterfall), oldest first. Each row: {mag (Float32Array), t (ms)}. */
export class WaterfallBuffer {
  constructor(capacity = 96) { this.capacity = capacity; this.rows = []; }
  setCapacity(n) { this.capacity = Math.max(1, n | 0); if (this.rows.length > this.capacity) this.rows.splice(0, this.rows.length - this.capacity); }
  push(mag, t = Date.now()) { this.rows.push({ mag: Float32Array.from(mag), t }); if (this.rows.length > this.capacity) this.rows.shift(); }
  clear() { this.rows = []; }
  get length() { return this.rows.length; }
  /** Row `age` records back (0 = newest) or null. */
  fromNewest(age) { return this.rows[this.rows.length - 1 - age] || null; }
}

export const COLOR_MAPS = { heat: 'Heat', viridis: 'Viridis-like', grey: 'Grey' };
const STOPS = {
  heat: [[0, 0, 0, 0], [0.25, 40, 0, 110], [0.5, 190, 20, 60], [0.75, 255, 170, 0], [1, 255, 255, 220]],
  viridis: [[0, 68, 1, 84], [0.25, 59, 82, 139], [0.5, 33, 144, 140], [0.75, 93, 201, 99], [1, 253, 231, 37]],
  grey: [[0, 0, 0, 0], [1, 255, 255, 255]],
};
/** [r, g, b] (0..255) of a colour map at t in 0..1. */
export function colorMap(name, t) {
  const st = STOPS[name] || STOPS.heat, x = Math.max(0, Math.min(1, Number.isFinite(t) ? t : 0));
  for (let i = 1; i < st.length; i++) if (x <= st[i][0]) { const a = st[i - 1], b = st[i], f = (x - a[0]) / (b[0] - a[0]); return [0, 1, 2].map((c) => Math.round(a[c + 1] + (b[c + 1] - a[c + 1]) * f)); }
  const l = st[st.length - 1]; return [l[1], l[2], l[3]];
}
/** 256 packed colours (r | g << 8 | b << 16 | 255 << 24) for fast image filling. */
export function buildLut(name) { const o = new Uint32Array(256); for (let i = 0; i < 256; i++) { const [r, g, b] = colorMap(name, i / 255); o[i] = (r | (g << 8) | (b << 16) | (255 << 24)) >>> 0; } return o; }

/** Position 0..1 of an amplitude in a level range of `range` dB below `topDb` (dB of the amplitude unit). */
export function levelFraction(amp, topDb, range) { return Math.max(0, Math.min(1, (20 * Math.log10(Math.max(amp, 1e-12)) - (topDb - range)) / range)); }

/** Rows for the harmonic table: [{n, freq, amp, db, relDb}] from the result of dsp.harmonics (fundamental first). */
export function harmonicRows(h) {
  if (!h) return [];
  const db = (a) => 20 * Math.log10(Math.max(a, 1e-12));
  return [{ n: 1, freq: h.f0, amp: h.a0, db: db(h.a0), relDb: 0 }, ...h.harmonics.map((x) => ({ n: x.n, freq: x.freq, amp: x.amp, db: db(x.amp), relDb: db(x.amp) - db(h.a0) }))];
}

/** CSV text of a spectrum: frequency, amplitude, dB (up to maxFreq). */
export function spectrumCsv(mag, df, unit = 'V', maxFreq = Infinity) {
  const rows = ['frequency_hz,amplitude_' + (unit === 'V' ? 'v_peak' : 'counts_peak') + ',level_db'];
  for (let k = 1; k < mag.length && k * df <= maxFreq; k++) rows.push(`${(k * df).toPrecision(8)},${mag[k].toPrecision(6)},${(20 * Math.log10(Math.max(mag[k], 1e-12))).toFixed(2)}`);
  return `${rows.join('\n')}\n`;
}
