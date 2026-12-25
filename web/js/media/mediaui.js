// Shared by the media widgets (Audio, Demodulator, Video): style sheet, samples of a record in volts, a small plot helper. DOM and canvas, no analysis here.
import { formatSI } from '../frames.js';

const CSS = `
.media-widget { flex:1; min-height:0; display:flex; flex-direction:column; overflow:hidden; }
.media-widget .m-body { flex:1; min-height:0; display:flex; flex-direction:column; }
.media-widget .m-row { display:flex; gap:.5rem; align-items:center; flex-wrap:wrap; padding:.25rem .5rem; font-size:.82rem; border-top:1px solid var(--line); flex:none; }
.media-widget .m-stage { position:relative; flex:1 1 0; min-height:60px; background:var(--field); border-top:1px solid var(--line); }
.media-widget .m-stage:first-child { border-top:0; }
.media-widget canvas { position:absolute; inset:0; width:100%; height:100%; display:block; }
.media-widget .m-note { padding:.25rem .55rem; font-size:.77rem; color:var(--mute); border-top:1px solid var(--line); flex:none; line-height:1.35; }
.media-widget .m-note b { color:var(--warn); font-weight:600; } .media-widget .m-note summary { cursor:pointer; } .media-widget .m-note[open] { max-height:45%; overflow:auto; }
.media-widget .m-kv { display:grid; grid-template-columns:repeat(auto-fill, minmax(9.6rem, 1fr)); gap:.2rem .55rem; padding:.3rem .55rem; flex:none; border-top:1px solid var(--line); }
.media-widget .m-kv div { background:var(--field); border:1px solid var(--line); border-radius:6px; padding:.1rem .45rem; min-width:0; }
.media-widget .m-kv b { display:block; font-size:.98rem; font-variant-numeric:tabular-nums; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.media-widget .m-kv span { font-size:.68rem; text-transform:uppercase; letter-spacing:.05em; color:var(--mute); }
.media-widget .m-kv .good b { color:var(--ok); } .media-widget .m-kv .warn b { color:var(--warn); } .media-widget .m-kv .bad b { color:var(--bad); }
.media-widget .rng { width:7rem; flex:none; } .media-widget label { display:inline-flex; gap:.25rem; align-items:center; color:var(--mute); }
.media-widget .m-meter { flex:none; height:14px; position:relative; min-width:8rem; flex:1 1 8rem; background:var(--field); border:1px solid var(--line); border-radius:3px; overflow:hidden; }
.media-widget .m-meter i { position:absolute; left:0; top:0; bottom:0; width:0; background:linear-gradient(90deg, var(--ok), var(--warn) 75%, var(--bad)); }
.media-widget .m-meter u { position:absolute; top:0; bottom:0; width:2px; background:var(--fg); opacity:.85; text-decoration:none; }
.media-widget .m-split { flex:1 1 0; min-height:0; display:flex; }
.media-widget .m-split > .m-stage { flex:1 1 0; }
.media-widget .m-split > .m-stage + .m-stage { border-left:1px solid var(--line); border-top:0; }
.media-widget .m-big { font-size:.95rem; font-weight:600; }
.media-widget input.m-num { width:5rem; }
.media-widget .tog.warn.on { background:var(--bad); border-color:var(--bad); color:#fff; }
`;
let done = false;
/** Adds the style sheet of the media widgets to the page (once). */
export function injectMediaCss() {
  if (done || typeof document === 'undefined') return;
  done = true;
  const s = document.createElement('style'); s.id = 'media-css'; s.textContent = CSS; document.head.append(s);
}

/** For screenshots and tests: settings of a widget from the address (?<prefix><key>=value, e.g. ?vview=scan), only for keys the widget knows; numbers stay numbers. */
export function urlOverrides(S, defaults, prefix) {
  if (typeof location === 'undefined') return;
  const q = new URLSearchParams(location.search);
  for (const k of Object.keys(defaults)) if (q.has(prefix + k)) { const v = q.get(prefix + k); S[k] = typeof defaults[k] === 'number' ? (Number.isFinite(+v) ? +v : defaults[k]) : typeof defaults[k] === 'boolean' ? (v === '1' || v === 'true') : v; }
}

/** Samples of channel k of a frame in volts (or counts when the scale is unknown). Returns {x (Float64Array), unit, vpc}. range {a, b}: sample indices (optional). */
export function frameSamples(frame, k, range = null) {
  const c = frame.ch[k], a = range ? Math.max(0, range.a) : 0, b = range ? Math.min(c.counts.length, range.b) : c.counts.length, sc = c.vpc || 1, x = new Float64Array(Math.max(0, b - a));
  for (let i = 0; i < x.length; i++) x[i] = c.counts[a + i] * sc;
  return { x, unit: c.vpc ? 'V' : 'cnt', vpc: c.vpc };
}

export const fmtV = (v, unit) => (unit === 'V' ? formatSI(v, 'V', 3) : `${+v.toPrecision(3)} cnt`);
export const dbText = (db) => (Number.isFinite(db) ? `${db.toFixed(1)} dB` : '-inf dB');

/** Nice step for an axis range. */
export function niceStep(range, ticks = 5) {
  const raw = range / ticks, e = 10 ** Math.floor(Math.log10(raw));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * e >= raw) return m * e;
  return 10 * e;
}

/** Plot on a canvas context g (CSS pixels): grid, axes with labels, one or more curves.
 *  series: [{y: array, x0 (x of the first point), dx (x step), color, width, alpha}]; xf / yf: label formatters; y0, y1: fixed range or null for auto.
 *  Returns {X(x), Y(y), plot: {x, y, w, h}} for overlays. */
export function drawPlot(g, w, h, series, { x0 = null, x1 = null, y0 = null, y1 = null, xf = (v) => String(+v.toPrecision(3)), yf = (v) => String(+v.toPrecision(3)), colors, zero = true, pad = { l: 52, r: 8, t: 8, b: 20 }, title = '' } = {}) {
  const C = colors, P = { x: pad.l, y: pad.t, w: Math.max(10, w - pad.l - pad.r), h: Math.max(10, h - pad.t - pad.b) };
  const s0 = series.find((s) => s.y && s.y.length);
  g.fillStyle = C.field; g.fillRect(0, 0, w, h);
  g.font = '11px ui-monospace, Menlo, Consolas, monospace';
  if (!s0) { g.fillStyle = C.mute; g.textAlign = 'center'; g.fillText('No data', w / 2, h / 2); g.textAlign = 'left'; return null; }
  let xa = x0 ?? Math.min(...series.filter((s) => s.y && s.y.length).map((s) => s.x0)), xb = x1 ?? Math.max(...series.filter((s) => s.y && s.y.length).map((s) => s.x0 + (s.y.length - 1) * s.dx));
  let ya = y0, yb = y1;
  if (ya === null || yb === null) {
    let lo = Infinity, hi = -Infinity;
    for (const s of series) if (s.y) for (let i = 0; i < s.y.length; i++) { const v = s.y[i]; if (v < lo) lo = v; if (v > hi) hi = v; }
    if (!(hi > lo)) { lo -= 1; hi += 1; }
    const m = (hi - lo) * 0.08; ya = ya ?? lo - m; yb = yb ?? hi + m;
  }
  const X = (x) => P.x + (x - xa) / (xb - xa) * P.w, Y = (y) => P.y + P.h - (y - ya) / (yb - ya) * P.h;
  g.strokeStyle = C.line; g.fillStyle = C.mute; g.lineWidth = 1; g.textBaseline = 'middle'; g.textAlign = 'right';
  const sy = niceStep(yb - ya, Math.max(2, Math.floor(P.h / 38)));
  for (let v = Math.ceil(ya / sy) * sy; v <= yb + sy * 1e-6; v += sy) { const yy = Math.round(Y(v)) + 0.5; g.beginPath(); g.moveTo(P.x, yy); g.lineTo(P.x + P.w, yy); g.stroke(); g.fillText(yf(Math.abs(v) < sy * 1e-6 ? 0 : v), P.x - 4, yy); }
  g.textAlign = 'center'; g.textBaseline = 'top';
  const sx = niceStep(xb - xa, Math.max(2, Math.floor(P.w / 80)));
  for (let v = Math.ceil(xa / sx) * sx; v <= xb + sx * 1e-6; v += sx) { const xx = Math.round(X(v)) + 0.5; g.beginPath(); g.moveTo(xx, P.y); g.lineTo(xx, P.y + P.h); g.stroke(); g.fillText(xf(v), Math.min(Math.max(xx, P.x + 14), P.x + P.w - 14), P.y + P.h + 4); }
  if (zero && ya < 0 && yb > 0) { g.strokeStyle = C.mute; g.globalAlpha = 0.6; const yy = Math.round(Y(0)) + 0.5; g.beginPath(); g.moveTo(P.x, yy); g.lineTo(P.x + P.w, yy); g.stroke(); g.globalAlpha = 1; }
  g.save(); g.beginPath(); g.rect(P.x, P.y, P.w, P.h); g.clip();
  for (const s of series) {
    if (!s.y || !s.y.length) continue;
    g.strokeStyle = s.color; g.lineWidth = s.width || 1.4; g.globalAlpha = s.alpha ?? 1; g.beginPath();
    const cols = Math.ceil(P.w);
    if (s.y.length > cols * 2) {
      let first = true;
      for (let c = 0; c < cols; c++) {
        const i0 = Math.floor((xa + c / cols * (xb - xa) - s.x0) / s.dx), i1 = Math.floor((xa + (c + 1) / cols * (xb - xa) - s.x0) / s.dx);
        let lo = Infinity, hi = -Infinity;
        for (let i = Math.max(0, i0); i <= Math.min(s.y.length - 1, Math.max(i0, i1)); i++) { const v = s.y[i]; if (v < lo) lo = v; if (v > hi) hi = v; }
        if (lo === Infinity) continue;
        if (first) { g.moveTo(P.x + c, Y(lo)); first = false; } g.lineTo(P.x + c, Y(lo)); g.lineTo(P.x + c, Y(hi));
      }
    } else for (let i = 0; i < s.y.length; i++) { const xx = X(s.x0 + i * s.dx), yy = Y(s.y[i]); if (i) g.lineTo(xx, yy); else g.moveTo(xx, yy); }
    g.stroke(); g.globalAlpha = 1;
  }
  g.restore();
  g.strokeStyle = C.line; g.strokeRect(P.x + 0.5, P.y + 0.5, P.w, P.h);
  if (title) { g.fillStyle = C.mute; g.textAlign = 'left'; g.textBaseline = 'top'; g.fillText(title, P.x + 6, P.y + 4); }
  g.textAlign = 'left'; g.textBaseline = 'alphabetic';
  return { X, Y, plot: P, xa, xb, ya, yb };
}
