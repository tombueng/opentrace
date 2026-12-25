// Spectrum: FFT of one channel with selectable window, size and averaging; peak table, harmonic markers, THD / SNR / SINAD.
import { el, select, toggle, button, onResize, prepCanvas, downloadBlob } from '../ui.js';
import { spectrum, averageSpectra, findPeaks, harmonics, WINDOWS } from '../dsp.js';
import { TRIG_INDEX, SAMPLES, formatSI, formatFreqSI } from '../frames.js';
import { clamp } from '../geom.js';
import { SpectrumAverager, WaterfallBuffer, AVG_MODES, COLOR_MAPS, buildLut, harmonicRows, spectrumCsv } from '../analysis/specutil.js';

const DEFAULTS = { ch: 0, window: 'hann', size: 2048, avg: 1, scale: 'db', axis: 'lin', span: 'auto', range: 100, harm: true, view: 'spec', avgMode: 'power', nharm: 10, wfRows: 96, cmap: 'heat' };
const COL = ['#ffd84a', '#3fd0ff'];
const niceMax = (v) => { const e = 10 ** Math.floor(Math.log10(v)); for (const m of [1, 1.5, 2, 3, 5, 7.5, 10]) if (m * e >= v) return m * e; return 10 * e; };

export const spectrumWidget = {
  label: 'Spectrum', units: { w: 12, h: 8 }, minW: 300, minH: 220,
  create(ctx) {
    const S = ctx.state; for (const [k, v] of Object.entries(DEFAULTS)) if (S[k] === undefined) S[k] = v;
    const avgr = new SpectrumAverager(S.avgMode, S.avg), wf = new WaterfallBuffer(S.wfRows), luts = {};
    let res = null, key = '', hover = null, wfPick = null;
    const canvas = el('canvas', { class: 'spec-canvas', attrs: { 'aria-label': 'Amplitude spectrum' } });
    const wfCanvas = el('canvas', { class: 'spec-canvas wf-canvas', attrs: { 'aria-label': 'Spectrogram: spectra over time, newest at the top. Click for a readout.' } });
    const info = el('div', { class: 'spec-info' }), peaksEl = el('div', { class: 'spec-peaks' }), wfInfo = el('div', { class: 'wf-info muted', textContent: 'Click the spectrogram for time, frequency and level.' });
    const change = (k, v, reset = true) => {
      S[k] = v; if (reset) { avgr.reset(); wf.clear(); }
      avgr.configure(S.avgMode, S.avg); wf.setCapacity(S.wfRows); showViews(); ctx.changed(); if (ctx.hub.frame) compute(ctx.hub.frame); paintInfo(); draw();
    };
    const root = el('div', { class: 'spectrum-widget' },
      el('div', { class: 'wtools' },
        select([[0, 'CH1'], [1, 'CH2']], S.ch, (v) => change('ch', +v)),
        select(Object.entries(WINDOWS), S.window, (v) => change('window', v), { title: 'Window function' }),
        select([[512, 'FFT 512'], [1024, 'FFT 1024'], [2048, 'FFT 2048'], [4096, 'FFT 4096 (padded)']], S.size, (v) => change('size', +v), { title: 'FFT length. The record has 4064 samples; 4096 pads with zeros' }),
        select([['spec', 'Spectrum'], ['wf', 'Waterfall'], ['both', 'Both']], S.view, (v) => change('view', v, false), { title: 'Amplitude spectrum, spectrogram over time, or both' }),
        select([[1, 'Avg 1'], [4, 'Avg 4'], [16, 'Avg 16'], [64, 'Avg 64']], S.avg, (v) => change('avg', +v), { title: 'Number of spectra combined (see the mode)' }),
        select(Object.entries(AVG_MODES), S.avgMode, (v) => change('avgMode', v), { title: 'How the last spectra are combined' }),
        select([['db', 'dB'], ['lin', 'Linear']], S.scale, (v) => change('scale', v, false)),
        select([['lin', 'Lin f'], ['log', 'Log f']], S.axis, (v) => change('axis', v, false)),
        select([['auto', 'Span auto'], [1, 'Span full'], [2, 'Span 1/2'], [4, 'Span 1/4'], [8, 'Span 1/8'], [16, 'Span 1/16'], [32, 'Span 1/32']], S.span, (v) => change('span', v === 'auto' ? v : +v, false), { title: 'Part of the band up to half the sample rate; auto shows the first eleven harmonics of the strongest peak' }),
        select([[60, '60 dB'], [80, '80 dB'], [100, '100 dB'], [120, '120 dB']], S.range, (v) => change('range', +v, false), { title: 'Range of the level axis in dB' }),
        select([3, 5, 8, 10, 15, 20].map((n) => [n, `${n} harm.`]), S.nharm, (v) => change('nharm', +v), { title: 'Number of harmonics marked and listed' }),
        toggle('Harmonics', S.harm, (v) => change('harm', v, false)),
        select([[32, '32 rows'], [64, '64 rows'], [96, '96 rows'], [128, '128 rows'], [192, '192 rows'], [256, '256 rows']], S.wfRows, (v) => change('wfRows', +v, false), { title: 'Spectra kept for the waterfall' }),
        select(Object.entries(COLOR_MAPS), S.cmap, (v) => change('cmap', v, false), { title: 'Colour map of the waterfall' }),
        button('CSV', () => { const x = inst.exportCsv(); if (x) downloadBlob(x.name, x.text, 'text/csv'); }, { title: 'Save the spectrum as CSV' }),
        button('Clear', () => { avgr.reset(); wf.clear(); if (ctx.hub.frame) compute(ctx.hub.frame); paintInfo(); draw(); }, { title: 'Restart averaging and the waterfall' })),
      el('div', { class: 'spec-views' }, el('div', { class: 'spec-stage spec-pane' }, canvas), el('div', { class: 'spec-stage wf-pane' }, wfCanvas)), info, wfInfo, peaksEl);
    function showViews() { root.classList.toggle('v-spec', S.view === 'spec'); root.classList.toggle('v-wf', S.view === 'wf'); root.classList.toggle('v-both', S.view === 'both'); wfInfo.hidden = S.view === 'spec'; }

    function compute(f) {
      const k = `${S.ch}/${S.window}/${S.size}/${f.status ? f.status.timebase : ''}/${f.ch[S.ch].vpc}`;
      if (k !== key) { key = k; avgr.reset(); wf.clear(); }
      const c = f.ch[S.ch], sc = c.vpc || 1, N = Math.min(S.size, SAMPLES);
      const start = clamp(TRIG_INDEX - Math.floor(N / 2), 0, c.counts.length - N), x = new Float64Array(N);
      for (let i = 0; i < N; i++) x[i] = c.counts[start + i] * sc;
      const sp = spectrum(x, 1 / f.dt, { window: S.window, size: S.size });
      let av;
      if (f.shown) av = { mag: sp.mag, n: 1 };                         // a held record is displayed as it is: no averaging, no waterfall row
      else { avgr.configure(S.avgMode, S.avg); av = avgr.add(sp.mag); wf.push(sp.mag, f.time); }
      const mag = av.mag;
      const peaks = findPeaks(mag, sp.df, { count: 8, spread: sp.lobe + 1, floorDb: 60, minBin: sp.lobe + 1 });
      const h = harmonics(mag, sp.df, { lobe: sp.lobe, maxHarm: S.nharm, minBin: sp.lobe + 1 });
      res = { mag, min: av.min, max: av.max, df: sp.df, fs: sp.fs, size: sp.size, peaks, h, unit: c.vpc ? 'V' : 'cnt', n: av.n, enbw: sp.enbw, used: sp.used, shown: !!f.shown };
    }

    const fmtAmp = (a) => (res.unit === 'V' ? formatSI(a, 'V', 3) : `${+a.toPrecision(3)} cnt`);
    const dbOf = (a) => 20 * Math.log10(Math.max(a, 1e-12));

    function paintInfo() {
      if (!res) { info.textContent = 'No data.'; peaksEl.replaceChildren(); return; }
      const h = res.h, parts = [];
      parts.push(`resolution ${formatSI(res.df, 'Hz', 3)}, ${res.shown ? 'stored record, ' : res.n > 1 ? `${res.n} ${S.avgMode === 'exp' ? 'exp. averaged' : S.avgMode === 'max' ? 'max hold' : S.avgMode === 'minmax' ? 'min/max' : 'averaged'}, ` : ''}noise bandwidth ${res.enbw.toFixed(2)} bins`);
      if (h && h.resolved) parts.push(`f0 ${formatFreqSI(h.f0, 4)}`, `THD ${h.thdPct.toFixed(h.thdPct < 10 ? 2 : 1)} % (${h.thdDb.toFixed(1)} dB)`, `SNR ${Math.min(h.snrDb, 199).toFixed(1)} dB`, `SINAD ${Math.min(h.sinadDb, 199).toFixed(1)} dB`);
      else if (h) parts.push(`f0 ${formatFreqSI(h.f0, 4)}`, 'THD: too few cycles in the record to separate the harmonics (slower time base or smaller span)');
      info.textContent = parts.join('  ·  ');
      const rows = res.peaks.slice(0, 6).map((p, i) => el('tr', {}, el('td', { textContent: String(i + 1) }), el('td', { textContent: formatFreqSI(p.freq, 5) }), el('td', { textContent: fmtAmp(p.amp) }), el('td', { textContent: `${dbOf(p.amp).toFixed(1)} dB${res.unit === 'V' ? 'V' : ''}` })));
      const hr = S.harm && res.h && res.h.resolved ? harmonicRows(res.h) : [];
      peaksEl.replaceChildren(el('table', {}, el('thead', {}, el('tr', {}, ...['#', 'Frequency', 'Amplitude (pk)', 'Level'].map((t) => el('th', { textContent: t })))), el('tbody', {}, ...rows)),
        ...(hr.length ? [el('table', { class: 'wf-harm' }, el('thead', {}, el('tr', {}, ...['H', 'Frequency', 'Level', 'rel.'].map((t) => el('th', { textContent: t })))),
          el('tbody', {}, ...hr.map((r) => el('tr', {}, el('td', { textContent: String(r.n) }), el('td', { textContent: formatFreqSI(r.freq, 4) }), el('td', { textContent: `${r.db.toFixed(1)} dB${res.unit === 'V' ? 'V' : ''}` }), el('td', { textContent: r.n === 1 ? '-' : `${r.relDb.toFixed(1)} dBc` })))))] : []));
    }

    /** Frequency axis shared by the spectrum and the waterfall. */
    function freqAxis() {
      const nyq = res.fs / 2, df = res.df;
      let fmax = nyq;
      if (S.span === 'auto') { if (res.h && res.h.f0 > 0) { const e = 10 ** Math.floor(Math.log10(res.h.f0 * 11)); fmax = Math.min(nyq, [1, 2, 5, 10].map((m) => m * e).find((x) => x >= res.h.f0 * 11)); } } else fmax = nyq / S.span;
      const logAxis = S.axis === 'log', fmin = Math.max(df, 1e-9), lo = Math.log10(fmin), hi = Math.log10(fmax);
      return { nyq, df, fmax, logAxis, fmin, lo, hi };
    }
    const PAD = { l: 56, r: 12, t: 10, b: 24 };
    const topDbOf = (peak) => Math.ceil((dbOf(peak) + 3) / 10) * 10;

    function drawWaterfall() {
      if (S.view === 'spec' || !ctx.visible()) return;
      const { g, w, h } = prepCanvas(wfCanvas), cs = getComputedStyle(root);
      const mute = cs.getPropertyValue('--mute').trim(), line = cs.getPropertyValue('--line').trim(), field = cs.getPropertyValue('--field').trim();
      g.fillStyle = field; g.fillRect(0, 0, w, h);
      g.font = '11px ui-monospace, Menlo, Consolas, monospace';
      const P = { ...PAD, b: 6 }, pw = Math.max(10, w - P.l - P.r), ph = Math.max(10, h - P.t - P.b);
      if (!res || !wf.length) { g.fillStyle = mute; g.textAlign = 'center'; g.fillText(wf.length ? 'No data' : 'The waterfall fills with every new record', w / 2, h / 2); g.textAlign = 'left'; return; }
      const ax = freqAxis(), { df, fmax, logAxis, fmin, lo, hi } = ax, kmax = Math.min(res.mag.length - 1, Math.ceil(fmax / df)), cols = Math.floor(pw), rows = wf.rows;
      let peak = 0; for (const r of rows) for (let k = 1; k <= kmax; k++) if (r.mag[k] > peak) peak = r.mag[k];
      const topDb = topDbOf(peak), range = S.range, lut = luts[S.cmap] || (luts[S.cmap] = buildLut(S.cmap));
      const colBin = new Int32Array(cols + 1);
      for (let c = 0; c <= cols; c++) { const f = logAxis ? 10 ** (lo + c / cols * (hi - lo)) : c / cols * fmax; colBin[c] = clamp(Math.round(f / df), 1, kmax); }
      const img = g.createImageData(cols, rows.length), px = new Uint32Array(img.data.buffer);
      rows.forEach((r, ri) => {
        const y = rows.length - 1 - ri;
        for (let c = 0; c < cols; c++) {
          let a0 = colBin[c], a1 = Math.max(a0, colBin[c + 1] - 1), m = 0;
          for (let k = a0; k <= a1 && k <= kmax; k++) if (r.mag[k] > m) m = r.mag[k];
          px[y * cols + c] = lut[Math.round(clamp((20 * Math.log10(Math.max(m, 1e-12)) - (topDb - range)) / range, 0, 1) * 255)];
        }
      });
      const tmp = wfScratch(cols, rows.length); tmp.getContext('2d').putImageData(img, 0, 0);
      g.imageSmoothingEnabled = false; g.drawImage(tmp, P.l, P.t, cols, ph);
      g.strokeStyle = line; g.strokeRect(P.l + 0.5, P.t + 0.5, cols, ph);
      g.fillStyle = mute; g.textAlign = 'right'; g.textBaseline = 'top'; g.fillText('now', P.l - 5, P.t); g.textBaseline = 'bottom'; g.fillText(`-${rows.length - 1}`, P.l - 5, P.t + ph); g.textAlign = 'left'; g.textBaseline = 'alphabetic';
      g.fillText(`${topDb - range} .. ${topDb} dB${res.unit === 'V' ? 'V' : ''}`, P.l + 4, P.t + ph - 4);
      wfGeom = { P, cols, ph, rows: rows.length, ax, topDb, range, kmax };
      if (wfPick) {
        const yy = P.t + (wfPick.row + 0.5) / rows.length * ph; g.strokeStyle = '#fff'; g.globalAlpha = 0.8; g.beginPath(); g.moveTo(P.l, Math.round(yy) + 0.5); g.lineTo(P.l + cols, Math.round(yy) + 0.5); g.moveTo(Math.round(P.l + wfPick.x) + 0.5, P.t); g.lineTo(Math.round(P.l + wfPick.x) + 0.5, P.t + ph); g.stroke(); g.globalAlpha = 1;
      }
    }
    let wfGeom = null, scratch = null;
    function wfScratch(w, h) { if (!scratch) scratch = document.createElement('canvas'); if (scratch.width !== w || scratch.height !== h) { scratch.width = w; scratch.height = h; } return scratch; }
    wfCanvas.addEventListener('pointerdown', (e) => {
      if (!wfGeom || !res) return;
      const r = wfCanvas.getBoundingClientRect(), x = e.clientX - r.left - wfGeom.P.l, y = e.clientY - r.top - wfGeom.P.t;
      if (x < 0 || y < 0 || x > wfGeom.cols || y > wfGeom.ph) return;
      const { ax, rows } = wfGeom, row = clamp(Math.floor(y / wfGeom.ph * rows), 0, rows - 1), age = row, rec = wf.fromNewest(age);
      const f = ax.logAxis ? 10 ** (ax.lo + x / wfGeom.cols * (ax.hi - ax.lo)) : x / wfGeom.cols * ax.fmax, k = clamp(Math.round(f / ax.df), 1, wfGeom.kmax);
      wfPick = { x, row };
      const ago = rec ? (wf.fromNewest(0).t - rec.t) / 1000 : 0;
      wfInfo.textContent = `${formatFreqSI(k * ax.df, 5)}  ${rec ? fmtAmp(rec.mag[k]) : ''}  ${rec ? dbOf(rec.mag[k]).toFixed(1) : '-'} dB  ·  ${age === 0 ? 'newest record' : `${age} record(s) ago (${ago.toFixed(1)} s)`}`;
      draw();
    });

    function draw() {
      drawWaterfall();
      if (S.view === 'wf') return;
      if (!ctx.visible()) return;
      const { g, w, h } = prepCanvas(canvas), cs = getComputedStyle(root);
      const fg = cs.getPropertyValue('--fg').trim(), mute = cs.getPropertyValue('--mute').trim(), line = cs.getPropertyValue('--line').trim(), field = cs.getPropertyValue('--field').trim();
      g.fillStyle = field; g.fillRect(0, 0, w, h);
      const P = { l: 56, r: 12, t: 10, b: 24 }, pw = Math.max(10, w - P.l - P.r), ph = Math.max(10, h - P.t - P.b);
      g.font = '11px ui-monospace, Menlo, Consolas, monospace';
      if (!res) { g.fillStyle = mute; g.textAlign = 'center'; g.fillText('No data', w / 2, h / 2); g.textAlign = 'left'; return; }
      const nyq = res.fs / 2, df = res.df;
      let fmax = nyq;
      if (S.span === 'auto') { if (res.h && res.h.f0 > 0) { const e = 10 ** Math.floor(Math.log10(res.h.f0 * 11)); fmax = Math.min(nyq, [1, 2, 5, 10].map((m) => m * e).find((x) => x >= res.h.f0 * 11)); } } else fmax = nyq / S.span;
      const logAxis = S.axis === 'log', fmin = Math.max(df, 1e-9);
      const lo = Math.log10(fmin), hi = Math.log10(fmax);
      const X = (f) => P.l + (logAxis ? (Math.log10(Math.max(f, fmin)) - lo) / (hi - lo) : f / fmax) * pw;
      let top, bot;
      const kmax = Math.min(res.mag.length - 1, Math.ceil(fmax / df));
      let peak = 0; for (let k = 1; k <= kmax; k++) if (res.mag[k] > peak) peak = res.mag[k];
      if (S.scale === 'db') { top = Math.ceil((dbOf(peak) + 3) / 10) * 10; bot = top - S.range; } else { top = niceMax(peak * 1.1 || 1); bot = 0; }
      const Y = (a) => P.t + ph - ((S.scale === 'db' ? dbOf(a) : a) - bot) / (top - bot) * ph;
      g.strokeStyle = line; g.fillStyle = mute; g.lineWidth = 1; g.textBaseline = 'middle'; g.textAlign = 'right';
      const nY = S.scale === 'db' ? Math.round((top - bot) / 10) : 5;
      for (let i = 0; i <= nY; i++) {
        const v = bot + (top - bot) * i / nY, yy = Math.round(P.t + ph - i / nY * ph) + 0.5;
        g.beginPath(); g.moveTo(P.l, yy); g.lineTo(P.l + pw, yy); g.stroke();
        g.fillText(S.scale === 'db' ? `${v.toFixed(0)}` : formatSI(v, res.unit === 'V' ? 'V' : '', 2).replace(' ', ''), P.l - 5, yy);
      }
      g.textAlign = 'center'; g.textBaseline = 'top';
      if (logAxis) {
        for (let e = Math.ceil(lo); e <= hi; e++) for (const m of [1, 2, 5]) {
          const f = m * 10 ** e; if (f < fmin || f > fmax) continue;
          const xx = Math.round(X(f)) + 0.5; g.beginPath(); g.moveTo(xx, P.t); g.lineTo(xx, P.t + ph); g.stroke();
          if (m !== 5) g.fillText(formatSI(f, 'Hz', 2).replace(' ', ''), xx, P.t + ph + 6);
        }
      } else {
        const e = 10 ** Math.floor(Math.log10(fmax / 8)), st = [1, 2, 5, 10].map((m) => m * e).find((x) => x >= fmax / 8);
        for (let f = 0; f <= fmax * 1.0001; f += st) { const xx = Math.round(X(f)) + 0.5; g.beginPath(); g.moveTo(xx, P.t); g.lineTo(xx, P.t + ph); g.stroke(); g.textAlign = xx > P.l + pw - 24 ? 'right' : 'center'; g.fillText(formatSI(f, 'Hz', 3).replace(' ', ''), xx > P.l + pw - 24 ? P.l + pw + 6 : xx, P.t + ph + 6); }
      }
      g.textAlign = 'right'; g.fillStyle = mute; g.textBaseline = 'alphabetic';
      g.fillText(S.scale === 'db' ? (res.unit === 'V' ? 'dBV (peak)' : 'dB (counts)') : (res.unit === 'V' ? 'V (peak)' : 'counts (peak)'), P.l + pw - 4, P.t + ph - 5); g.textAlign = 'left';
      g.save(); g.beginPath(); g.rect(P.l, P.t, pw, ph); g.clip();
      const col = cs.getPropertyValue(S.ch ? '--c2' : '--c1').trim() || COL[S.ch];
      g.beginPath();
      let started = false;
      const cols = Math.ceil(pw), best = new Float64Array(cols + 1).fill(-1);
      for (let k = 1; k <= kmax; k++) { const c = Math.floor(X(k * df) - P.l); if (c >= 0 && c <= cols && res.mag[k] > best[c]) best[c] = res.mag[k]; }
      let lastY = P.t + ph;
      for (let c = 0; c <= cols; c++) if (best[c] >= 0) { const yy = Y(best[c]); if (!started) { g.moveTo(P.l + c, yy); started = true; } else g.lineTo(P.l + c, yy); lastY = yy; }
      g.strokeStyle = col; g.lineWidth = 1.4; g.stroke();
      g.lineTo(P.l + pw, P.t + ph); g.lineTo(P.l, P.t + ph); g.closePath(); g.globalAlpha = 0.12; g.fillStyle = col; g.fill(); g.globalAlpha = 1;
      if (res.min) {                                               // envelope mode: the lower edge of the band the spectrum moved in
        const lowc = new Float64Array(cols + 1).fill(Infinity);
        for (let k = 1; k <= kmax; k++) { const c = Math.floor(X(k * df) - P.l); if (c >= 0 && c <= cols && res.min[k] < lowc[c]) lowc[c] = res.min[k]; }
        g.beginPath(); let st = false;
        for (let c = 0; c <= cols; c++) if (lowc[c] < Infinity) { const yy = Y(lowc[c]); if (!st) { g.moveTo(P.l + c, yy); st = true; } else g.lineTo(P.l + c, yy); }
        g.strokeStyle = col; g.globalAlpha = 0.55; g.setLineDash([2, 3]); g.stroke(); g.setLineDash([]); g.globalAlpha = 1;
      }
      if (S.harm && res.h && res.h.resolved) {
        g.setLineDash([3, 4]); g.strokeStyle = fg; g.globalAlpha = 0.5; g.fillStyle = fg; g.textBaseline = 'top'; g.textAlign = 'center';
        [{ n: 1, freq: res.h.f0 }, ...res.h.harmonics].forEach((hm) => { if (hm.freq > fmax) return; const xx = Math.round(X(hm.freq)) + 0.5; g.beginPath(); g.moveTo(xx, P.t + 12); g.lineTo(xx, P.t + ph); g.stroke(); g.fillText(String(hm.n), xx, P.t + 1); });
        g.setLineDash([]); g.globalAlpha = 1;
      }
      g.textAlign = 'left'; g.textBaseline = 'bottom'; g.fillStyle = fg;
      let lastLabel = -1e9;
      res.peaks.slice(0, 3).sort((p, q) => p.freq - q.freq).forEach((p) => {
        if (p.freq > fmax) return;
        const xx = X(p.freq), yy = Y(p.amp); g.beginPath(); g.moveTo(xx, yy - 2); g.lineTo(xx - 4, yy - 9); g.lineTo(xx + 4, yy - 9); g.closePath(); g.fillStyle = col; g.fill();
        if (xx - lastLabel > 80) { g.fillStyle = fg; g.fillText(formatFreqSI(p.freq, 4), Math.min(xx + 6, P.l + pw - 70), Math.max(yy - 8, P.t + 24)); lastLabel = xx; }
      });
      g.restore();
      if (hover && hover.x >= P.l && hover.x <= P.l + pw) {
        const f = logAxis ? 10 ** (lo + (hover.x - P.l) / pw * (hi - lo)) : (hover.x - P.l) / pw * fmax, k = clamp(Math.round(f / df), 1, res.mag.length - 1);
        const xx = X(k * df); g.strokeStyle = fg; g.globalAlpha = 0.6; g.beginPath(); g.moveTo(Math.round(xx) + 0.5, P.t); g.lineTo(Math.round(xx) + 0.5, P.t + ph); g.stroke(); g.globalAlpha = 1;
        const t = `${formatFreqSI(k * df, 5)}   ${fmtAmp(res.mag[k])}   ${dbOf(res.mag[k]).toFixed(1)} dB`;
        g.font = '11px ui-monospace, Menlo, Consolas, monospace'; g.textBaseline = 'top'; g.textAlign = 'left';
        const tw = g.measureText(t).width + 12, bx = Math.min(xx + 8, P.l + pw - tw), by = P.t + 4;
        g.fillStyle = field; g.globalAlpha = 0.9; g.fillRect(bx, by, tw, 18); g.globalAlpha = 1; g.strokeStyle = line; g.strokeRect(bx + 0.5, by + 0.5, tw, 17); g.fillStyle = fg; g.fillText(t, bx + 6, by + 3);
      }
    }

    canvas.addEventListener('pointermove', (e) => { const r = canvas.getBoundingClientRect(); hover = { x: e.clientX - r.left, y: e.clientY - r.top }; draw(); });
    canvas.addEventListener('pointerleave', () => { hover = null; draw(); });
    ctx.on('frame', (f) => { compute(f); paintInfo(); draw(); });
    ctx.on('conn', (c) => { if (!c.connected) { res = null; avgr.reset(); wf.clear(); paintInfo(); draw(); } });
    if (ctx.hub.frame) compute(ctx.hub.frame);
    paintInfo();
    const stop = onResize(canvas, draw);
    const stop2 = onResize(wfCanvas, draw);
    showViews();
    const inst = {
      el: root, refresh: () => { paintInfo(); draw(); }, destroy: () => { stop(); stop2(); },
      /** The shown spectrum as CSV ({name, text}); null without data. */
      exportCsv: () => (res ? { name: `opentrace-spectrum-ch${S.ch + 1}.csv`, text: spectrumCsv(res.mag, res.df, res.unit) } : null),
    };
    return inst;
  },
};
