// Time base table, scale constants and the "frame" every widget receives (one record plus the STATUS that belongs to it). Pure (no DOM).

export const TB_MIN = 9, TB_MAX = 31;           // index range of the firmware (2 us/div .. 40 s/div); same formulas as tools/tbtrig.py
export const SAMPLES = 4064, TRIG_INDEX = 2022;
export const COUNTS_PER_DIV = 25, SAMPLES_PER_DIV = 200, DIVS_X = 10, DIVS_Y = 8;

export const tbPs = (idx) => 2000 * [1, 2, 4][idx % 3] * 10 ** Math.floor(idx / 3);
export const samplePeriodNs = (idx) => Math.floor(tbPs(idx) / 2_000_000) * 10;               // N clocks of 10 ns

export function timebaseInfo(idx) {
  if (!Number.isInteger(idx) || idx < TB_MIN || idx > TB_MAX) return null;
  const perDiv = tbPs(idx) * 1e-12, dt = samplePeriodNs(idx) * 1e-9;
  return { idx, perDiv, dt, rate: 1 / dt, span: dt * SAMPLES };
}

export function formatSI(v, unit = '', digits = 4, pad = false) {
  const num = (x) => (pad ? x.toPrecision(digits) : String(+x.toPrecision(digits)));
  if (!Number.isFinite(v)) return '-';
  if (v === 0) return `0 ${unit}`.trim();
  const a = Math.abs(v);
  const steps = [[1e9, 'G'], [1e6, 'M'], [1e3, 'k'], [1, ''], [1e-3, 'm'], [1e-6, '\u00b5'], [1e-9, 'n'], [1e-12, 'p']];
  for (const [f, p] of steps) if (a >= f * 0.99995 || f === 1e-12) return `${num(v / f)} ${p}${unit}`.trim();
  return `${v} ${unit}`;
}
export const formatTimeSI = (s, digits = 3) => formatSI(s, 's', digits);
export const formatFreqSI = (hz, digits = 4) => (hz > 0 ? formatSI(hz, 'Hz', digits) : '-');

export function tbLabel(idx) { const i = timebaseInfo(idx); return i ? `${formatTimeSI(i.perDiv, 2)}/div` : `tb ${idx}`; }

// vertical range code (STATUS offset 272, vb) -> volts per division at the input
export const VB_VOLTS = [0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5];
export const PROBES = [1, 10, 100];

/** One displayed record. ch[k] = {k, on, counts (Int8Array), vpc (volts per count or null), vdiv (volts per division or null), unit 'V' | 'cnt'}.
 *  `cache` memoizes derived values per frame (measurements shared by several widgets). */
export function makeFrame(rec, st, seq) {
  const periodNs = st && st.sample_period_ns ? st.sample_period_ns : (timebaseInfo(st && st.timebase)?.dt * 1e9 || 1000);
  const ch = [rec.ch1, rec.ch2].map((counts, k) => {
    const v = st && st.vert && st.vert[k];
    const vpc = v && v.uv_per_count > 0 ? v.uv_per_count * 1e-6 : null;
    return { k, on: !v || v.on !== 0, counts, vpc, vdiv: vpc ? vpc * COUNTS_PER_DIV : null, unit: vpc ? 'V' : 'cnt' };
  });
  return { seq, time: Date.now(), rec, status: st || null, dt: periodNs * 1e-9, n: rec.ch1.length, trig: TRIG_INDEX,
    triggered: !!(rec.statusReg & 0x40), ch, cache: new Map() };
}

export function memo(frame, key, fn) {
  if (!frame.cache.has(key)) frame.cache.set(key, fn());
  return frame.cache.get(key);
}
