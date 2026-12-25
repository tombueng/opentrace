// Trend / logger: any measurement of a channel (or the bus statistics) over minutes to hours: one value per record, a ring buffer that thins itself
// out (min / max / mean per bucket), threshold lines with alarm marks, cursor readout, CSV export. Time axis = record time of the frames (wall clock
// for live records); if a record is much older than the one before (replay restart, loaded session) the buffer starts over.
import { el, select, toggle, button, onResize, prepCanvas, themeColors, downloadBlob } from '../ui.js';
import { QUANTITIES, frameMeasure, formatQuantity } from '../dsp.js';
import { formatSI } from '../frames.js';
import { TrendBuffer, ThresholdCounter, TREND_SPANS, trendCsv } from '../analysis/trendbuf.js';
import { parseSi } from '../analysis/histsearch.js';
import { decodeFrame } from '../bus/detect.js';
import { busStats } from '../bus/model.js';

const BUS_Q = [{ id: 'bus_packets', label: 'Bus: packets per record', kind: '' }, { id: 'bus_errors', label: 'Bus: error packets', kind: '' }, { id: 'bus_load', label: 'Bus: load in the record', kind: '%' }];
const ALL_Q = [...QUANTITIES, ...BUS_Q];
const DEFAULTS = { ch: 0, q: 'vpp', span: 0, minInt: 0, hi: '', lo: '' };
const INTERVALS = [[0, 'every record'], [0.5, '0.5 s'], [1, '1 s'], [5, '5 s'], [10, '10 s'], [30, '30 s'], [60, '1 min']];

export const trendWidget = {
  label: 'Trend', units: { w: 12, h: 7 }, minW: 300, minH: 200,
  create(ctx) {
    const S = ctx.state; for (const [k, v] of Object.entries(DEFAULTS)) if (S[k] === undefined) S[k] = v;
    const buf = new TrendBuffer(), thr = new ThresholdCounter(), alarms = [];
    let paused = false, hover = null, lastT = null, restarted = '', pausedAt = null;
    const setThr = () => { const h = parseSi(S.hi), l = parseSi(S.lo); thr.hi = Number.isFinite(h) ? h : null; thr.lo = Number.isFinite(l) ? l : null; };
    setThr();
    const canvas = el('canvas', { class: 'trend-canvas', attrs: { 'aria-label': 'Trend plot' } }), info = el('div', { class: 'trend-info' });
    const hiIn = el('input', { type: 'text', class: 'num-in trend-thr', value: S.hi, placeholder: 'high limit', title: 'Upper threshold (SI suffixes allowed, e.g. 3.4 or 1k); samples above it are counted' });
    const loIn = el('input', { type: 'text', class: 'num-in trend-thr', value: S.lo, placeholder: 'low limit', title: 'Lower threshold' });
    for (const [inp, key] of [[hiIn, 'hi'], [loIn, 'lo']]) inp.addEventListener('change', () => { S[key] = inp.value.trim(); setThr(); thr.reset(); alarms.length = 0; ctx.changed(); draw(); });
    const pauseBtn = toggle('Pause', false, (v) => { paused = v; pausedAt = v ? lastT : null; draw(); }, { title: 'Stop logging (the plot stays)' });
    const root = el('div', { class: 'trend-widget' },
      el('div', { class: 'wtools' },
        select([[0, 'CH1'], [1, 'CH2']], S.ch, (v) => { S.ch = +v; clear(); ctx.changed(); }),
        select(ALL_Q.map((q) => [q.id, q.label]), S.q, (v) => { S.q = v; clear(); ctx.changed(); }, { title: 'Quantity to log' }),
        select([[0, 'Fit data'], ...TREND_SPANS], S.span, (v) => { S.span = +v; ctx.changed(); draw(); }, { title: 'Time shown' }),
        select(INTERVALS, S.minInt, (v) => { S.minInt = +v; ctx.changed(); }, { title: 'Shortest time between two logged values' }),
        pauseBtn, button('Clear', () => clear(), { title: 'Forget all logged values' }),
        button('Export CSV', () => exportCsv(), { title: 'Save the logged values of the shown time as CSV' })),
      el('div', { class: 'wtools' }, el('span', { class: 'muted', textContent: 'Limits' }), hiIn, loIn, button('Reset counts', () => { thr.reset(); alarms.length = 0; draw(); })),
      el('div', { class: 'spec-stage' }, canvas), info);

    function clear() { buf.clear(); thr.reset(); alarms.length = 0; lastT = null; restarted = ''; draw(); }
    const qdef = () => ALL_Q.find((q) => q.id === S.q) || ALL_Q[0];
    function value(f) {
      if (S.q.startsWith('bus_')) {
        const r = decodeFrame(f, { channel: S.ch ? 'ch2' : 'ch1' }).best;
        if (!r) return 0;
        const st = busStats(r, f);
        return S.q === 'bus_packets' ? st.packets : S.q === 'bus_errors' ? st.errors : st.busLoadPct;
      }
      const v = frameMeasure(f, S.ch)[S.q];
      return v;
    }
    function onRecord(f) {
      if (paused || f.shown) return;
      const t = (f.time || Date.now()) / 1000;
      if (lastT !== null && t < lastT - 5) { buf.clear(); thr.reset(); alarms.length = 0; lastT = null; restarted = 'the record time went backwards: the log started again'; }
      if (lastT !== null && t - lastT < S.minInt) return;
      const v = value(f);
      if (buf.add(t, v)) { lastT = t; const st = thr.check(v); if (st) { alarms.push({ t, st }); if (alarms.length > 500) alarms.shift(); } }
      draw();
    }
    const off = ctx.hub.on('record', onRecord);

    function view() {
      const t1 = (paused ? pausedAt : lastT) ?? Date.now() / 1000;
      if (!S.span) { const f = buf.first; return [f === null ? t1 - 60 : Math.min(f, t1 - 5), t1]; }       // 'Fit data': from the first logged value to now, until the log is longer than a day
      return [t1 - S.span, t1];
    }
    function fmtV(v) { const q = qdef(), f = ctx.hub.frame, unit = f && f.ch[S.ch].vpc ? 'V' : 'cnt'; return q.id.startsWith('bus_') ? (q.kind === '%' ? `${v.toFixed(1)} %` : String(Math.round(v))) : formatQuantity(q.kind, v, unit, 4); }
    function exportCsv() { const [t0, t1] = view(); downloadBlob(`opentrace-trend-${S.q}-ch${S.ch + 1}.csv`, trendCsv(buf.range(t0, t1)), 'text/csv'); }

    function draw() {
      if (!ctx.visible()) return;
      const { g, w, h } = prepCanvas(canvas), C = themeColors();
      g.fillStyle = C.field; g.fillRect(0, 0, w, h);
      const P = { l: 64, r: 12, t: 10, b: 24 }, pw = Math.max(20, w - P.l - P.r), ph = Math.max(20, h - P.t - P.b), [t0, t1] = view();
      g.font = '11px ui-monospace, Menlo, Consolas, monospace';
      const cols = Math.floor(pw), d = buf.columns(t0, t1, cols), st = buf.stats(t0, t1);
      if (!st.n) { g.fillStyle = C.mute; g.textAlign = 'center'; g.fillText(ctx.hub.connected || ctx.hub.mode === 'replay' ? 'Waiting for records ...' : 'No data. Connect the scope or use the simulator.', w / 2, h / 2); g.textAlign = 'left'; info.textContent = restarted; return; }
      let lo = st.min, hi = st.max;
      if (thr.hi !== null) hi = Math.max(hi, thr.hi); if (thr.lo !== null) lo = Math.min(lo, thr.lo);
      if (!(hi > lo)) { const m = Math.abs(lo) || 1; lo -= m * 0.05; hi += m * 0.05; }
      const pad = (hi - lo) * 0.1; lo -= pad; hi += pad;
      const X = (c) => P.l + c, Y = (v) => P.t + ph - (v - lo) / (hi - lo) * ph;
      g.strokeStyle = C.line; g.fillStyle = C.mute; g.lineWidth = 1; g.textBaseline = 'middle'; g.textAlign = 'right';
      for (let i = 0; i <= 4; i++) { const y = Math.round(P.t + ph * i / 4) + 0.5; g.beginPath(); g.moveTo(P.l, y); g.lineTo(P.l + pw, y); g.stroke(); g.fillText(fmtV(hi - (hi - lo) * i / 4).replace(/ /g, ''), P.l - 5, y); }
      g.textAlign = 'center'; g.textBaseline = 'top';
      for (let i = 0; i <= 5; i++) {
        const x = Math.round(P.l + pw * i / 5) + 0.5, tt = t0 + (t1 - t0) * i / 5; g.beginPath(); g.moveTo(x, P.t); g.lineTo(x, P.t + ph); g.stroke();
        const dt = new Date(tt * 1000), txt = (t1 - t0) >= 3600 ? dt.toTimeString().slice(0, 5) : dt.toTimeString().slice(0, 8);
        g.fillText(txt, Math.min(Math.max(x, P.l + 24), P.l + pw - 24), P.t + ph + 6);
      }
      const col = C[S.ch ? 'c2' : 'c1'] || '#ffd84a';
      g.save(); g.beginPath(); g.rect(P.l, P.t, pw, ph); g.clip();
      g.fillStyle = col; g.globalAlpha = 0.22; g.beginPath(); let open = false, lastC = 0;
      for (let c = 0; c < cols; c++) { if (Number.isNaN(d.max[c])) continue; if (!open) { g.moveTo(X(c), Y(d.max[c])); open = true; } else g.lineTo(X(c), Y(d.max[c])); lastC = c; }
      if (open) { for (let c = lastC; c >= 0; c--) if (!Number.isNaN(d.min[c])) g.lineTo(X(c), Y(d.min[c])); g.closePath(); g.fill(); }
      g.globalAlpha = 1; g.strokeStyle = col; g.lineWidth = 1.5; g.beginPath(); let st0 = false;
      for (let c = 0; c < cols; c++) { if (Number.isNaN(d.mean[c])) continue; if (!st0) { g.moveTo(X(c), Y(d.mean[c])); st0 = true; } else g.lineTo(X(c), Y(d.mean[c])); }
      g.stroke();
      for (const [v, color, nm] of [[thr.hi, C.bad, 'high'], [thr.lo, C.warn, 'low']]) if (v !== null) {
        const y = Math.round(Y(v)) + 0.5; g.strokeStyle = color; g.setLineDash([6, 4]); g.beginPath(); g.moveTo(P.l, y); g.lineTo(P.l + pw, y); g.stroke(); g.setLineDash([]);
        g.fillStyle = color; g.textAlign = 'left'; g.textBaseline = 'bottom'; g.fillText(nm, P.l + 4, y - 2);
      }
      for (const a of alarms) if (a.t >= t0 && a.t <= t1) { const x = P.l + (a.t - t0) / (t1 - t0) * pw; g.fillStyle = a.st === 'high' ? C.bad : C.warn; g.fillRect(x - 1, P.t, 2, 7); }
      if (hover && hover.x >= P.l && hover.x <= P.l + pw) {
        const c = Math.min(cols - 1, Math.floor(hover.x - P.l)), tt = t0 + (hover.x - P.l) / pw * (t1 - t0);
        g.strokeStyle = C.fg; g.globalAlpha = 0.5; g.beginPath(); g.moveTo(Math.round(hover.x) + 0.5, P.t); g.lineTo(Math.round(hover.x) + 0.5, P.t + ph); g.stroke(); g.globalAlpha = 1;
        const txt = Number.isNaN(d.mean[c]) ? `${new Date(tt * 1000).toTimeString().slice(0, 8)}  no data` : `${new Date(tt * 1000).toTimeString().slice(0, 8)}  mean ${fmtV(d.mean[c])}  min ${fmtV(d.min[c])}  max ${fmtV(d.max[c])}`;
        g.font = '11px ui-monospace, monospace'; g.textBaseline = 'top'; g.textAlign = 'left';
        const tw = g.measureText(txt).width + 12, bx = Math.min(hover.x + 8, P.l + pw - tw), by = P.t + 12;
        g.fillStyle = C.panel; g.globalAlpha = 0.92; g.fillRect(bx, by, tw, 18); g.globalAlpha = 1; g.strokeStyle = C.line; g.strokeRect(bx + 0.5, by + 0.5, tw, 17); g.fillStyle = C.fg; g.fillText(txt, bx + 6, by + 3);
      }
      g.restore();
      const per = buf.b.length ? (buf.lastT - buf.first) / buf.b.length : 0;
      info.textContent = `${buf.total} value(s) logged${paused ? ' (paused)' : ''}  ·  shown: mean ${fmtV(st.mean)}, min ${fmtV(st.min)}, max ${fmtV(st.max)}  ·  ${buf.b.length} points, about ${per >= 1 ? per.toFixed(1) : per.toFixed(2)} s each`
        + `${thr.hi !== null ? `  ·  above ${formatSI(thr.hi, '', 3)}: ${thr.above}` : ''}${thr.lo !== null ? `  ·  below ${formatSI(thr.lo, '', 3)}: ${thr.below}` : ''}${restarted ? `  ·  ${restarted}` : ''}`;
    }
    canvas.addEventListener('pointermove', (e) => { const r = canvas.getBoundingClientRect(); hover = { x: e.clientX - r.left, y: e.clientY - r.top }; draw(); });
    canvas.addEventListener('pointerleave', () => { hover = null; draw(); });
    ctx.on('conn', () => draw());
    const stop = onResize(canvas, draw);
    return { el: root, refresh: draw, destroy: () => { stop(); off(); }, buffer: buf };
  },
};
