// Demodulator: AM envelope, FM frequency curve and PM phase of a captured record (or of the part between the time cursors), with carrier frequency,
// modulation depth, deviation, modulation frequency and a signal to noise estimate. The demodulated curve can be sent to the Audio widget.
// A record is 4064 samples with dead time before the next one: this is an analysis of what was captured, not a radio receiver.
import { el, select, toggle, button, onResize, prepCanvas, themeColors, downloadBlob } from '../ui.js';
import { TRIG_INDEX, formatSI, formatFreqSI } from '../frames.js';
import { parseSi } from '../analysis/histsearch.js';
import { demodulate, curveOf } from '../media/demod.js';
import { shotLayout } from '../media/shots.js';
import { injectMediaCss, frameSamples, drawPlot, fmtV, dbText, urlOverrides } from '../media/mediaui.js';

const DEFAULTS = { ch: 0, mode: 'am', range: 'record', pre: '', post: 'auto', fwd: false };
const MODE_LABEL = { am: 'AM envelope', fm: 'FM frequency', pm: 'PM phase' };

export const demodWidget = {
  label: 'Demodulator', units: { w: 12, h: 8 }, minW: 380, minH: 300,
  create(ctx) {
    injectMediaCss(); shotLayout(ctx);
    const hub = ctx.hub, S = ctx.state; for (const [k, v] of Object.entries(DEFAULTS)) if (S[k] === undefined) S[k] = v;
    urlOverrides(S, DEFAULTS, 'd');
    let res = null, unit = 'V', used = null, err = '';
    const rfCanvas = el('canvas', { attrs: { 'aria-label': 'Record with envelope' } }), outCanvas = el('canvas', { attrs: { 'aria-label': 'Demodulated curve' } });
    const kv = el('div', { class: 'm-kv' }), simRow = el('div', { class: 'm-row', hidden: true });
    const preIn = el('input', { type: 'text', class: 'm-num', value: S.pre, placeholder: 'off', title: 'Low pass on the RF signal before the demodulation (Hz, e.g. 300k); empty = off', attrs: { 'aria-label': 'Low pass before the demodulation' } });
    const postIn = el('input', { type: 'text', class: 'm-num', value: S.post === 'auto' ? 'auto' : S.post, title: 'Low pass on the demodulated curve (Hz); auto = 8 x the modulation frequency; off = none', attrs: { 'aria-label': 'Low pass after the demodulation' } });
    const apply = () => { S.pre = preIn.value.trim(); const v = postIn.value.trim().toLowerCase(); S.post = v === '' || v === 'auto' ? 'auto' : v === 'off' || v === '0' ? 0 : parseSi(v) > 0 ? parseSi(v) : 'auto'; postIn.value = S.post === 'auto' ? 'auto' : S.post === 0 ? 'off' : String(S.post); ctx.changed(); compute(hub.frame); paint(); };
    preIn.addEventListener('change', apply); postIn.addEventListener('change', apply);
    const fwdTog = toggle('To Audio', S.fwd, (v) => { S.fwd = v; ctx.changed(); if (v) publish(); }, { title: 'Send the demodulated curve of every new record to the Audio widget (source "Demodulator")' });
    const note = el('details', { class: 'm-note' }, el('summary', {}, el('b', { textContent: 'One record at a time, not a radio. ' }), 'Dead time between records; click for details.'),
      'The scope delivers 4064 samples, then dead time (about 2 ms read-out, 130 to 200 records a second at best), not a gapless stream. So this demodulates what was captured; it does not receive a station. A real AM broadcast can be heard only chopped up through the Audio widget, FM not at all; gapless reception needs a streaming acquisition (FPGA design, later). Carrier and modulation must both fit into the record: at least three periods of the modulation, and the sample rate must be well above the carrier (five samples per carrier period or more). Accuracy on synthetic signals at 30 dB signal to noise: carrier within 1 %, AM depth within 2 percentage points, FM deviation within 5 %.');
    const root = el('div', { class: 'media-widget demod-widget' },
      el('div', { class: 'wtools' },
        select([[0, 'CH1'], [1, 'CH2']], S.ch, (v) => { S.ch = +v; ctx.changed(); compute(hub.frame); paint(); }),
        select([['am', 'AM'], ['fm', 'FM'], ['pm', 'PM']], S.mode, (v) => { S.mode = v; ctx.changed(); paint(); if (S.fwd) publish(); }, { title: 'Which demodulated curve is shown and sent to the Audio widget' }),
        select([['record', 'Whole record'], ['cursors', 'Between the time cursors']], S.range, (v) => { S.range = v; ctx.changed(); compute(hub.frame); paint(); }, { title: 'Part of the record to demodulate (the time cursors are set in the Cursors widget or the scope view)' }),
        el('label', { title: 'Low pass before the demodulation' }, 'pre LP', preIn), el('label', { title: 'Low pass after the demodulation' }, 'post LP', postIn),
        fwdTog, button('Send now', () => publish(true), { title: 'Send the shown curve to the Audio widget once' }),
        button('CSV', () => { const x = inst.exportCsv(); if (x) downloadBlob(x.name, x.text, 'text/csv'); }, { title: 'Save the demodulated curve as CSV' })),
      el('div', { class: 'm-body' }, el('div', { class: 'm-stage' }, rfCanvas), el('div', { class: 'm-stage' }, outCanvas), kv, simRow, note));

    function compute(f) {
      res = null; err = '';
      if (!f) return;
      let range = null;
      if (S.range === 'cursors' && hub.cursors.t.on) { const a = Math.round(TRIG_INDEX + Math.min(hub.cursors.t.a, hub.cursors.t.b)), b = Math.round(TRIG_INDEX + Math.max(hub.cursors.t.a, hub.cursors.t.b)); range = { a, b }; }
      const smp = frameSamples(f, S.ch, range);
      unit = smp.unit; used = { n: smp.x.length, whole: !range, a: range ? range.a : 0 };
      if (smp.x.length < 64) { err = 'Too few samples between the cursors (at least 64).'; return; }
      try {
        const pre = S.pre ? parseSi(S.pre) : 0;
        res = demodulate(smp.x, 1 / f.dt, { preLp: pre > 0 ? pre : 0, postLp: S.post });
        res.dt = f.dt; res.ch = S.ch; res.seq = f.seq;
      } catch (e) { err = String(e.message || e); }
    }
    const curve = () => (res ? curveOf(res, S.mode) : null);
    function publish(force = false) {
      if (!res || !(S.fwd || force)) return;
      const c = curve();
      hub.demodOut = { data: c.data, fs: res.fs, label: `${c.label}, CH${S.ch + 1}`, mode: S.mode, seq: res.seq, time: Date.now(), unit: c.unit };
      hub.emit('demod', hub.demodOut);
    }

    function cell(label, value, cls = '') { return el('div', { class: cls }, el('b', { textContent: value }), el('span', { textContent: label })); }
    function paintInfo() {
      if (err) { kv.replaceChildren(cell('Problem', err, 'bad')); return; }
      if (!res) { kv.replaceChildren(cell('Status', 'waiting for a record')); return; }
      const r = res, cells = [];
      cells.push(cell('Carrier', formatFreqSI(r.carrier.hz, 5), r.carrier.hz > 0 ? '' : 'warn'));
      cells.push(cell('Modulation', r.mod.hz > 0 && r.kind !== 'none' ? formatFreqSI(r.mod.hz, 4) : '-', r.mod.reliable ? '' : 'warn'));
      if (S.mode === 'am') { cells.push(cell('AM depth', `${(r.am.depth * 100).toFixed(1)} %`, r.am.over ? 'bad' : r.kind.startsWith('am') ? 'good' : '')); cells.push(cell('Carrier amplitude', fmtV(r.am.carrierAmp, unit))); }
      if (S.mode === 'fm') { cells.push(cell('FM deviation (peak)', formatFreqSI(r.fm.devHz, 4), r.kind.endsWith('angle') ? 'good' : '')); cells.push(cell('Index (dev / fmod)', r.fm.index.toFixed(2))); }
      if (S.mode === 'pm') { cells.push(cell('PM deviation (peak)', `${r.pm.devRad.toFixed(3)} rad`, r.kind.endsWith('angle') ? 'good' : '')); cells.push(cell('= degrees', `${(r.pm.devRad * 180 / Math.PI).toFixed(1)} deg`)); }
      cells.push(cell('Signal to noise', dbText(r.snrDb), r.snrDb > 20 ? 'good' : r.snrDb > 10 ? '' : 'warn'));
      cells.push(cell('Modulation type', { am: 'AM', angle: 'FM / PM', 'am+angle': 'AM and FM / PM', none: 'none found' }[r.kind], r.kind === 'none' ? 'warn' : ''));
      cells.push(cell('Cycles of modulation', r.mod.cycles.toFixed(1), r.mod.reliable ? '' : 'warn'));
      cells.push(cell('Low pass (pre / post)', `${r.preLp ? formatFreqSI(r.preLp, 3) : 'off'} / ${r.postLp ? formatFreqSI(r.postLp, 3) : 'off'}`));
      cells.push(cell('Samples used', `${used.n}${used.whole ? '' : ' (cursors)'}  at ${formatSI(r.fs, 'Hz', 3)}`));
      kv.replaceChildren(...cells);
    }

    function paint() {
      paintInfo();
      if (!ctx.visible()) return;
      const C = themeColors(), pr = prepCanvas(rfCanvas);
      if (!res) { drawPlot(pr.g, pr.w, pr.h, [], { colors: C }); const po = prepCanvas(outCanvas); drawPlot(po.g, po.w, po.h, [], { colors: C }); return; }
      const f = hub.frame, c = f.ch[S.ch], sc = c.vpc || 1, a0 = used.a, n = used.n, dt = res.dt;
      const rf = new Float64Array(n); for (let i = 0; i < n; i++) rf[i] = c.counts[a0 + i] * sc;
      const tf = (v) => formatSI(v, 's', 3).replace(' ', ''), col = C[S.ch ? 'c2' : 'c1'] || '#ffd84a', series = [{ y: rf, x0: 0, dx: dt, color: col, width: 1, alpha: 0.9 }];
      const ey = res.am.env, eneg = ey.map((v) => -v);
      if (S.mode === 'am') { series.push({ y: ey, x0: res.t0, dx: dt, color: C.acc || '#4da3ff', width: 1.6 }, { y: eneg, x0: res.t0, dx: dt, color: C.acc || '#4da3ff', width: 1.6 }); }
      drawPlot(pr.g, pr.w, pr.h, series, { colors: C, xf: tf, yf: (v) => fmtV(v, unit).replace(' ', ''), title: `CH${S.ch + 1} record${S.mode === 'am' ? ' and envelope' : ''}`, pad: { l: 58, r: 8, t: 8, b: 18 } });
      const cv = res, po = prepCanvas(outCanvas);
      let y, label, yf;
      if (S.mode === 'am') { y = cv.am.env; label = 'AM: envelope'; yf = (v) => fmtV(v, unit).replace(' ', ''); }
      else if (S.mode === 'fm') { y = cv.fm.inst; label = 'FM: instantaneous frequency'; yf = (v) => formatSI(v, 'Hz', 4).replace(' ', ''); }
      else { y = cv.pm.phase; label = 'PM: phase minus carrier'; yf = (v) => `${v.toFixed(2)} rad`; }
      drawPlot(po.g, po.w, po.h, [{ y, x0: cv.t0, dx: dt, color: '#52d68a', width: 1.6 }], { colors: C, xf: tf, yf, title: `${label}${cv.postLp ? `  (low pass ${formatFreqSI(cv.postLp, 3)})` : ''}`, x0: 0, x1: n * dt, pad: { l: 58, r: 8, t: 8, b: 18 } });
    }

    // simulator: change what the source modulates (only for the carriers of the simulator)
    function simPanel() {
      const sc = hub.simScope, src = sc && sc.src;
      simRow.hidden = !(hub.sim && src && src.mod && src.set);
      if (simRow.hidden) return;
      const p = src.params, set = (q) => { src.set(q); hub.lastState = -1; hub.cycle(); };
      const rows = [el('span', { class: 'muted', textContent: 'Simulator source:' })];
      if (src.mod === 'am') rows.push(el('label', {}, `depth ${(p.depth * 100).toFixed(0)} %`, el('input', { type: 'range', class: 'rng', min: '0', max: '120', step: '5', value: String(p.depth * 100), attrs: { 'aria-label': 'Simulated AM depth' }, on: { input: (e) => set({ depth: +e.target.value / 100 }) } })));
      if (src.mod === 'fm') rows.push(select([[1000, 'dev 1 kHz'], [2000, 'dev 2 kHz'], [5000, 'dev 5 kHz'], [10000, 'dev 10 kHz'], [20000, 'dev 20 kHz']], p.dev, (v) => set({ dev: +v }), { attrs: { 'aria-label': 'Simulated FM deviation' } }));
      if (src.mod === 'pm') rows.push(select([[0.5, '0.5 rad'], [1, '1 rad'], [2, '2 rad'], [3, '3 rad']], p.pm, (v) => set({ pm: +v }), { attrs: { 'aria-label': 'Simulated phase deviation' } }));
      rows.push(select([[500, 'mod 500 Hz'], [1000, 'mod 1 kHz'], [1500, 'mod 1.5 kHz'], [2000, 'mod 2 kHz'], [3000, 'mod 3 kHz']], p.fm, (v) => set({ fm: +v }), { attrs: { 'aria-label': 'Simulated modulation frequency' } }));
      simRow.replaceChildren(...rows);
    }

    const onFrame = (f) => { compute(f); paint(); publish(); };
    ctx.on('frame', onFrame);
    ctx.on('cursors', () => { if (S.range === 'cursors') { compute(hub.frame); paint(); } });
    ctx.on('conn', (c) => { simPanel(); if (!c.connected) { res = null; paint(); } });
    ctx.on('simsource', () => simPanel());
    if (hub.frame) compute(hub.frame);
    simPanel();
    const stop = onResize(rfCanvas, paint), stop2 = onResize(outCanvas, paint);
    paint();
    const inst = {
      el: root, refresh: paint, destroy: () => { stop(); stop2(); },
      exportCsv: () => { if (!res) return null; const c = curve(); return { name: `opentrace-demod-${S.mode}-ch${S.ch + 1}.csv`, text: `time_s,${c.label.replace(/,/g, ' ')} (${c.unit})\n${Array.from(c.data, (v, i) => `${(res.t0 + i * res.dt).toExponential(6)},${v.toExponential(6)}`).join('\n')}\n` }; },
      api: { get result() { return res; } },
    };
    return inst;
  },
};
