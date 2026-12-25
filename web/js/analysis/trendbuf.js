// Ring buffer for the trend widget: points are buckets {t0, t1, min, max, sum, n, last}. When the buffer is full, neighbouring buckets are merged
// (the resolution halves, min / max / mean are kept), and buckets older than the retention time are dropped. Pure (no DOM).

export const TREND_SPANS = [[60, '1 min'], [300, '5 min'], [900, '15 min'], [3600, '1 h'], [4 * 3600, '4 h'], [12 * 3600, '12 h'], [86400, '24 h']];

export class TrendBuffer {
  constructor({ capacity = 20000, retention = 86400 } = {}) { this.capacity = capacity; this.retention = retention; this.b = []; this.total = 0; }
  clear() { this.b = []; this.total = 0; }
  get length() { return this.b.length; }
  /** Adds one value at time t (seconds). Values that are not finite are skipped. Returns true if added. */
  add(t, v) {
    if (!Number.isFinite(v) || !Number.isFinite(t)) return false;
    this.b.push({ t0: t, t1: t, min: v, max: v, sum: v, n: 1, last: v }); this.total++;
    if (this.b.length > this.capacity) this._decimate();
    const cut = t - this.retention;
    let k = 0; while (k < this.b.length && this.b[k].t1 < cut) k++;
    if (k) this.b.splice(0, k);
    return true;
  }
  _decimate() {
    const o = [];
    for (let i = 0; i < this.b.length; i += 2) {
      const a = this.b[i], c = this.b[i + 1];
      o.push(c ? { t0: a.t0, t1: c.t1, min: Math.min(a.min, c.min), max: Math.max(a.max, c.max), sum: a.sum + c.sum, n: a.n + c.n, last: c.last } : a);
    }
    this.b = o;
  }
  get first() { return this.b.length ? this.b[0].t0 : null; }
  get lastT() { return this.b.length ? this.b[this.b.length - 1].t1 : null; }
  /** Buckets that overlap [t0, t1]. */
  range(t0, t1) { return this.b.filter((x) => x.t1 >= t0 && x.t0 <= t1); }
  /** Per pixel column min / max / mean of [t0, t1]: {min[], max[], mean[]} with NaN where there is no data. */
  columns(t0, t1, cols) {
    const mn = new Float64Array(cols).fill(NaN), mx = new Float64Array(cols).fill(NaN), sum = new Float64Array(cols), cnt = new Float64Array(cols), w = (t1 - t0) / cols;
    for (const x of this.range(t0, t1)) {
      const c = Math.min(cols - 1, Math.max(0, Math.floor(((x.t0 + x.t1) / 2 - t0) / w)));
      mn[c] = Number.isNaN(mn[c]) ? x.min : Math.min(mn[c], x.min); mx[c] = Number.isNaN(mx[c]) ? x.max : Math.max(mx[c], x.max); sum[c] += x.sum; cnt[c] += x.n;
    }
    const mean = new Float64Array(cols); for (let c = 0; c < cols; c++) mean[c] = cnt[c] ? sum[c] / cnt[c] : NaN;
    return { min: mn, max: mx, mean };
  }
  stats(t0, t1) {
    let n = 0, sum = 0, mn = Infinity, mx = -Infinity;
    for (const x of this.range(t0, t1)) { n += x.n; sum += x.sum; mn = Math.min(mn, x.min); mx = Math.max(mx, x.max); }
    return { n, mean: n ? sum / n : NaN, min: n ? mn : NaN, max: n ? mx : NaN };
  }
}

/** Counts threshold crossings of a series: {above, below} number of samples above a high / below a low threshold (null = unused). */
export class ThresholdCounter {
  constructor() { this.hi = null; this.lo = null; this.above = 0; this.below = 0; }
  reset() { this.above = 0; this.below = 0; }
  /** returns 'high', 'low' or '' for the value */
  check(v) {
    if (this.hi !== null && v > this.hi) { this.above++; return 'high'; }
    if (this.lo !== null && v < this.lo) { this.below++; return 'low'; }
    return '';
  }
}

/** CSV of buckets: time_iso, seconds (since the first point), value (last value of the bucket), min, max, mean. */
export function trendCsv(buckets) {
  const t0 = buckets.length ? buckets[0].t0 : 0, f = (v) => (Number.isFinite(v) ? String(+v.toPrecision(9)) : '');
  const rows = buckets.map((b) => [new Date(b.t0 * 1000).toISOString(), (b.t0 - t0).toFixed(3), f(b.last), f(b.min), f(b.max), f(b.sum / b.n)].join(','));
  return `time_iso,seconds,value,min,max,mean\n${rows.join('\n')}${rows.length ? '\n' : ''}`;
}
