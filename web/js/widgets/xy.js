// XY view: CH1 on the X axis over CH2 on the Y axis (Lissajous figures), phosphor persistence, phase angle and frequency ratio.
import { el, select, toggle, onResize, prepCanvas, themeColors } from '../ui.js';
import { frameMeasure } from '../dsp.js';
import { formatSI } from '../frames.js';

const DEFAULTS = { persist: 4, auto: true, grid: true, line: true };

/** Phase of ch2 relative to ch1 in degrees (positive = CH2 lags) from the cross-correlation over one period; NaN without a period. */
export function xyPhase(a, b, periodSamples) {
  const n = a.length;
  if (!(periodSamples >= 4) || periodSamples > n / 2) return NaN;
  let ma = 0, mb = 0; for (let i = 0; i < n; i++) { ma += a[i]; mb += b[i]; }
  ma /= n; mb /= n;
  const half = Math.floor(periodSamples / 2), len = n - 2 * half - 1;
  let best = -Infinity, bl = 0;
  for (let lag = -half; lag <= half; lag++) {
    let s = 0; for (let i = half; i < half + len; i++) s += (a[i] - ma) * (b[i + lag] - mb);
    if (s > best) { best = s; bl = lag; }
  }
  return 360 * bl / periodSamples;
}

export const xyWidget = {
  label: 'XY', units: { w: 8, h: 8 }, minW: 220, minH: 220,
  create(ctx) {
    const S = ctx.state; for (const [k, v] of Object.entries(DEFAULTS)) if (S[k] === undefined) S[k] = v;
    let recent = [], frame = ctx.hub.frame;
    const canvas = el('canvas', { class: 'xy-canvas', attrs: { 'aria-label': 'XY display, CH1 over CH2' } }), info = el('div', { class: 'xy-info' });
    const root = el('div', { class: 'xy-widget' },
      el('div', { class: 'wtools' },
        select([[1, 'Persistence off'], [4, 'Persistence short'], [12, 'Persistence long']], S.persist, (v) => { S.persist = +v; recent = recent.slice(-S.persist); ctx.changed(); draw(); }),
        toggle('Auto scale', S.auto, (v) => { S.auto = v; ctx.changed(); draw(); }, { title: 'Fit both axes to the signals; off shows the full range of 8 divisions' }),
        toggle('Grid', S.grid, (v) => { S.grid = v; ctx.changed(); draw(); }),
        toggle('Lines', S.line, (v) => { S.line = v; ctx.changed(); draw(); }, { title: 'Join the samples by lines; off shows dots' })),
      el('div', { class: 'spec-stage xy-stage' }, canvas), info);

    function range(f, k) {
      if (!S.auto) return 100;
      let m = 4; for (const g of recent.length ? recent : [f]) { const c = g.ch[k].counts; for (let i = 0; i < c.length; i++) m = Math.max(m, Math.abs(c[i])); }
      return Math.min(128, m * 1.15);
    }
    function draw() {
      if (!ctx.visible()) return;
      const { g, w, h } = prepCanvas(canvas), C = themeColors();
      g.fillStyle = '#04080b'; g.fillRect(0, 0, w, h);
      const side = Math.max(20, Math.min(w, h) - 24), x0 = (w - side) / 2, y0 = (h - side) / 2;
      g.strokeStyle = '#1b2a30'; g.lineWidth = 1;
      if (S.grid) for (let i = 0; i <= 8; i++) { const p = Math.round(i * side / 8) + 0.5; g.beginPath(); g.moveTo(x0 + p, y0); g.lineTo(x0 + p, y0 + side); g.moveTo(x0, y0 + p); g.lineTo(x0 + side, y0 + p); g.stroke(); }
      g.strokeStyle = '#35505a'; g.strokeRect(x0 + 0.5, y0 + 0.5, side, side);
      g.beginPath(); g.moveTo(x0 + side / 2 + 0.5, y0); g.lineTo(x0 + side / 2 + 0.5, y0 + side); g.moveTo(x0, y0 + side / 2 + 0.5); g.lineTo(x0 + side, y0 + side / 2 + 0.5); g.stroke();
      if (!frame) { g.fillStyle = '#9db4bd'; g.font = '13px system-ui'; g.textAlign = 'center'; g.fillText('No data', w / 2, h / 2); g.textAlign = 'left'; info.textContent = ''; return; }
      const rx = range(frame, 0), ry = range(frame, 1), list = recent.length ? recent : [frame];
      g.save(); g.beginPath(); g.rect(x0, y0, side, side); g.clip(); g.lineJoin = 'round';
      list.forEach((f, j) => {
        const newest = j === list.length - 1, a = f.ch[0].counts, b = f.ch[1].counts, n = a.length;
        const X = (i) => x0 + side / 2 + a[i] / rx * side / 2, Y = (i) => y0 + side / 2 - b[i] / ry * side / 2;
        g.strokeStyle = g.fillStyle = '#7fe08a'; g.globalAlpha = newest ? 0.95 : 0.12 + 0.3 * (j + 1) / list.length;
        if (S.line) { if (newest) { g.lineWidth = 4; g.globalAlpha = 0.14; g.beginPath(); for (let i = 0; i < n; i++) (i ? g.lineTo(X(i), Y(i)) : g.moveTo(X(i), Y(i))); g.stroke(); g.lineWidth = 1.3; g.globalAlpha = 0.95; } else g.lineWidth = 1; g.beginPath(); for (let i = 0; i < n; i++) (i ? g.lineTo(X(i), Y(i)) : g.moveTo(X(i), Y(i))); g.stroke(); }
        else for (let i = 0; i < n; i += 2) g.fillRect(X(i) - 1, Y(i) - 1, 2, 2);
      });
      g.restore(); g.globalAlpha = 1;
      const vx = frame.ch[0].vpc, vy = frame.ch[1].vpc;
      g.fillStyle = C.c1 || '#ffd84a'; g.font = '11px ui-monospace, monospace'; g.textBaseline = 'top';
      g.fillText(`X = CH1  ${vx ? `${formatSI(rx / 4 * vx, 'V', 3)}/div` : `${(rx / 4).toPrecision(3)} cnt/div`}`, x0 + 6, y0 + 5);
      g.fillStyle = C.c2 || '#3fd0ff'; g.fillText(`Y = CH2  ${vy ? `${formatSI(ry / 4 * vy, 'V', 3)}/div` : `${(ry / 4).toPrecision(3)} cnt/div`}`, x0 + 6, y0 + 19);
      const m1 = frameMeasure(frame, 0), m2 = frameMeasure(frame, 1), parts = [];
      if (Number.isFinite(m1.freq) && Number.isFinite(m2.freq)) {
        const ratio = m1.freq / m2.freq, nice = [1, 2, 3, 4, 5, 1 / 2, 1 / 3, 1 / 4, 1 / 5, 2 / 3, 3 / 2, 3 / 4, 4 / 3].find((q) => Math.abs(q - ratio) < 0.02);
        parts.push(`f1 / f2 = ${ratio.toFixed(3)}${nice && nice !== 1 ? ' (a closed figure)' : ''}`);
        if (nice === 1) { const ph = xyPhase(frame.ch[0].counts, frame.ch[1].counts, m1.period / frame.dt); if (Number.isFinite(ph)) parts.push(`phase CH2 vs CH1 ${ph.toFixed(0)}°`); }
      } else parts.push('no common frequency');
      info.textContent = parts.join('  ·  ');
    }
    ctx.on('frame', (f) => { frame = f; if (!f.shown) recent.push(f); else recent = [f]; recent = recent.slice(-S.persist); draw(); });
    ctx.on('conn', (c) => { if (!c.connected) { frame = null; recent = []; draw(); } });
    if (frame) recent = [frame];
    const stop = onResize(canvas, draw);
    return { el: root, refresh: draw, destroy: stop };
  },
};
