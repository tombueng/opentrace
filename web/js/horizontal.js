// Horizontal position, zoom window and hold-off of the scope display as the firmware has them (target/otd/horiz.c, config.c; link: CURSOR ops 5, 6, 7
// and the hold-off field of CONFIG). Pure (no DOM, no link): shared by sim.js, the hub, the Horizontal widget and the tests.
// The record holds 4064 samples per channel, the trigger point is sample 2022. The screen shows a window of 3200 samples (16 divisions of 200):
//   position  samples the trigger point sits right of the screen centre (positive: shows more of the time before the trigger). Display only:
//             nothing is written to the FPGA, the measurements read the whole record.
//   zoom      index 0 .. 5 = x1 .. x32: the window is 3200 / zoom samples around the sample at the screen centre.
// A true trigger delay (FPGA pre- / post-trigger counters) is not part of this and unconfirmed on the real scope (docs/manual/03-main-view.md).
import { clamp } from './geom.js';
import { TRIG_INDEX, SAMPLES, samplePeriodNs } from './frames.js';

export const ZOOMS = [1, 2, 4, 8, 16, 32];
export const FULL_SPAN = 3200;
export const HOLD_MIN = 10, HOLD_MAX = 1000000000, HOLD_DEFAULT = 50;       // clocks of 10 ns: 100 ns .. 10 s, default 500 ns

export const zoomFactor = (zoom) => ZOOMS[zoom] ?? 1;
export const spanOf = (zoom) => FULL_SPAN / zoomFactor(zoom);
/** The range of the position at a zoom: the window stays inside the record. x1: -442 .. +422 samples = -2.2 .. +2.1 divisions. */
export function limitsOf(zoom) {
  const span = spanOf(zoom);
  return { min: TRIG_INDEX - span / 2 - (SAMPLES - span), max: TRIG_INDEX - span / 2 };
}
export const startOf = (position, zoom) => { const span = spanOf(zoom); return clamp(TRIG_INDEX - position - span / 2, 0, SAMPLES - span); };
/** One code of the knob (the scope counts four per detent): 1 / 640 of the window = one pixel on the scope, at least one sample; a detent = 4 codes = 20 samples at x1. */
export const stepOf = (zoom) => Math.max(1, Math.floor(spanOf(zoom) / 640));
/** The same time after a change of the time base: the position is kept in time (samples are rescaled, truncated towards zero like the firmware). */
export function rescale(position, fromTb, toTb, zoom) {
  const po = samplePeriodNs(fromTb), pn = samplePeriodNs(toTb) || 1, { min, max } = limitsOf(zoom);
  return clamp(Math.trunc(position * po / pn), min, max);
}

/** Checks a request the way the firmware does: { ok, position, zoom } or { ok: false, reason }. position / zoom undefined = keep. */
export function plan(cur, { position, zoom } = {}) {
  const z = zoom === undefined || zoom === null ? cur.zoom : zoom;
  if (!Number.isInteger(z) || z < 0 || z >= ZOOMS.length) return { ok: false, reason: `zoom must be 0 .. ${ZOOMS.length - 1} (x1 .. x${ZOOMS[ZOOMS.length - 1]})` };
  const { min, max } = limitsOf(z);
  if (position === undefined || position === null) return { ok: true, position: clamp(cur.position, min, max), zoom: z };
  if (!Number.isInteger(position) || position < min || position > max) return { ok: false, reason: `position ${position} is outside ${min} .. ${max} samples at x${zoomFactor(z)}` };
  return { ok: true, position, zoom: z };
}

/** The full state from the position and zoom plus the sample period. */
export function describe({ position, zoom }, periodNs, holdoff = HOLD_DEFAULT) {
  const { min, max } = limitsOf(zoom);
  return { position, zoom, factor: zoomFactor(zoom), span: spanOf(zoom), start: startOf(position, zoom), min, max, periodNs, positionNs: position * periodNs,
    delayNs: -position * periodNs, divisions: position / 200, holdoff, holdoffNs: holdoff * 10 };
}

/** "+12.4 us", "-1.25 ms", "0 ns": three significant digits with a sign (the readout of the scope). */
export function formatPosition(ns) {
  if (!ns) return '0 ns';
  const sign = ns < 0 ? '-' : '+', v = Math.abs(ns);
  const [div, unit] = v >= 1e9 ? [1e9, 's'] : v >= 1e6 ? [1e6, 'ms'] : v >= 1e3 ? [1e3, 'us'] : [1, 'ns'];
  const x = v / div, txt = div === 1 || x >= 100 ? String(Math.round(x)) : x >= 10 ? x.toFixed(1) : x.toFixed(2);
  return `${sign}${txt} ${unit}`;
}
/** Hold-off in clocks of 10 ns -> "500 ns", "1 us", "2.5 ms", "10 s". */
export function formatHoldoff(clocks) {
  const ns = clocks * 10;
  const [div, unit] = ns >= 1e9 ? [1e9, 's'] : ns >= 1e6 ? [1e6, 'ms'] : ns >= 1e3 ? [1e3, 'us'] : [1, 'ns'];
  return `${+(ns / div).toPrecision(4)} ${unit}`;
}
/** The 1-2-5 series of the hold-off from 100 ns (10 clocks) to 10 s (10^9 clocks): the next longer (dir > 0) or shorter value. */
export function holdoffStep(clocks, dir) {
  const series = [];
  for (let d = 1; d <= 1e9; d *= 10) for (const m of [1, 2, 5]) { const v = d * m; if (v >= HOLD_MIN && v <= HOLD_MAX) series.push(v); }
  if (dir > 0) return series.find((v) => v > clocks) ?? HOLD_MAX;
  return [...series].reverse().find((v) => v < clocks) ?? HOLD_MIN;
}
export const HOLDOFF_SERIES = (() => { const s = []; for (let v = HOLD_MIN; ;) { s.push(v); const n = holdoffStep(v, 1); if (n === v) break; v = n; } return s; })();
