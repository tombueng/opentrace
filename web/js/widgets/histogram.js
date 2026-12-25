// Histogram: distribution of the sample levels of a channel, or of the periods between rising edges (jitter), accumulated over many records.
import { el, select, toggle, button, onResize, prepCanvas } from '../ui.js';
import { frameMeasure } from '../dsp.js';
import { formatSI, formatTimeSI } from '../frames.js';

const COL = ['#ffd84a', '#3fd0ff'];
const MAX_PERIODS = 6000;

export const histogramWidget = {
  label: 'Histogram', units: { w: 8, h: 6 }, minW: 260, minH: 180,
  create(ctx) {
    const S = ctx.state;
    if (S.mode !== 'level' && S.mode !== 'period') S.mode = 'level';
    if (S.ch !== 0 && S.ch !== 1) S.ch = 0;
    if (typeof S.accumulate !== 'boolean') S.accumulate = true;
    let levels = new Float64Array(256), periods = [], records = 0, key = '', last = null;
    const canvas = el('canvas', { class: 'hist-canvas', attrs: { 'aria-label': 'Histogram' } }), info = el('div', { class: 'hist-info' });
    const reset = () => { levels = new Float64Array(256); periods = []; records = 0; };
    const root = el('div', { class: 'histogram-widget' },
      el('div', { class: 'wtools' },
        select([['level', 'Level distribution'], ['period', 'Period (jitter)']], S.mode, (v) => { S.mode = v; ctx.changed(); draw(); }),
        select([[0, 'CH1'], [1, 'CH2']], S.ch, (v) => { S.ch = +v; reset(); ctx.changed(); if (ctx.hub.frame) feed(ctx.hub.frame); draw(); }),
        toggle('Accumulate', S.accumulate, (v) => { S.accumulate = v; ctx.changed(); }, { title: 'Add every new record; off shows the last record only' }),
        button('Reset', () => { reset(); draw(); })),
      el('div', { class: 'spec-stage' }, canvas), info);

    function feed(f) {
      const k = `${f.status ? f.status.timebase : ''}/${f.ch[S.ch].vpc}/${S.ch}`;
      if (f.shown) { last = f; return; }
      if (k !== key) { key = k; reset(); }
      if (!S.accumulate) reset();
      last = f; records++;
      const c = f.ch[S.ch].counts;
      for (let i = 0; i < c.length; i++) levels[c[i] + 128]++;
      const m = frameMeasure(f, S.ch), r = m.risingAt;
      for (let i = 1; i < r.length; i++) periods.push((r[i] - r[i - 1]) * f.dt);
      if (periods.length > MAX_PERIODS) periods.splice(0, periods.length - MAX_PERIODS);
    }

    function draw() {
      if (!ctx.visible()) return;
      const { g, w, h } = prepCanvas(canvas), cs = getComputedStyle(root);
      const fg = cs.getPropertyValue('--fg').trim(), mute = cs.getPropertyValue('--mute').trim(), line = cs.getPropertyValue('--line').trim(), field = cs.getPropertyValue('--field').trim();
      g.fillStyle = field; g.fillRect(0, 0, w, h);
      g.font = '11px ui-monospace, Menlo, Consolas, monospace';
      const P = { l: 8, r: 8, t: 8, b: 22 }, pw = w - P.l - P.r, ph = h - P.t - P.b;
      let bars = [], lo = 0, hi = 1, fmt = (v) => String(v), mean = NaN, sd = NaN, txt = '';
      const sc = last && last.ch[S.ch].vpc ? last.ch[S.ch].vpc : 1, unit = last && last.ch[S.ch].vpc ? 'V' : 'cnt';
      if (S.mode === 'level') {
        let a = 0, b = 255, tot = 0, s1 = 0, s2 = 0;
        while (a < 255 && !levels[a]) a++; while (b > 0 && !levels[b]) b--;
        if (b >= a && last) {
          a = Math.max(0, a - 2); b = Math.min(255, b + 2);
          const n = b - a + 1, nb = Math.min(n, 96), per = n / nb;
          bars = new Array(nb).fill(0);
          for (let i = a; i <= b; i++) bars[Math.min(nb - 1, Math.floor((i - a) / per))] += levels[i];
          for (let i = 0; i < 256; i++) { const v = (i - 128) * sc; tot += levels[i]; s1 += levels[i] * v; s2 += levels[i] * v * v; }
          mean = s1 / tot; sd = Math.sqrt(Math.max(0, s2 / tot - mean * mean));
          lo = (a - 128) * sc; hi = (b + 1 - 128) * sc;
          fmt = (v) => formatSI(v, unit, 3);
          txt = `${tot ? records : 0} record(s)  ·  mean ${formatSI(mean, unit, 4)}  ·  σ ${formatSI(sd, unit, 3)}  ·  ${bars.length} bars`;
        }
      } else if (periods.length >= 2) {
        const mn = Math.min(...periods), mx = Math.max(...periods), span = Math.max(mx - mn, Math.abs(mn) * 1e-4, 1e-12), nb = 48;
        lo = mn - span * 0.05; hi = mx + span * 0.05; bars = new Array(nb).fill(0);
        for (const p of periods) bars[Math.min(nb - 1, Math.floor((p - lo) / (hi - lo) * nb))]++;
        mean = periods.reduce((x, y) => x + y, 0) / periods.length; sd = Math.sqrt(periods.reduce((x, y) => x + (y - mean) ** 2, 0) / periods.length);
        fmt = (v) => formatTimeSI(v, 4);
        txt = `${periods.length} periods  ·  mean ${formatTimeSI(mean, 5)}  ·  σ ${formatTimeSI(sd, 3)}  ·  pk-pk ${formatTimeSI(mx - mn, 3)}`;
      }
      info.textContent = txt || (S.mode === 'period' ? 'Needs a periodic signal with at least two rising edges per record.' : 'No data.');
      g.strokeStyle = line; g.beginPath(); g.moveTo(P.l, P.t + ph + 0.5); g.lineTo(P.l + pw, P.t + ph + 0.5); g.stroke();
      if (!bars.length) return;
      const mx = Math.max(...bars) || 1, bw = pw / bars.length;
      g.fillStyle = cs.getPropertyValue(S.ch ? '--c2' : '--c1').trim() || COL[S.ch];
      bars.forEach((v, i) => { const bh = v / mx * (ph - 4); g.globalAlpha = 0.85; g.fillRect(P.l + i * bw + 0.5, P.t + ph - bh, Math.max(1, bw - 1), bh); });
      g.globalAlpha = 1;
      if (Number.isFinite(mean)) { const xx = P.l + (mean - lo) / (hi - lo) * pw; g.strokeStyle = fg; g.setLineDash([4, 3]); g.beginPath(); g.moveTo(xx, P.t); g.lineTo(xx, P.t + ph); g.stroke(); g.setLineDash([]); }
      g.fillStyle = mute; g.textBaseline = 'top'; g.textAlign = 'left'; g.fillText(fmt(lo), P.l, P.t + ph + 5);
      g.textAlign = 'center'; g.fillText(fmt((lo + hi) / 2), P.l + pw / 2, P.t + ph + 5); g.textAlign = 'right'; g.fillText(fmt(hi), P.l + pw, P.t + ph + 5); g.textAlign = 'left';
    }

    ctx.on('frame', (f) => { feed(f); draw(); });
    ctx.on('conn', (c) => { if (!c.connected) { reset(); last = null; draw(); } });
    if (ctx.hub.frame) feed(ctx.hub.frame);
    const stop = onResize(canvas, draw);
    return { el: root, refresh: draw, destroy: stop };
  },
};
