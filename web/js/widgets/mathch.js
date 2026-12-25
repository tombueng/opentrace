// Math channel and reference curves: an expression over ch1, ch2, ref and t (own parser, no eval), result plot, stored reference, difference view.
import { el, select, button, onResize, prepCanvas, themeColors } from '../ui.js';
import { parse, evaluate, MathError, MATH_PRESETS } from '../analysis/mathexpr.js';
import { TRIG_INDEX, formatSI } from '../frames.js';

const DEFAULTS = { expr: 'ch1 - ch2', view: 'result', refSrc: 'ch1' };
const VIEWS = [['result', 'Result'], ['both', 'Result and reference'], ['diff', 'Result minus reference'], ['inputs', 'Inputs and result']];
const REF_SRC = [['ch1', 'CH1'], ['ch2', 'CH2'], ['math', 'Math result'], ['pinned', 'First pinned record, CH1'], ['oldest', 'Oldest stored record, CH1']];

export const mathchWidget = {
  label: 'Math', units: { w: 12, h: 8 }, minW: 300, minH: 220,
  create(ctx) {
    const S = ctx.state; for (const [k, v] of Object.entries(DEFAULTS)) if (S[k] === undefined) S[k] = v;
    const hub = ctx.hub;
    let frame = hub.frame, ref = null, parsed = null, error = null, out = null, hover = null, unit = 'V';
    const input = el('input', { type: 'text', class: 'math-expr', value: S.expr, spellcheck: false, autocomplete: 'off', 'aria-label': 'Math expression', placeholder: 'for example ch1 - ch2' });
    const errEl = el('div', { class: 'math-error', attrs: { role: 'alert' } }), info = el('div', { class: 'math-info' }), canvas = el('canvas', { class: 'math-canvas', attrs: { 'aria-label': 'Math channel plot' } });
    const refInfo = el('span', { class: 'muted math-ref-info', textContent: 'no reference' });
    const presets = select([['', 'Examples ...'], ...MATH_PRESETS], '', (v) => { if (v) { input.value = v; apply(); } presets.value = ''; }, { title: 'Insert an example expression' });
    const root = el('div', { class: 'math-widget' },
      el('div', { class: 'wtools' }, input, button('Apply', () => apply(), { class: 'primary', title: 'Evaluate the expression (Enter)' }), presets),
      errEl,
      el('div', { class: 'wtools' }, select(VIEWS, S.view, (v) => { S.view = v; ctx.changed(); draw(); }),
        select(REF_SRC, S.refSrc, (v) => { S.refSrc = v; ctx.changed(); }, { title: 'What "Store reference" keeps' }),
        button('Store reference', () => storeRef(), { title: 'Keep the chosen curve as "ref" (in memory, not in the layout)' }), button('Clear', () => { ref = null; refInfo.textContent = 'no reference'; compute(); draw(); }, { title: 'Forget the reference' }), refInfo),
      el('div', { class: 'spec-stage' }, canvas), info);
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') apply(); });

    function apply() { S.expr = input.value; ctx.changed(); compile(); compute(); draw(); }
    function compile() {
      error = null; parsed = null;
      try { parsed = parse(S.expr); } catch (e) { if (e instanceof MathError) error = e; else throw e; }
      showError();
    }
    function showError() {
      errEl.textContent = error ? `${error.message}${Number.isFinite(error.pos) ? ` (at character ${error.pos + 1})` : ''}` : '';
      errEl.classList.toggle('on', !!error);
      if (error && document.activeElement === input) { try { input.setSelectionRange(error.pos, Math.min(S.expr.length, error.pos + 1)); } catch (_) { /* not selectable */ } }
    }
    const series = (f, k) => { const c = f.ch[k], v = c.vpc || 1, a = new Float64Array(c.counts.length); for (let i = 0; i < a.length; i++) a[i] = c.counts[i] * v; return a; };
    function env(f) {
      const n = f.n, t = new Float64Array(n); for (let i = 0; i < n; i++) t[i] = (i - TRIG_INDEX) * f.dt;
      return { ch1: series(f, 0), ch2: series(f, 1), ref: ref && ref.data.length === n ? ref.data : null, t };
    }
    const unitOf = (f) => (f.ch[0].vpc && f.ch[1].vpc ? 'V' : 'cnt');
    function compute() {
      out = null;
      if (!frame || !parsed) return;
      unit = unitOf(frame);
      const e = env(frame);
      if (unit === 'cnt') { for (const k of ['ch1', 'ch2']) { const kk = k === 'ch1' ? 0 : 1, v = frame.ch[kk].vpc || 1; for (let i = 0; i < e[k].length; i++) e[k][i] /= v; } }
      try { out = { e, y: evaluate(parsed, e, frame.dt) }; error = null; } catch (x) { if (x instanceof MathError) { error = x; out = null; } else throw x; }
      showError();
    }
    function storeRef() {
      if (!frame) return;
      let data = null;
      const e = env(frame);
      if (S.refSrc === 'ch1') data = e.ch1; else if (S.refSrc === 'ch2') data = e.ch2; else if (S.refSrc === 'math') data = out && out.y;
      else { const items = hub.history.items, it = S.refSrc === 'pinned' ? items.find((x) => x.pinned) : items[0]; if (it) data = series(it.frame, 0); }
      if (!data) { refInfo.textContent = 'nothing to store'; return; }
      ref = { data: Float64Array.from(data), unit: unitOf(frame), time: Date.now() };
      refInfo.textContent = `reference: ${REF_SRC.find((r) => r[0] === S.refSrc)[1]} at ${new Date(ref.time).toLocaleTimeString()}`;
      compute(); draw();
    }

    function draw() {
      if (!ctx.visible()) return;
      const { g, w, h } = prepCanvas(canvas), C = themeColors();
      g.fillStyle = '#04080b'; g.fillRect(0, 0, w, h);
      const P = { l: 70, r: 10, t: 10, b: 22 }, pw = Math.max(20, w - P.l - P.r), ph = Math.max(20, h - P.t - P.b);
      g.font = '11px ui-monospace, monospace';
      if (!frame || !out) { g.fillStyle = '#9db4bd'; g.textAlign = 'center'; g.fillText(!frame ? 'No data' : error ? 'Fix the expression' : '', w / 2, h / 2); g.textAlign = 'left'; info.textContent = ''; return; }
      const n = frame.n, ref2 = out.e.ref;
      const curves = [];
      if (S.view === 'inputs') { curves.push({ d: out.e.ch1, c: C.c1 || '#ffd84a', a: 0.55 }, { d: out.e.ch2, c: C.c2 || '#3fd0ff', a: 0.55 }); }
      if (S.view === 'diff') { if (ref2) curves.push({ d: out.y.map((v, i) => v - ref2[i]), c: '#ff9a3c', a: 1, w: 1.6 }); else curves.push({ d: new Float64Array(n), c: '#888', a: 0.4 }); }
      else { if ((S.view === 'both') && ref2) curves.push({ d: ref2, c: '#ff9a3c', a: 0.9, dash: [5, 4] }); curves.push({ d: out.y, c: '#7fe08a', a: 1, w: 1.6 }); }
      let lo = Infinity, hi = -Infinity;
      for (const c of curves) for (let i = 0; i < n; i++) { const v = c.d[i]; if (Number.isFinite(v)) { if (v < lo) lo = v; if (v > hi) hi = v; } }
      if (!(hi > lo)) { lo -= 1; hi += 1; }
      const pad = (hi - lo) * 0.08; lo -= pad; hi += pad;
      const X = (i) => P.l + i / (n - 1) * pw, Y = (v) => P.t + ph - (v - lo) / (hi - lo) * ph;
      g.strokeStyle = '#1b2a30'; g.fillStyle = '#9db4bd'; g.lineWidth = 1; g.textAlign = 'right'; g.textBaseline = 'middle';
      for (let i = 0; i <= 4; i++) { const y = Math.round(P.t + ph * i / 4) + 0.5; g.beginPath(); g.moveTo(P.l, y); g.lineTo(P.l + pw, y); g.stroke(); g.fillText(formatSI(hi - (hi - lo) * i / 4, unit === 'V' ? 'V' : '', 3), P.l - 4, y); }
      g.textAlign = 'center'; g.textBaseline = 'top';
      for (let i = 0; i <= 10; i++) { const x = Math.round(P.l + pw * i / 10) + 0.5; g.beginPath(); g.moveTo(x, P.t); g.lineTo(x, P.t + ph); g.stroke(); if (i % 2 === 0) g.fillText(formatSI(((i / 10) * n - TRIG_INDEX) * frame.dt, 's', 2), x, P.t + ph + 5); }
      if (lo < 0 && hi > 0) { g.strokeStyle = '#35505a'; const y = Math.round(Y(0)) + 0.5; g.beginPath(); g.moveTo(P.l, y); g.lineTo(P.l + pw, y); g.stroke(); }
      g.save(); g.beginPath(); g.rect(P.l, P.t, pw, ph); g.clip();
      const step = Math.max(1, Math.floor(n / pw / 2));
      for (const c of curves) {
        g.strokeStyle = c.c; g.globalAlpha = c.a; g.lineWidth = c.w || 1.2; g.setLineDash(c.dash || []); g.beginPath();
        let started = false;
        for (let i = 0; i < n; i += step) { const v = c.d[i]; if (!Number.isFinite(v)) { started = false; continue; } if (!started) { g.moveTo(X(i), Y(v)); started = true; } else g.lineTo(X(i), Y(v)); }
        g.stroke();
      }
      g.restore(); g.setLineDash([]); g.globalAlpha = 1;
      if (hover && hover.x >= P.l && hover.x <= P.l + pw) {
        const i = Math.round((hover.x - P.l) / pw * (n - 1)), v = out.y[i];
        g.strokeStyle = '#fff'; g.globalAlpha = 0.5; g.beginPath(); g.moveTo(Math.round(X(i)) + 0.5, P.t); g.lineTo(Math.round(X(i)) + 0.5, P.t + ph); g.stroke(); g.globalAlpha = 1;
        g.fillStyle = '#fff'; g.textAlign = 'left'; g.textBaseline = 'top'; g.fillText(`${formatSI((i - TRIG_INDEX) * frame.dt, 's', 3)}  ${formatSI(v, unit === 'V' ? 'V' : '', 4)}`, P.l + 6, P.t + 4);
      }
      let mn = Infinity, mx = -Infinity, s = 0, s2 = 0;
      for (let i = 0; i < n; i++) { const v = out.y[i]; if (v < mn) mn = v; if (v > mx) mx = v; s += v; s2 += v * v; }
      const u = unit === 'V' ? 'V' : '';
      info.textContent = `${S.expr}  ·  min ${formatSI(mn, u, 3)}  max ${formatSI(mx, u, 3)}  pk-pk ${formatSI(mx - mn, u, 3)}  mean ${formatSI(s / n, u, 3)}  rms ${formatSI(Math.sqrt(s2 / n), u, 3)}${unit === 'cnt' ? '  (counts: the V/div is not known)' : ''}`;
    }
    canvas.addEventListener('pointermove', (e) => { const r = canvas.getBoundingClientRect(); hover = { x: e.clientX - r.left, y: e.clientY - r.top }; draw(); });
    canvas.addEventListener('pointerleave', () => { hover = null; draw(); });
    ctx.on('frame', (f) => { frame = f; compute(); draw(); });
    ctx.on('conn', (c) => { if (!c.connected) { frame = null; out = null; draw(); } });
    compile(); compute();
    const stop = onResize(canvas, draw);
    return { el: root, refresh: draw, destroy: stop };
  },
};
