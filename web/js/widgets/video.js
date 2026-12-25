// Video: analog composite video (PAL and NTSC, luma only) from the records of the scope.
//   Line view     one line as a curve with levels in IRE (NTSC) or percent of white (PAL): sync amplitude, blanking, white level, burst present or not.
//   Slow scan     lines of many records put into a grey picture, with captured lines, coverage and age of every line.
// Not real-time video: a record holds a few dozen lines at best and a line can only be numbered when the field sync lies in the same record (a few
// percent of the records); the other lines need a video line trigger (the simulator can imitate one). Colour is not decoded, only the burst presence.
import { el, select, button, onResize, prepCanvas, themeColors } from '../ui.js';
import { TRIG_INDEX, formatSI, formatFreqSI } from '../frames.js';
import { analyzeRecord, ScanBuffer } from '../media/video.js';
import { NORMS } from '../media/videosim.js';
import { shotLayout } from '../media/shots.js';
import { injectMediaCss, frameSamples, drawPlot, urlOverrides } from '../media/mediaui.js';

const DEFAULTS = { ch: 0, norm: 'auto', view: 'line', pick: 'record', idx: 1, field: 'A', line: 100, width: 320, assign: 'vsync', age: 30, fields: 'both', manual: 100 };
const ageText = (ms) => (ms === null ? '-' : ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} s`);

export const videoWidget = {
  label: 'Video', units: { w: 12, h: 9 }, minW: 400, minH: 320,
  create(ctx) {
    injectMediaCss(); shotLayout(ctx);
    const hub = ctx.hub, S = ctx.state; for (const [k, v] of Object.entries(DEFAULTS)) if (S[k] === undefined) S[k] = v;
    urlOverrides(S, DEFAULTS, 'v');
    const scan = new ScanBuffer('pal', S.width);
    let an = null, unit = 'V', frame = null, msg = '', scanNorm = 'pal', off = null;
    const canvas = el('canvas', { attrs: { 'aria-label': 'Video line or slow scan picture' } });
    const kv = el('div', { class: 'm-kv' }), statEl = el('div', { class: 'm-row' }), msgEl = el('div', { class: 'm-row' }, '');
    const manualIn = el('input', { type: 'number', class: 'm-num', min: '1', max: '400', value: String(S.manual), title: 'Manual assignment: the trigger point of every record is on this line of the field', attrs: { 'aria-label': 'Line at the trigger point' } });
    manualIn.addEventListener('change', () => { S.manual = Math.max(1, Math.min(400, +manualIn.value || 1)); ctx.changed(); });
    const idxIn = el('input', { type: 'number', class: 'm-num', min: '1', max: '99', value: String(S.idx), title: 'Which line of the record is shown (1 = the first complete line)', attrs: { 'aria-label': 'Line of the record' } });
    idxIn.addEventListener('change', () => { S.idx = Math.max(1, Math.min(99, +idxIn.value || 1)); ctx.changed(); paint(); });
    const lineIn = el('input', { type: 'number', class: 'm-num', min: '1', max: '400', value: String(S.line), title: 'Line N of the field (1 = the first line after the field sync)', attrs: { 'aria-label': 'Line of the field' } });
    lineIn.addEventListener('change', () => { S.line = Math.max(1, Math.min(400, +lineIn.value || 1)); ctx.changed(); paint(); });
    const set = (k, v, redo = true) => { S[k] = v; ctx.changed(); showTools(); if (redo && frame) { analyse(frame, false); } paint(); };
    const tools = el('div', { class: 'wtools' });
    const mk = {
      ch: select([[0, 'CH1'], [1, 'CH2']], S.ch, (v) => { set('ch', +v); scan.reset(); }, { title: 'Channel with the video signal (CH2 can carry the composite sync of the simulator)' }),
      norm: select([['auto', 'Norm: auto'], ['pal', 'PAL'], ['ntsc', 'NTSC']], S.norm, (v) => { set('norm', v); scan.reset(); }, { title: 'Auto decides by the line frequency (15625 Hz PAL, 15734 Hz NTSC)' }),
      view: select([['line', 'Line view'], ['scan', 'Slow scan']], S.view, (v) => set('view', v, false), { title: 'One line as a curve, or the picture assembled from many records' }),
      pick: select([['record', 'Line of the record'], ['field', 'Line N of the field']], S.pick, (v) => set('pick', v, false), { title: 'The line view shows the n-th line of the record, or a numbered line of the field (needs the field sync in the record or a line trigger; else the stored copy of the slow scan)' }),
      field: select([['A', 'Field A'], ['B', 'Field B']], S.field, (v) => set('field', v, false)),
      width: select([160, 240, 320, 480, 640].map((v) => [v, `${v} px`]), S.width, (v) => { S.width = +v; scan.setNorm(scanNorm, S.width); ctx.changed(); if (frame) analyse(frame, false); paint(); }, { title: 'Pixels per line of the picture (the record has a sample every 0.2 us at best a few hundred per line)' }),
      assign: select([['vsync', 'Numbers: field sync'], ['trigger', 'Numbers: sim line trigger'], ['manual', 'Numbers: manual line']], S.assign, (v) => set('assign', v), { title: 'Where the line numbers come from. Field sync: found inside the record (a few percent of the records only). Simulator line trigger: the simulator starts every record on another line, like a scope with a video line trigger. Manual: you say on which line the trigger point of the records lies' }),
      age: select([[10, 'fade 10 s'], [30, 'fade 30 s'], [120, 'fade 2 min'], [600, 'fade 10 min']], S.age, (v) => set('age', +v, false), { title: 'Older lines are paler; after this time they are at 25 %' }),
      fields: select([['both', 'both fields'], ['A', 'field A only'], ['B', 'field B only']], S.fields, (v) => set('fields', v, false), { title: 'Interlace: the picture rows of the two half pictures alternate' }),
    };
    function showTools() {
      const items = [mk.ch, mk.norm, mk.view];
      if (S.view === 'line') { items.push(mk.pick, S.pick === 'record' ? el('label', {}, 'line', idxIn) : el('span', { class: 'bar-group', style: { display: 'inline-flex', gap: '.3rem' } }, mk.field, el('label', {}, 'line', lineIn))); }
      else { items.push(mk.width, mk.assign); if (S.assign === 'manual') items.push(el('label', {}, 'line', manualIn)); items.push(mk.age, mk.fields, button('Clear', () => { scan.reset(); paint(); }, { title: 'Throw the collected lines away' }), button('PNG', () => savePng(), { title: 'Save the picture as PNG' })); }
      tools.replaceChildren(...items);
    }
    showTools();
    const note = el('details', { class: 'm-note' }, el('summary', {}, el('b', { textContent: 'Slow scan, not real-time video. ' }), 'Records with dead time, about 3 % of the lines live; click for details.'),
      'A record is 4064 samples with dead time before the next one: a few dozen lines, then a gap. Of a 25 or 30 pictures a second signal, a free-running scope sees about 3 % of the lines live. The picture is put together from lines of many records taken at different moments (older lines are paler, moving parts smear). Line numbers need the field sync inside the record (found in a few percent of the records) or a video line trigger. Luma only; the colour burst is only detected, colour is not decoded. Real-time video needs a streaming acquisition (FPGA design, later).');
    const root = el('div', { class: 'media-widget video-widget' }, tools, el('div', { class: 'm-body' }, el('div', { class: 'm-stage' }, canvas), statEl, kv, msgEl, note));

    function hintOf(f) {
      if (S.assign === 'trigger') { const sc = hub.simScope, h = sc && sc.src && sc.src.lastHint; return h && !f.replay && !f.shown ? { field: h.field, k: h.k, t: TRIG_INDEX * f.dt, tol: 4e-6 } : null; }
      if (S.assign === 'manual') return { field: S.field, k: Math.max(0, S.manual - 1), t: TRIG_INDEX * f.dt, tol: 4e-6 };
      return null;
    }
    function analyse(f, add) {
      frame = f;
      const smp = frameSamples(f, S.ch); unit = smp.unit;
      try {
        an = analyzeRecord(smp.x, f.dt, { norm: S.norm, width: S.width, hint: add || S.assign !== 'trigger' ? hintOf(f) : null });
        an.dt = f.dt; an.x = smp.x; msg = '';
      } catch (e) { an = null; msg = `Analysis failed: ${e.message || e}`; return; }
      if (an.norm && (an.norm.sure || an.norm.forced) && an.norm.key !== scanNorm) { scanNorm = an.norm.key; scan.setNorm(scanNorm, S.width); }
      if (add && an.ok) scan.add(an, Date.now());
    }

    const cell = (label, value, cls = '') => el('div', { class: cls }, el('b', { textContent: value, title: value }), el('span', { textContent: label }));
    const vtxt = (v) => (unit === 'V' ? formatSI(v, 'V', 3) : `${+v.toPrecision(3)} cnt`);
    function chosenLine() {
      if (!an || !an.ok) return null;
      if (S.pick === 'record') { const L = an.lines.filter((l) => l.wave); return L[Math.min(L.length, S.idx) - 1] || null; }
      const hit = an.lines.find((l) => l.field === S.field && l.k === S.line - 1 && l.wave);
      return hit || null;
    }
    function paintInfo() {
      const cells = [];
      if (!an) { kv.replaceChildren(cell('Status', 'waiting for a record')); return; }
      if (!an.ok) { kv.replaceChildren(cell('No video found', an.reason, 'bad'), ...(an.levels ? [cell('Levels', `tip ${vtxt(an.levels.tip)}, blank ${vtxt(an.levels.blank)}`)] : [])); return; }
      const g = an.grid, N = NORMS[an.norm.key], L = chosenLine();
      cells.push(cell('Norm', `${an.norm.name}${an.norm.forced ? ' (set)' : an.norm.sure ? '' : ' (not sure)'}`, an.norm.sure || an.norm.forced ? 'good' : 'warn'));
      const ppm = (g.lineHz / N.lineHz - 1) * 1e6;
      cells.push(cell(`Line frequency (${ppm >= 0 ? '+' : ''}${ppm.toFixed(0)} ppm)`, formatFreqSI(g.lineHz, 6)));
      const vs = an.vsync;
      cells.push(cell(vs.found && vs.complete ? `Field sync: ${vs.nBroad} broad pulses` : 'Field sync in record', vs.found ? (vs.complete ? `yes, field ${vs.field}` : 'partly, no numbers') : 'no', vs.complete ? 'good' : 'warn'));
      cells.push(cell('Lines numbered', `${an.numbered} of ${an.lines.length}`, an.numbered ? 'good' : 'warn'));
      if (L) {
        const m = L.m, ire = (v) => ((v - m.blank) / m.syncAmp * -N.syncIre);
        cells.push(cell('Selected line', L.k !== null ? `field ${L.field}, line ${L.k + 1}` : 'not numbered'));
        cells.push(cell(`Sync amplitude (${(-N.syncIre).toFixed(1)} ${N.unit})`, vtxt(m.syncAmp)));
        cells.push(cell('Blanking level', vtxt(m.blank)));
        cells.push(cell(`Sync tip (${ire(m.tip).toFixed(1)} ${N.unit})`, vtxt(m.tip)));
        cells.push(cell('White (95 % of the line)', `${ire(m.white).toFixed(0)} ${N.unit}`));
        cells.push(cell(`Colour burst ${N.key === 'pal' ? '4.43' : '3.58'} MHz`, !m.burstResolvable ? 'not resolvable' : m.burstPresent ? `present, ${vtxt(m.burstPp)} pp` : 'absent', m.burstPresent ? 'good' : m.burstResolvable ? '' : 'warn'));
        if (!m.burstResolvable) cells.push(cell('Burst needs', `dt ≤ 0.4 µs (now ${formatSI(an.dt, 's', 2)})`, 'warn'));
        if (N.key === 'ntsc') cells.push(cell('Setup (black)', '7.5 IRE assumed'));
      } else cells.push(cell('Selected line', S.pick === 'field' ? `field ${S.field}, line ${S.line}: not in this record` : `record has ${an.lines.length} line(s), none ${S.idx}`, 'warn'));
      kv.replaceChildren(...cells);
    }
    function paintStat() {
      const st = scan.stats(Date.now()), N = scan.N;
      statEl.replaceChildren(el('span', { class: 'm-big', textContent: `Lines captured ${st.captured} of ${st.total} (${N.name})` }), el('span', { textContent: `picture lines ${st.picture} of ${st.pictureTotal}  ·  coverage ${(st.coverage * 100).toFixed(st.coverage < 0.1 ? 1 : 0)} %` }),
        el('span', { class: 'muted', textContent: `records ${st.records}, with numbered lines ${st.numberedRecords}  ·  newest line ${ageText(st.newestMs)}, oldest ${ageText(st.oldestMs)} old` }));
      msgEl.replaceChildren(el('span', { class: 'muted', textContent: msg || (S.assign === 'trigger' && !(hub.simScope && hub.simScope.src && hub.simScope.src.lastHint) ? 'Simulator line trigger: choose the simulator source "PAL / NTSC test picture, simulated line trigger".' : S.assign === 'vsync' && st.records > 8 && st.numberedRecords / st.records < 0.3 ? `Only ${st.numberedRecords} of ${st.records} records contained a field sync: the lines near the field sync are numbered, the middle of the picture needs a line trigger.` : '') }));
    }

    const off2 = () => off || (off = document.createElement('canvas'));
    function drawScan(g, w, h, C) {
      g.fillStyle = C.field; g.fillRect(0, 0, w, h);
      const im = scan.render(Date.now(), { ageMs: S.age * 1000, fields: S.fields }), c = off2();
      if (c.width !== im.width || c.height !== im.height) { c.width = im.width; c.height = im.height; }
      c.getContext('2d').putImageData(new ImageData(im.data, im.width, im.height), 0, 0);
      const ar = 4 / 3, pad = 8; let ph = h - 2 * pad, pw = ph * ar;
      if (pw > w - 2 * pad) { pw = w - 2 * pad; ph = pw / ar; }
      const x0 = Math.round((w - pw) / 2), y0 = Math.round((h - ph) / 2);
      g.imageSmoothingEnabled = true; g.drawImage(c, x0, y0, pw, ph);
      g.strokeStyle = C.line; g.strokeRect(x0 + 0.5, y0 + 0.5, pw, ph);
      g.font = '11px ui-monospace, Menlo, Consolas, monospace'; g.fillStyle = C.mute; g.textAlign = 'left'; g.textBaseline = 'top';
      g.fillText(`${scan.N.name}  ${scan.width} × ${scan.height}  (shown 4:3)  ·  slow scan of many records`, x0 + 6, y0 + 4);
      const st = scan.stats(Date.now());
      if (!st.captured) { g.fillStyle = C.fg; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText('No numbered lines yet', w / 2, h / 2 - 10); g.fillStyle = C.mute; g.fillText(S.assign === 'vsync' ? 'Needs the field sync inside a record, or a line trigger (see "Numbers")' : 'Waiting for records', w / 2, h / 2 + 10); }
      g.textAlign = 'left'; g.textBaseline = 'alphabetic';
    }
    function drawLine(g, w, h, C) {
      const L = chosenLine();
      let wave = null, stored = null, N = an && an.ok ? NORMS[an.norm.key] : NORMS[scanNorm];
      if (L) wave = L.wave;
      else if (an && an.ok && S.pick === 'field') { const sl = scan.get(S.field, S.line - 1); if (sl && sl.wave) { wave = sl.wave; stored = Date.now() - sl.t; } }
      if (!wave) { drawPlot(g, w, h, [], { colors: C }); g.fillStyle = C.mute; g.textAlign = 'center'; g.fillText(an && !an.ok ? an.reason : an ? 'This line is not in the record and not yet in the slow scan' : 'No data', w / 2, h / 2 + 22); g.textAlign = 'left'; return; }
      const us = 1e6, y = wave.ire, col = C[S.ch ? 'c2' : 'c1'];
      const ylo = Math.min(-N.syncIre * 1.25 * -1, -60), r = drawPlot(g, w, h, [{ y, x0: wave.t0 * us, dx: wave.dt * us, color: col, width: 1.3 }], { colors: C, y0: Math.min(ylo, Math.min(...y) - 5), y1: Math.max(110, Math.max(...y) + 5), xf: (v) => `${+v.toFixed(0)} µs`, yf: (v) => `${Math.round(v)}`, pad: { l: 40, r: 8, t: 8, b: 18 } });
      if (!r) return;
      const P = r.plot, band = (a, b, color, label) => { const xa = r.X(a), xb = r.X(b); g.fillStyle = color; g.globalAlpha = 0.14; g.fillRect(xa, P.y, xb - xa, P.h); g.globalAlpha = 1; g.fillStyle = C.mute; g.font = '10px system-ui, sans-serif'; g.textAlign = 'center'; g.fillText(label, (xa + xb) / 2, P.y + 11); };
      band(0, N.syncUs, '#ef6b6b', 'sync'); band(N.syncUs + (N.key === 'pal' ? 0.9 : 0.6), N.syncUs + (N.key === 'pal' ? 0.9 : 0.6) + N.burstCycles / N.fsc * 1e6, '#e5b34a', 'burst');
      band(N.activeStartUs, N.activeStartUs + N.activeLenUs, '#52d68a', 'active picture');
      g.setLineDash([3, 4]); g.strokeStyle = C.mute; g.fillStyle = C.mute; g.textAlign = 'right';
      for (const [v, t] of [[N.syncIre, 'sync tip'], [0, 'blank'], ...(N.key === 'ntsc' ? [[7.5, 'black 7.5']] : []), [100, 'white 100']]) { const yy = Math.round(r.Y(v)) + 0.5; g.beginPath(); g.moveTo(P.x, yy); g.lineTo(P.x + P.w, yy); g.stroke(); g.fillText(`${t}`, P.x + P.w - 4, yy - 3); }
      g.setLineDash([]); g.textAlign = 'left'; g.fillStyle = C.mute; g.font = '11px ui-monospace, Menlo, Consolas, monospace';
      g.fillText(`${N.name} line${L && L.k !== null ? `, field ${L.field}, line ${L.k + 1}` : L ? ' (not numbered)' : ''}${stored !== null ? `, stored copy ${ageText(stored)} old` : ''}  ·  ${N.unit === 'IRE' ? 'IRE' : '% of white'} from the measured sync amplitude`, P.x + 6, P.y + P.h - 6);
    }
    function paint() {
      kv.hidden = S.view === 'scan';
      paintInfo(); paintStat();
      if (!ctx.visible()) return;
      const C = themeColors(), { g, w, h } = prepCanvas(canvas);
      g.font = '11px ui-monospace, Menlo, Consolas, monospace';
      if (S.view === 'scan') drawScan(g, w, h, C); else drawLine(g, w, h, C);
    }
    function savePng() {
      const im = scan.render(Date.now(), { ageMs: S.age * 1000, fields: S.fields }), c = document.createElement('canvas'); c.width = im.width; c.height = im.height;
      c.getContext('2d').putImageData(new ImageData(im.data, im.width, im.height), 0, 0);
      c.toBlob((b) => { if (b) { const a = el('a', { href: URL.createObjectURL(b), download: `opentrace-video-${scan.N.key}.png` }); document.body.append(a); a.click(); a.remove(); } });
    }

    let lastRecord = null;
    ctx.on('record', (f) => { lastRecord = f; if (!f.shown) { analyse(f, true); paint(); } });
    ctx.on('frame', (f) => { if (f !== lastRecord) { analyse(f, false); paint(); } });
    ctx.on('conn', (c) => { if (!c.connected) { an = null; scan.reset(); paint(); } });
    if (hub.frame) analyse(hub.frame, false);
    const stop = onResize(canvas, paint), tick = setInterval(() => { if (S.view === 'scan') paint(); }, 1000);
    paint();
    return {
      el: root, refresh: paint, destroy: () => { stop(); clearInterval(tick); },
      exportJson: () => ({ name: 'opentrace-video-scan.json', text: `${JSON.stringify({ format: 'opentrace-video-scan/1', norm: scan.N.key, stats: scan.stats(Date.now()), width: scan.width, rows: scan.height, note: 'slow scan of many records, not real-time video' }, null, 1)}\n` }),
      api: { scan, get analysis() { return an; } },
    };
  },
};
