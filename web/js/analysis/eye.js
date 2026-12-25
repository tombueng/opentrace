// Eye diagram of a serial signal: fold the record by the unit interval (UI), 2 UI wide, and measure the opening. Pure functions (no DOM).
import { prepare, estimateBitTime, findLevels, median } from '../bus/sigprep.js';

/** Unit interval in samples: from the edges of the record (least-squares bit grid) or null. */
export function autoUi(counts, periodNs) {
  const p = prepare(counts, periodNs);
  if (!(p.levels.usable && p.levels.bimodal) || p.edges.t.length < 4) return null;
  const w = p.edges.t.slice(1).map((v, i) => v - p.edges.t[i]), g = estimateBitTime(w);
  return g && g.T >= 3 ? { T: g.T, residual: g.residual, edges: p.edges.t.length } : null;
}

/** Phase of the crossings and eye measurements for unit interval T (samples). Returns null if there is no usable signal.
 *  t0 = crossing phase origin (samples); jitterRms, width, height in samples / counts; mid = crossing level. */
export function eyeAnalyze(counts, T, periodNs = 1) {
  const p = prepare(counts, periodNs), lv = p.levels;
  if (!(lv.usable && lv.bimodal) || p.edges.t.length < 3) return null;
  // circular mean of the crossing phases: the crossings are put at phase 0
  let cx = 0, sx = 0; const ph = p.edges.t.map((t) => (t / T) % 1);
  for (const f of ph) { cx += Math.cos(2 * Math.PI * f); sx += Math.sin(2 * Math.PI * f); }
  const mean = ((Math.atan2(sx, cx) / (2 * Math.PI)) + 1) % 1, t0 = mean * T;
  const dev = ph.map((f) => { let d = f - mean; d -= Math.round(d); return d * T; });
  const m = dev.reduce((a, b) => a + b, 0) / dev.length, rms = Math.sqrt(dev.reduce((a, b) => a + (b - m) ** 2, 0) / dev.length);
  const pk = Math.max(...dev) - Math.min(...dev);
  // eye height: samples near the middle of a UI split by the level
  const hi = [], lo = [];
  for (let i = 0; i < counts.length; i++) { const u = (((i - t0) / T) % 1 + 1) % 1; if (Math.abs(u - 0.5) <= 0.1) (counts[i] > lv.mid ? hi : lo).push(counts[i]); }
  const height = hi.length && lo.length ? Math.max(0, Math.min(...hi) - Math.max(...lo)) : 0;
  return { t0, T, jitterRms: rms, jitterPk: pk, width: Math.max(0, T - pk), height, mid: lv.mid, low: lv.low, high: lv.high, edges: p.edges.t.length, median: median(dev) };
}

/** Adds one record to a W x H density grid (x: 0..2 UI, y: lo..hi counts). Line segments between neighbouring samples are drawn so that edges are solid. */
export function eyeAccumulate(grid, W, H, counts, T, t0, lo, hi) {
  const n = counts.length, ys = (v) => Math.min(H - 1, Math.max(0, Math.floor((v - lo) / (hi - lo) * H)));
  for (let i = 0; i + 1 < n; i++) {
    const u0 = (((i - t0) / T) % 2 + 2) % 2, u1 = u0 + 1 / T;
    if (u1 > 2) continue;
    const x0 = u0 / 2 * W, x1 = u1 / 2 * W, y0 = ys(counts[i]), y1 = ys(counts[i + 1]), steps = Math.max(1, Math.ceil(Math.max(Math.abs(x1 - x0), Math.abs(y1 - y0))));
    for (let s = 0; s <= steps; s++) {
      const x = Math.floor(x0 + (x1 - x0) * s / steps), y = Math.round(y0 + (y1 - y0) * s / steps);
      if (x >= 0 && x < W) grid[(H - 1 - y) * W + x]++;
    }
  }
}
export { findLevels };
