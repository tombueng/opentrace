// Scope view: phosphor traces in the style of the device, 10 x 8 grid, trigger and cursor marks, key facts, zoom and pan, overview strip.
// Several instances can exist, each with its own channels, persistence and view.
import { el, select, toggle, button, onResize, prepCanvas } from '../ui.js';
import { frameMeasure, frameShape, clipped } from '../dsp.js';
import { COUNTS_PER_DIV, TRIG_INDEX, SAMPLES, formatSI, formatTimeSI, formatFreqSI, tbLabel } from '../frames.js';
import { clamp } from '../geom.js';

const COL = ['#ffd84a', '#3fd0ff'], BG = '#04080b', GRID = '#1b2a30', AXIS = '#35505a', TXT = '#9db4bd';
const PERSIST = { off: 1, short: 4, long: 12 };
const DEFAULTS = { ch: [true, true], persist: 'short', grid: 'full', fact: true, overview: true, view: null };
const OVER_H = 34, SPAN_MIN = 24;

/** Next value in the 1-2-5 series above (dir > 0) or below (dir < 0) v. */
export function niceStep(v, dir) {
  const e = Math.floor(Math.log10(v)), seq = [];
  for (let d = e - 1; d <= e + 2; d++) for (const m of [1, 2, 5]) seq.push(m * 10 ** d);
  return dir > 0 ? seq.find((x) => x > v * 1.01) : [...seq].reverse().find((x) => x < v * 0.99);
}

export const scopeWidget = {
  label: 'Scope', units: { w: 16, h: 9 }, minW: 280, minH: 200,
  create(ctx, body) {
    const S = ctx.state; for (const [k, v] of Object.entries(DEFAULTS)) if (S[k] === undefined) S[k] = Array.isArray(v) ? [...v] : v;
    if (!S.view || !(S.view.x1 > S.view.x0)) S.view = { x0: TRIG_INDEX - 1000, x1: TRIG_INDEX + 1000, cpd: COUNTS_PER_DIV, yc: 0 };
    const V = S.view, hub = ctx.hub;
    let pendingFit = false, recent = [], mark = hub.mark, frame = hub.frame, plot = { x: 0, y: 0, w: 1, h: 1 }, hover = null, drag = null;

    const canvas = el('canvas', { class: 'scope-canvas', attrs: { tabindex: '0', 'aria-label': 'Oscilloscope trace. Mouse wheel zooms time, shift plus wheel zooms voltage, drag pans, double click resets.' } });
    const tb = el('div', { class: 'wtools' });
    const t1 = toggle('1', S.ch[0], (v) => { S.ch[0] = v; ctx.changed(); draw(); }, { class: 'tog c1', title: 'Show channel 1' });
    const t2 = toggle('2', S.ch[1], (v) => { S.ch[1] = v; ctx.changed(); draw(); }, { class: 'tog c2', title: 'Show channel 2' });
    t1.classList.toggle('on', S.ch[0]); t2.classList.toggle('on', S.ch[1]);
    tb.append(t1, t2,
      select([['off', 'Persistence off'], ['short', 'Persistence short'], ['long', 'Persistence long']], S.persist, (v) => { S.persist = v; recent = recent.slice(-PERSIST[v]); ctx.changed(); draw(); }, { title: 'How many records stay on the screen, fading' }),
      select([['full', 'Grid'], ['dots', 'Dots'], ['off', 'No grid']], S.grid, (v) => { S.grid = v; ctx.changed(); draw(); }, { title: 'Grid style' }),
      toggle('Facts', S.fact, (v) => { S.fact = v; ctx.changed(); draw(); }, { title: 'Key facts of the signals' }),
      toggle('Map', S.overview, (v) => { S.overview = v; ctx.changed(); draw(); }, { title: 'Overview strip of the whole record' }),
      button('Fit', () => { fitY(); }, { title: 'Fit the voltage scale to the signals (F)' }),
      button('Reset', () => { resetView(); }, { title: 'Show the 10 divisions around the trigger again (0 or double click)' }));
    const root = el('div', { class: 'scope-widget' }, tb, el('div', { class: 'scope-stage' }, canvas));

    const dtOf = () => (frame ? frame.dt : 4e-6);
    const xOf = (s) => plot.x + (s - V.x0) / (V.x1 - V.x0) * plot.w;
    const sOf = (px) => V.x0 + (px - plot.x) / plot.w * (V.x1 - V.x0);
    const yOf = (c) => plot.y + plot.h / 2 - (c - V.yc) / (V.cpd * 8) * plot.h;
    const cOf = (py) => V.yc - (py - plot.y - plot.h / 2) / plot.h * V.cpd * 8;
    const nSamples = () => (frame ? frame.n : SAMPLES);

    function limitView() {
      const n = nSamples(), span = clamp(V.x1 - V.x0, SPAN_MIN, n);
      let x0 = V.x0; if (x0 < 0) x0 = 0; if (x0 + span > n) x0 = n - span;
      V.x0 = x0; V.x1 = x0 + span;
      V.cpd = clamp(V.cpd, 0.5, 400); V.yc = clamp(V.yc, -400, 400);
    }
    function resetView() { V.x0 = TRIG_INDEX - 1000; V.x1 = TRIG_INDEX + 1000; V.cpd = COUNTS_PER_DIV; V.yc = 0; ctx.changed(); draw(); }
    function fitY() {
      if (!frame) return;
      let mn = 127, mx = -128;
      for (let k = 0; k < 2; k++) if (S.ch[k]) { const c = frame.ch[k].counts, a = Math.max(0, Math.floor(V.x0)), b = Math.min(c.length, Math.ceil(V.x1)); for (let i = a; i < b; i++) { if (c[i] < mn) mn = c[i]; if (c[i] > mx) mx = c[i]; } }
      if (mx < mn) return;
      const vpc = frame.ch[S.ch[0] ? 0 : 1].vpc;
      const need = Math.max(4, mx - mn) / 6;
      V.cpd = vpc ? niceStep(need * vpc * 0.999, 1) / vpc : niceStep(need * 0.999, 1);
      V.yc = (mx + mn) / 2; limitView(); ctx.changed(); draw();
    }

    function drawTrace(g, counts, color, alpha, glow) {
      const n = counts.length, spp = (V.x1 - V.x0) / plot.w;
      const a = Math.max(0, Math.floor(V.x0) - 1), b = Math.min(n - 1, Math.ceil(V.x1) + 1);
      g.lineJoin = 'round'; g.lineCap = 'round'; g.strokeStyle = color;
      const stroke = (w, al) => { g.globalAlpha = al; g.lineWidth = w; g.stroke(); };
      g.beginPath();
      if (spp > 1.5) {
        const cols = Math.ceil(plot.w) + 1, mn = new Float32Array(cols).fill(1e9), mx = new Float32Array(cols).fill(-1e9);
        for (let i = a; i <= b; i++) { const c = Math.floor((i - V.x0) / spp); if (c < 0 || c >= cols) continue; const v = counts[i]; if (v < mn[c]) mn[c] = v; if (v > mx[c]) mx[c] = v; }
        let prevMid = null;
        for (let c = 0; c < cols; c++) {
          if (mn[c] > 1e8) continue;
          const X = plot.x + c + 0.5, y0 = yOf(mx[c]), y1 = yOf(mn[c]);
          if (prevMid !== null) g.lineTo(X, y0); else g.moveTo(X, y0);
          g.lineTo(X, y1); prevMid = y1;
        }
      } else {
        for (let i = a; i <= b; i++) { const X = xOf(i), Y = yOf(counts[i]); if (i === a) g.moveTo(X, Y); else g.lineTo(X, Y); }
      }
      if (glow) stroke(4.2, alpha * 0.16);
      stroke(glow ? 1.7 : 1.2, alpha * (glow ? 0.95 : 0.5));
      if (spp < 0.18) { g.globalAlpha = alpha; g.fillStyle = color; for (let i = a; i <= b; i++) { g.beginPath(); g.arc(xOf(i), yOf(counts[i]), 2.4, 0, 6.2832); g.fill(); } }
      g.globalAlpha = 1;
    }

    function draw() {
      if (!ctx.visible()) return;
      const { g, w, h } = prepCanvas(canvas);
      limitView();
      const ov = S.overview ? OVER_H : 0;
      plot = { x: 0, y: 0, w, h: Math.max(10, h - ov) };
      g.fillStyle = BG; g.fillRect(0, 0, w, h);
      if (S.grid !== 'off') {
        g.lineWidth = 1; g.strokeStyle = GRID; g.fillStyle = GRID;
        for (let i = 0; i <= 10; i++) {
          const X = Math.round(plot.x + plot.w * i / 10) + 0.5;
          for (let j = 0; j <= 8; j++) {
            const Y = Math.round(plot.y + plot.h * j / 8) + 0.5;
            if (S.grid === 'dots') g.fillRect(X - 1, Y - 1, 2, 2);
          }
          if (S.grid === 'full') { g.beginPath(); g.moveTo(X, plot.y); g.lineTo(X, plot.y + plot.h); g.stroke(); }
        }
        if (S.grid === 'full') for (let j = 0; j <= 8; j++) { const Y = Math.round(plot.y + plot.h * j / 8) + 0.5; g.beginPath(); g.moveTo(plot.x, Y); g.lineTo(plot.x + plot.w, Y); g.stroke(); }
        g.strokeStyle = AXIS; g.fillStyle = AXIS;
        const cx = Math.round(plot.x + plot.w / 2) + 0.5, cy = Math.round(plot.y + plot.h / 2) + 0.5;
        if (S.grid === 'full') { g.beginPath(); g.moveTo(cx, plot.y); g.lineTo(cx, plot.y + plot.h); g.moveTo(plot.x, cy); g.lineTo(plot.x + plot.w, cy); g.stroke(); }
        for (let i = 0; i <= 50; i++) { const X = plot.x + plot.w * i / 50; g.fillRect(X - 0.5, cy - (i % 5 ? 2 : 4), 1, i % 5 ? 4 : 8); }
        for (let j = 0; j <= 40; j++) { const Y = plot.y + plot.h * j / 40; g.fillRect(cx - (j % 5 ? 2 : 4), Y - 0.5, j % 5 ? 4 : 8, 1); }
      }
      g.save(); g.beginPath(); g.rect(plot.x, plot.y, plot.w, plot.h); g.clip();
      // trigger point (sample 2022)
      const tx = xOf(TRIG_INDEX);
      if (tx >= 0 && tx <= w) { g.strokeStyle = 'rgba(255,140,40,0.35)'; g.setLineDash([3, 5]); g.beginPath(); g.moveTo(Math.round(tx) + 0.5, plot.y); g.lineTo(Math.round(tx) + 0.5, plot.y + plot.h); g.stroke(); g.setLineDash([]); }
      if (frame) {
        const list = recent.slice(-PERSIST[S.persist]);
        for (let j = 0; j < list.length; j++) {
          const newest = j === list.length - 1, age = (j + 1) / list.length;
          for (let k = 1; k >= 0; k--) if (S.ch[k] && list[j].ch[k].on) drawTrace(g, list[j].ch[k].counts, COL[k], newest ? 1 : 0.18 + 0.4 * age * age, newest);
        }
      }
      if (mark && frame) {
        const xa = xOf(mark.s0), xb = Math.max(xOf(mark.s1), xa + 3);
        g.fillStyle = 'rgba(255,255,255,0.10)'; g.fillRect(xa, plot.y, xb - xa, plot.h);
        g.strokeStyle = '#ffffff'; g.globalAlpha = 0.7; g.beginPath(); g.moveTo(Math.round(xa) + 0.5, plot.y); g.lineTo(Math.round(xa) + 0.5, plot.y + plot.h); g.moveTo(Math.round(xb) + 0.5, plot.y); g.lineTo(Math.round(xb) + 0.5, plot.y + plot.h); g.stroke(); g.globalAlpha = 1;
        if (mark.label) { g.font = 'bold 11px system-ui, sans-serif'; g.textBaseline = 'top'; const tw = g.measureText(mark.label).width + 10, bx = clamp(xa, 2, plot.w - tw - 2); g.fillStyle = 'rgba(8,14,18,0.9)'; g.fillRect(bx, plot.y + plot.h - 46, tw, 16); g.fillStyle = '#fff'; g.fillText(mark.label, bx + 5, plot.y + plot.h - 44); }
      }
      const cu = hub.cursors;
      g.font = '11px ui-monospace, Menlo, Consolas, monospace'; g.textBaseline = 'top';
      if (cu.t.on) for (const [key, nm] of [['a', 'T1'], ['b', 'T2']]) {
        const X = Math.round(xOf(TRIG_INDEX + cu.t[key])) + 0.5;
        g.strokeStyle = '#7fe08a'; g.fillStyle = '#7fe08a'; g.setLineDash([6, 4]); g.beginPath(); g.moveTo(X, plot.y); g.lineTo(X, plot.y + plot.h); g.stroke(); g.setLineDash([]);
        g.fillText(nm, X + 4, plot.y + 24);
      }
      if (cu.v.on) for (const [key, nm] of [['a', 'V1'], ['b', 'V2']]) {
        const Y = Math.round(yOf(cu.v[key])) + 0.5;
        g.strokeStyle = '#e59cff'; g.fillStyle = '#e59cff'; g.setLineDash([6, 4]); g.beginPath(); g.moveTo(plot.x, Y); g.lineTo(plot.x + plot.w, Y); g.stroke(); g.setLineDash([]);
        g.fillText(nm, plot.x + 40, Y - 13);
      }
      g.restore();
      if (tx >= 0 && tx <= w) { g.fillStyle = '#ff9a3c'; g.beginPath(); g.moveTo(tx - 6, plot.y); g.lineTo(tx + 6, plot.y); g.lineTo(tx, plot.y + 9); g.fill(); }
      g.font = 'bold 11px system-ui, sans-serif'; g.textBaseline = 'middle'; g.textAlign = 'center';
      for (let k = 0; k < 2; k++) if (S.ch[k]) {
        const Y = clamp(yOf(0), plot.y + 8, plot.y + plot.h - 8);
        g.fillStyle = COL[k]; g.beginPath(); g.moveTo(plot.x, Y - 7); g.lineTo(plot.x + 14 + k * 0, Y); g.lineTo(plot.x, Y + 7); g.fill();
        g.fillStyle = '#000'; g.fillText(String(k + 1), plot.x + 4, Y + 0.5);
        if (frame && !frame.ch[k].on) { g.fillStyle = '#888'; }
      }
      if (frame && frame.status) {
        const st = frame.status, Y = clamp(yOf(st.level || 0), plot.y + 8, plot.y + plot.h - 8);
        g.fillStyle = '#ff9a3c'; g.beginPath(); g.moveTo(plot.x + plot.w, Y - 7); g.lineTo(plot.x + plot.w - 14, Y); g.lineTo(plot.x + plot.w, Y + 7); g.fill();
        g.fillStyle = '#000'; g.fillText('T', plot.x + plot.w - 5, Y + 0.5);
      }
      g.textAlign = 'left';
      drawInfo(g, w);
      if (ov) drawOverview(g, w, h);
      if (!frame) {
        g.fillStyle = TXT; g.font = '14px system-ui, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
        g.fillText(hub.connected ? 'Waiting for the first record ...' : 'No data. Connect the scope or use the simulator.', plot.x + plot.w / 2, plot.y + plot.h / 2); g.textAlign = 'left';
      }
    }

    function badge(g, x, y, text, color) {
      g.font = 'bold 11px system-ui, sans-serif'; g.textBaseline = 'middle';
      const tw = g.measureText(text).width + 12;
      g.fillStyle = color; g.globalAlpha = 0.9; g.beginPath(); g.roundRect(x, y, tw, 17, 4); g.fill(); g.globalAlpha = 1;
      g.fillStyle = '#021014'; g.fillText(text, x + 6, y + 9);
      return tw + 6;
    }

    function drawInfo(g, w) {
      const st = frame && frame.status, dt = dtOf();
      let x = 8;
      if (frame && st) {
        const stateTxt = ['RUN', 'STOP', 'SINGLE', 'DONE'][st.state] || '?';
        x += badge(g, x, 6, stateTxt, st.state === 0 ? '#52d68a' : st.state === 1 ? '#ff6b6b' : '#ffcf57');
        x += badge(g, x, 6, frame.triggered ? "TRIG'D" : st.auto ? 'AUTO' : 'WAIT', frame.triggered ? '#7fd1ff' : '#c3a4ff');
        if (hub.noRecord) x += badge(g, x, 6, 'NO TRIGGER', '#ff9a3c');
        if (frame.shown) x += badge(g, x, 6, 'STORED', '#c9d1d9');
        else if (frame.replay) x += badge(g, x, 6, 'REPLAY', '#c3a4ff');
        for (let k = 0; k < 2; k++) if (S.ch[k] && clipped(frame.ch[k].counts)) x += badge(g, x, 6, `CH${k + 1} CLIP`, '#ff6b6b');
      }
      const tpd = (V.x1 - V.x0) / 10 * dt;
      g.font = '12px ui-monospace, Menlo, Consolas, monospace'; g.textBaseline = 'alphabetic'; g.fillStyle = TXT;
      const by = plot.y + plot.h - 8;
      let lx = 24;
      for (let k = 0; k < 2; k++) if (S.ch[k]) {
        const vpc = frame && frame.ch[k].vpc;
        const t = vpc ? `${formatSI(V.cpd * vpc, 'V', 3)}/div` : `${+V.cpd.toPrecision(3)} cnt/div`;
        g.fillStyle = COL[k]; g.fillText(`CH${k + 1}  ${t}`, lx, by); lx += g.measureText(`CH${k + 1}  ${t}`).width + 18;
      }
      g.fillStyle = TXT;
      const right = `${formatTimeSI(tpd, 3)}/div   ${frame ? formatSI(1 / dt, 'Sa/s', 3) : ''}`;
      g.textAlign = 'right'; g.fillText(right, plot.x + plot.w - 22, by); g.textAlign = 'left';
      if (S.fact && frame) {
        const lines = [];
        for (let k = 0; k < 2; k++) if (S.ch[k]) {
          const m = frameMeasure(frame, k), unit = frame.ch[k].unit === 'V' ? 'V' : ' cnt';
          const vpp = frame.ch[k].unit === 'V' ? formatSI(m.vpp, 'Vpp', 3) : `${Math.round(m.vpp)} cnt pp`;
          lines.push({ k, t: `CH${k + 1}  ${Number.isFinite(m.freq) ? formatFreqSI(m.freq, 4) : 'no frequency'}  ${vpp}  ${frameShape(frame, k)}${Number.isFinite(m.duty) && frameShape(frame, k) !== 'sine' ? `  ${m.duty.toFixed(0)} %` : ''}` });
        }
        g.font = '12px system-ui, sans-serif'; g.textBaseline = 'middle';
        let widest = 0; for (const l of lines) widest = Math.max(widest, g.measureText(l.t).width);
        if (lines.length && widest + 140 < w) {
          const bw = widest + 20, bh = lines.length * 18 + 8, bx = plot.x + plot.w - bw - 24, by2 = plot.y + 30;
          g.fillStyle = 'rgba(4,10,14,0.88)'; g.strokeStyle = '#27414b'; g.beginPath(); g.roundRect(bx, by2, bw, bh, 6); g.fill(); g.stroke();
          lines.forEach((l, i) => { g.fillStyle = COL[l.k]; g.fillText(l.t, bx + 10, by2 + 13 + i * 18); });
        }
      }
      if (hover && !drag) {
        const s = sOf(hover.x), t = (s - TRIG_INDEX) * dt;
        g.font = '11px ui-monospace, Menlo, Consolas, monospace'; g.fillStyle = '#c4d6dc'; g.textBaseline = 'alphabetic';
        const v = frame ? `${formatSI(cOf(hover.y) * (frame.ch[S.ch[0] ? 0 : 1].vpc || 1), frame.ch[S.ch[0] ? 0 : 1].vpc ? 'V' : 'cnt', 3)}` : '';
        g.fillText(`t ${formatTimeSI(t, 3)}   ${v}`, 8, plot.y + 38);
      }
    }

    function drawOverview(g, w, h) {
      const y0 = plot.h + 4, hh = OVER_H - 8, n = nSamples();
      g.fillStyle = '#070f13'; g.strokeStyle = '#1f343c'; g.fillRect(0, y0, w, hh); g.strokeRect(0.5, y0 + 0.5, w - 1, hh - 1);
      if (frame) {
        for (let k = 0; k < 2; k++) if (S.ch[k]) {
          const c = frame.ch[k].counts, cols = Math.floor(w - 2);
          g.strokeStyle = COL[k]; g.globalAlpha = 0.8; g.lineWidth = 1; g.beginPath();
          for (let X = 0; X < cols; X++) {
            const a = Math.floor(X / cols * n), b = Math.max(a + 1, Math.floor((X + 1) / cols * n));
            let mn = 127, mx = -128; for (let i = a; i < b; i++) { if (c[i] < mn) mn = c[i]; if (c[i] > mx) mx = c[i]; }
            const Ya = y0 + hh / 2 - mx / 128 * hh / 2, Yb = y0 + hh / 2 - mn / 128 * hh / 2;
            g.moveTo(X + 1.5, Ya); g.lineTo(X + 1.5, Math.max(Yb, Ya + 1));
          }
          g.stroke(); g.globalAlpha = 1;
        }
      }
      const a = V.x0 / n * w, b = V.x1 / n * w;
      g.fillStyle = 'rgba(100,170,255,0.18)'; g.strokeStyle = '#6fb0ff'; g.fillRect(a, y0, b - a, hh); g.strokeRect(a + 0.5, y0 + 0.5, Math.max(2, b - a - 1), hh - 1);
      const tx = TRIG_INDEX / n * w; g.fillStyle = '#ff9a3c'; g.fillRect(tx - 0.5, y0, 1.5, hh);
    }

    const pos = (e) => { const r = canvas.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
    function hitTest(p) {
      if (S.overview && p.y > plot.h) return { kind: 'overview' };
      const cu = hub.cursors;
      if (hub.controlEnabled && frame && frame.status && p.x > plot.w - 22 && Math.abs(p.y - yOf(frame.status.level || 0)) < 12) return { kind: 'level' };
      if (cu.t.on) for (const key of ['a', 'b']) if (Math.abs(p.x - xOf(TRIG_INDEX + cu.t[key])) < 6) return { kind: 'ct', key };
      if (cu.v.on) for (const key of ['a', 'b']) if (Math.abs(p.y - yOf(cu.v[key])) < 6) return { kind: 'cv', key };
      return { kind: 'pan' };
    }
    let lastSend = 0, pendingLevel = null;
    function sendLevel(c) {
      const lv = clamp(Math.round(c), -127, 127);
      pendingLevel = lv;
      const now = performance.now();
      if (now - lastSend < 150) return;
      lastSend = now; pendingLevel = null;
      hub.configure({ level: lv }).catch(() => {});
    }
    canvas.addEventListener('pointerdown', (e) => {
      if (e.button !== 0) return;
      canvas.focus({ preventScroll: true });
      const p = pos(e), hit = hitTest(p);
      canvas.setPointerCapture(e.pointerId);
      drag = { ...hit, x: p.x, y: p.y, x0: V.x0, x1: V.x1, yc: V.yc };
      if (hit.kind === 'overview') { const n = nSamples(), span = V.x1 - V.x0, c = p.x / plot.w * n; V.x0 = c - span / 2; V.x1 = c + span / 2; limitView(); drag.x0 = V.x0; drag.x1 = V.x1; draw(); }
    });
    canvas.addEventListener('pointermove', (e) => {
      const p = pos(e);
      if (!drag) { hover = p; const hit = hitTest(p); canvas.style.cursor = hit.kind === 'pan' ? 'crosshair' : hit.kind === 'ct' || hit.kind === 'overview' ? 'ew-resize' : 'ns-resize'; draw(); return; }
      const dx = p.x - drag.x, dy = p.y - drag.y;
      if (drag.kind === 'pan') {
        S.vt = true;
        const span = drag.x1 - drag.x0;
        V.x0 = drag.x0 - dx / plot.w * span; V.x1 = V.x0 + span; V.yc = drag.yc + dy / plot.h * V.cpd * 8;
      } else if (drag.kind === 'overview') {
        const n = nSamples(), span = V.x1 - V.x0, c = p.x / plot.w * n; V.x0 = c - span / 2; V.x1 = c + span / 2;
      } else if (drag.kind === 'ct') hub.setCursors({ t: { [drag.key]: sOf(p.x) - TRIG_INDEX } });
      else if (drag.kind === 'cv') hub.setCursors({ v: { [drag.key]: cOf(p.y) } });
      else if (drag.kind === 'level') sendLevel(cOf(p.y));
      limitView(); draw();
    });
    const endDrag = () => { if (drag && drag.kind === 'level' && pendingLevel !== null) hub.configure({ level: pendingLevel }).catch(() => {}); if (drag) ctx.changed(); drag = null; };
    canvas.addEventListener('pointerup', endDrag); canvas.addEventListener('pointercancel', endDrag);
    canvas.addEventListener('pointerleave', () => { hover = null; if (!drag) draw(); });
    canvas.addEventListener('dblclick', resetView);
    canvas.addEventListener('wheel', (e) => {
      e.preventDefault(); S.vt = true;
      const p = pos(e);
      if (e.shiftKey || e.altKey) {
        const vpc = frame && frame.ch[S.ch[0] ? 0 : 1].vpc, c = cOf(p.y);
        const cur = vpc ? V.cpd * vpc : V.cpd, nxt = niceStep(cur, e.deltaY > 0 ? 1 : -1);
        V.cpd = vpc ? nxt / vpc : nxt; V.yc = c + (p.y - plot.y - plot.h / 2) / plot.h * V.cpd * 8;
      } else {
        const f = Math.exp(Math.sign(e.deltaY) * Math.min(Math.abs(e.deltaY), 120) * 0.0018), s = sOf(p.x);
        const span = clamp((V.x1 - V.x0) * f, SPAN_MIN, nSamples());
        V.x0 = s - (p.x - plot.x) / plot.w * span; V.x1 = V.x0 + span;
      }
      limitView(); ctx.changed(); draw();
    }, { passive: false });
    canvas.addEventListener('keydown', (e) => {
      S.vt = true;
      const span = V.x1 - V.x0;
      if (e.key === 'ArrowLeft') V.x0 -= span * 0.1, V.x1 -= span * 0.1;
      else if (e.key === 'ArrowRight') V.x0 += span * 0.1, V.x1 += span * 0.1;
      else if (e.key === 'ArrowUp') V.yc += V.cpd;
      else if (e.key === 'ArrowDown') V.yc -= V.cpd;
      else if (e.key === '+' || e.key === '=') { const c = (V.x0 + V.x1) / 2; V.x0 = c - span / 3; V.x1 = c + span / 3; }
      else if (e.key === '-') { const c = (V.x0 + V.x1) / 2; V.x0 = c - span * 0.75; V.x1 = c + span * 0.75; }
      else if (e.key === '0') return resetView();
      else if (e.key === 'f' || e.key === 'F') return fitY();
      else return;
      e.preventDefault(); limitView(); ctx.changed(); draw();
    });

    ctx.on('frame', (f) => {
      frame = f; recent.push(f); recent = recent.slice(-PERSIST[S.persist]);
      if (pendingFit) { pendingFit = false; recent = [f]; fitY(); }
      draw();
    });
    ctx.on('simsource', () => { pendingFit = true; });
    ctx.on('status', () => { if (!frame) draw(); });
    ctx.on('norecord', () => draw());
    ctx.on('cursors', draw);
    ctx.on('horizontal', ({ state, prev }) => {            // the window of the scope's own screen moved or was zoomed (horizontal position knob, Horizontal widget): this view follows it
      if (!state || !prev) return;
      if (state.zoom !== prev.zoom) { const c = (V.x0 + V.x1) / 2, ns = clamp((V.x1 - V.x0) * prev.factor / state.factor, SPAN_MIN, nSamples()); V.x0 = c - ns / 2; V.x1 = c + ns / 2; }
      if (state.position !== prev.position) { const d = state.position - prev.position; V.x0 -= d; V.x1 -= d; }
      if (state.zoom === prev.zoom && state.position === prev.position) return;
      S.vt = true; limitView(); ctx.changed(); draw();
    });
    ctx.on('mark', (m) => { mark = m; draw(); });
    ctx.on('jump', (r) => {                                 // scroll so that the range {s0, s1} is in the middle, with some room around it
      if (!r || !Number.isFinite(r.s0)) return;
      const s1 = Number.isFinite(r.s1) ? r.s1 : r.s0, span = clamp((s1 - r.s0) * 2.5, Math.max(SPAN_MIN * 4, 200), nSamples());
      S.vt = true; V.x0 = (r.s0 + s1) / 2 - span / 2; V.x1 = V.x0 + span; limitView(); ctx.changed(); draw();
    });
    ctx.on('conn', (c) => { if (!c.connected) { frame = null; recent = []; } draw(); });
    const stop = onResize(canvas, draw);
    if (frame) recent = [frame]; else pendingFit = !S.vt;
    requestAnimationFrame(draw);
    return { el: root, refresh: draw, destroy: stop };
  },
};
