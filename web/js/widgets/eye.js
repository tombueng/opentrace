// Eye diagram for serial signals: the record is folded by the unit interval (2 UI wide) and accumulated over records as a heat map.
import { el, select, toggle, button, onResize, prepCanvas, themeColors } from '../ui.js';
import { autoUi, eyeAnalyze, eyeAccumulate } from '../analysis/eye.js';
import { formatSI, formatTimeSI } from '../frames.js';

const W = 240, H = 160;
const DEFAULTS = { ch: 0, ui: 'auto', uiNs: 104166, accumulate: true };
const UI_PRESETS = [['auto', 'UI auto'], [8680.6, '115200 Bd'], [104166.7, '9600 Bd'], [2000, '500 kbit/s'], [500, '2 Mbit/s'], [52083, '19200 Bd'], [10000, '100 kbit/s'], ['manual', 'Manual ...']];

export const eyeWidget = {
  label: 'Eye', units: { w: 10, h: 8 }, minW: 260, minH: 220,
  create(ctx) {
    const S = ctx.state; for (const [k, v] of Object.entries(DEFAULTS)) if (S[k] === undefined) S[k] = v;
    let grid = new Float32Array(W * H), records = 0, res = null, last = null, key = '', ui = null;
    const canvas = el('canvas', { class: 'eye-canvas', attrs: { 'aria-label': 'Eye diagram' } }), info = el('div', { class: 'eye-info' });
    const manual = el('input', { type: 'number', class: 'num-in eye-ns', min: 1, step: 'any', value: S.uiNs, title: 'Unit interval in ns', hidden: S.ui !== 'manual' });
    manual.addEventListener('change', () => { S.uiNs = Math.max(1, +manual.value || 1000); ctx.changed(); reset(); });
    const uiSel = select(UI_PRESETS, UI_PRESETS.some((p) => String(p[0]) === String(S.ui)) ? S.ui : 'manual', (v) => { S.ui = v === 'auto' || v === 'manual' ? v : +v; if (typeof S.ui === 'number') S.uiNs = S.ui; manual.hidden = S.ui !== 'manual'; manual.value = S.uiNs; ctx.changed(); reset(); }, { title: 'Unit interval (bit time)' });
    const root = el('div', { class: 'eye-widget' },
      el('div', { class: 'wtools' }, select([[0, 'CH1'], [1, 'CH2']], S.ch, (v) => { S.ch = +v; ctx.changed(); reset(); }), uiSel, manual,
        toggle('Accumulate', S.accumulate, (v) => { S.accumulate = v; ctx.changed(); }, { title: 'Add every new record to the picture; off shows the last record only' }),
        button('Reset', () => reset())),
      el('div', { class: 'spec-stage' }, canvas), info);

    function reset() { grid = new Float32Array(W * H); records = 0; res = null; if (last) feed(last); draw(); }
    function feed(f) {
      const c = f.ch[S.ch].counts, pns = f.dt * 1e9;
      const k = `${S.ch}/${S.ui}/${S.uiNs}/${f.status ? f.status.timebase : ''}`;
      if (k !== key) { key = k; grid = new Float32Array(W * H); records = 0; }
      if (f.shown) { last = f; return; }
      last = f;
      let T;
      if (S.ui === 'auto') { ui = autoUi(c, pns); T = ui && ui.T; } else { ui = null; T = S.uiNs / pns; }
      if (!(T >= 3)) { res = null; return; }
      const r = eyeAnalyze(c, T, pns);
      if (!r) { res = null; return; }
      if (!S.accumulate) { grid = new Float32Array(W * H); records = 0; }
      eyeAccumulate(grid, W, H, c, T, r.t0, -128, 127);
      records++; res = { ...r, pns, vpc: f.ch[S.ch].vpc };
    }

    const heat = (v) => {                                    // 0..1 -> dark blue, cyan, green, yellow, red
      const stops = [[0, 6, 20], [0, 70, 160], [0, 190, 190], [120, 230, 60], [255, 220, 40], [255, 70, 30]], p = Math.min(1, v) * (stops.length - 1), i = Math.min(stops.length - 2, Math.floor(p)), t = p - i;
      return stops[i].map((a, k) => Math.round(a + (stops[i + 1][k] - a) * t));
    };
    let img = null;
    function draw() {
      if (!ctx.visible()) return;
      const { g, w, h } = prepCanvas(canvas), C = themeColors();
      g.fillStyle = '#04080b'; g.fillRect(0, 0, w, h);
      const P = { l: 44, r: 10, t: 10, b: 22 }, pw = Math.max(20, w - P.l - P.r), ph = Math.max(20, h - P.t - P.b);
      if (!res) { g.fillStyle = '#9db4bd'; g.font = '13px system-ui'; g.textAlign = 'center'; g.fillText(last ? 'No serial signal found (needs two levels and several edges). Pick a unit interval.' : 'No data', w / 2, h / 2); g.textAlign = 'left'; info.textContent = ''; return; }
      let mx = 0; for (let i = 0; i < grid.length; i++) if (grid[i] > mx) mx = grid[i];
      if (!img) img = document.createElement('canvas'); img.width = W; img.height = H;
      const ig = img.getContext('2d'), id = ig.createImageData(W, H);
      for (let i = 0; i < grid.length; i++) { const v = grid[i]; const o = i * 4; if (v > 0) { const c = heat(Math.pow(v / (mx || 1), 0.45)); id.data[o] = c[0]; id.data[o + 1] = c[1]; id.data[o + 2] = c[2]; id.data[o + 3] = 255; } else { id.data[o] = 4; id.data[o + 1] = 8; id.data[o + 2] = 11; id.data[o + 3] = 255; } }
      ig.putImageData(id, 0, 0);
      g.imageSmoothingEnabled = true; g.drawImage(img, P.l, P.t, pw, ph);
      g.strokeStyle = 'rgba(160,190,200,0.25)'; g.lineWidth = 1; g.fillStyle = '#9db4bd'; g.font = '11px ui-monospace, monospace';
      for (let i = 0; i <= 4; i++) { const x = Math.round(P.l + i * pw / 4) + 0.5; g.beginPath(); g.moveTo(x, P.t); g.lineTo(x, P.t + ph); g.stroke(); g.textAlign = 'center'; g.textBaseline = 'top'; g.fillText(i % 2 ? '' : `${i / 2} UI`, x, P.t + ph + 5); }
      const Y = (cnt) => P.t + ph - (cnt + 128) / 255 * ph;
      for (const lv of [res.low, res.mid, res.high]) { const y = Math.round(Y(lv)) + 0.5; g.setLineDash(lv === res.mid ? [4, 4] : []); g.beginPath(); g.moveTo(P.l, y); g.lineTo(P.l + pw, y); g.stroke(); g.setLineDash([]); }
      g.textAlign = 'right'; g.textBaseline = 'middle';
      for (const lv of [res.low, res.high]) g.fillText(res.vpc ? formatSI(lv * res.vpc, 'V', 2) : `${Math.round(lv)}`, P.l - 4, Y(lv));
      if (res.height > 0) { const x = P.l + 0.25 * pw, y1 = Y(res.mid + res.height / 2), y2 = Y(res.mid - res.height / 2); g.strokeStyle = C.ok || '#4cc38a'; g.lineWidth = 2; g.beginPath(); g.moveTo(x, y1); g.lineTo(x, y2); g.stroke(); }
      const T = res.T * res.pns * 1e-9, v = res.vpc || 1, u = res.vpc ? 'V' : 'cnt';
      info.textContent = `${records} record${records === 1 ? '' : 's'}  ·  UI ${formatTimeSI(T, 4)} (${formatSI(1 / T, 'bit/s', 4)})  ·  height ${formatSI(res.height * v, u, 3)}  ·  width ${(100 * res.width / res.T).toFixed(0)} % UI (${formatTimeSI(res.width * res.pns * 1e-9, 3)})  ·  jitter rms ${formatTimeSI(res.jitterRms * res.pns * 1e-9, 3)}  ·  crossing ${formatSI(res.mid * v, u, 3)}${ui ? `  ·  grid residual ${(ui.residual * 100).toFixed(0)} %` : ''}`;
    }
    ctx.on('frame', (f) => { feed(f); draw(); });
    ctx.on('conn', (c) => { if (!c.connected) { grid = new Float32Array(W * H); records = 0; res = null; last = null; draw(); } });
    if (ctx.hub.frame) feed(ctx.hub.frame);
    const stop = onResize(canvas, draw);
    return { el: root, refresh: draw, destroy: stop };
  },
};
