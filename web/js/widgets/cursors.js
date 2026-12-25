// Cursors: time and voltage cursors shared with all scope views (drag them there or enter values here). dt, 1/dt, dV, the values of both channels
// at the time cursors, snapping to the nearest edge or peak.
import { el, select, toggle, button } from '../ui.js';
import { crossings, nearestEdge, nearestExtremum, sampleAt } from '../dsp.js';
import { TRIG_INDEX, formatSI, formatTimeSI, formatFreqSI } from '../frames.js';

export const cursorsWidget = {
  label: 'Cursors', units: { w: 8, h: 5 }, minW: 240, minH: 160,
  create(ctx) {
    const hub = ctx.hub, S = ctx.state;
    if (S.snapTo !== 'edge' && S.snapTo !== 'peak' && S.snapTo !== 'free') S.snapTo = 'free';
    const out = el('div', { class: 'cur-table' });
    const tOn = toggle('Time', hub.cursors.t.on, (v) => hub.setCursors({ t: { on: v } }), { title: 'Time cursors T1, T2' });
    const vOn = toggle('Voltage', hub.cursors.v.on, (v) => hub.setCursors({ v: { on: v } }), { title: 'Voltage cursors V1, V2' });
    const vch = select([[0, 'V on CH1'], [1, 'V on CH2']], hub.cursors.v.ch, (v) => hub.setCursors({ v: { ch: +v } }));
    const snap = select([['free', 'Free'], ['edge', 'Snap to edge'], ['peak', 'Snap to peak']], S.snapTo, (v) => { S.snapTo = v; ctx.changed(); }, { title: 'What the buttons "T1 here" and "T2 here" snap to' });
    const root = el('div', { class: 'cursors-widget' }, el('div', { class: 'wtools' }, tOn, vOn, vch, snap), out);

    const unitOf = (k) => (hub.frame && hub.frame.ch[k].vpc ? 'V' : 'cnt');
    const sc = (k) => (hub.frame && hub.frame.ch[k].vpc) || 1;

    function setT(key, pos) {                  // pos in samples from the trigger; snaps when asked
      const f = hub.frame; let p = pos + TRIG_INDEX;
      if (f && S.snapTo !== 'free') {
        const k = hub.cursors.v.ch, c = f.ch[k].counts;
        if (S.snapTo === 'edge') { const cr = crossings(c); const e = nearestEdge(cr.rising, cr.falling, p); if (e !== null) p = e; } else p = nearestExtremum(c, p, 80);
      }
      hub.setCursors({ t: { [key]: p - TRIG_INDEX, on: true } });
    }
    const numInput = (get, set, step, title) => {
      const i = el('input', { type: 'number', step: String(step), title, class: 'num-in' });
      i.addEventListener('change', () => { const v = parseFloat(i.value); if (Number.isFinite(v)) set(v); });
      i.refresh = () => { if (document.activeElement !== i) i.value = String(+get().toPrecision(5)); };
      return i;
    };
    const dt = () => (hub.frame ? hub.frame.dt : 4e-6);
    const t1 = numInput(() => hub.cursors.t.a * dt() * 1e6, (v) => setT('a', v * 1e-6 / dt()), 1, 'T1 in microseconds from the trigger point');
    const t2 = numInput(() => hub.cursors.t.b * dt() * 1e6, (v) => setT('b', v * 1e-6 / dt()), 1, 'T2 in microseconds from the trigger point');
    const v1 = numInput(() => hub.cursors.v.a * sc(hub.cursors.v.ch), (v) => hub.setCursors({ v: { a: v / sc(hub.cursors.v.ch), on: true } }), 0.1, 'V1');
    const v2 = numInput(() => hub.cursors.v.b * sc(hub.cursors.v.ch), (v) => hub.setCursors({ v: { b: v / sc(hub.cursors.v.ch), on: true } }), 0.1, 'V2');

    const cell = (t, cls = '') => el('div', { class: `cc ${cls}`, textContent: t });
    const rows = {};
    const row = (label, ...kids) => { const r = el('div', { class: 'cr' }, el('div', { class: 'cc lbl', textContent: label }), ...kids); return r; };
    const val = (name) => (rows[name] = el('div', { class: 'cc val' }));
    out.append(
      row('', cell('T1', 'hd'), cell('T2', 'hd'), cell('Δ', 'hd')),
      row('t (µs)', el('div', { class: 'cc' }, t1), el('div', { class: 'cc' }, t2), val('dt')),
      row('1/Δt', cell(''), cell(''), val('inv')),
      row('CH1', val('c1a'), val('c1b'), val('c1d')),
      row('CH2', val('c2a'), val('c2b'), val('c2d')),
      el('div', { class: 'cr sep' }),
      row('', cell('V1', 'hd'), cell('V2', 'hd'), cell('ΔV', 'hd')),
      row('V', el('div', { class: 'cc' }, v1), el('div', { class: 'cc' }, v2), val('dv')),
      el('div', { class: 'cr btns' }, button('T1 here', () => setT('a', hub.cursors.t.a), { title: 'Snap T1 as chosen' }), button('T2 here', () => setT('b', hub.cursors.t.b)),
        button('Center', () => hub.setCursors({ t: { on: true, a: -200, b: 200 }, v: { on: true, a: -25, b: 25 } }), { title: 'Place both pairs one division around the trigger point and zero' })));

    function paint() {
      const c = hub.cursors, f = hub.frame, d = dt();
      tOn.classList.toggle('on', c.t.on); vOn.classList.toggle('on', c.v.on); vch.value = String(c.v.ch);
      for (const i of [t1, t2, v1, v2]) i.refresh();
      const dts = (c.t.b - c.t.a) * d;
      rows.dt.textContent = f ? formatTimeSI(dts, 4) : '-';
      rows.inv.textContent = f && dts ? formatFreqSI(1 / Math.abs(dts), 4) : '-';
      for (let k = 0; k < 2; k++) {
        const u = unitOf(k), s = sc(k);
        const va = f ? sampleAt(f.ch[k].counts, TRIG_INDEX + c.t.a) * s : NaN, vb = f ? sampleAt(f.ch[k].counts, TRIG_INDEX + c.t.b) * s : NaN;
        rows[`c${k + 1}a`].textContent = f ? formatSI(va, u, 4) : '-'; rows[`c${k + 1}b`].textContent = f ? formatSI(vb, u, 4) : '-'; rows[`c${k + 1}d`].textContent = f ? formatSI(vb - va, u, 4) : '-';
      }
      rows.dv.textContent = f ? formatSI((c.v.b - c.v.a) * sc(c.v.ch), unitOf(c.v.ch), 4) : '-';
      root.classList.toggle('t-off', !c.t.on); root.classList.toggle('v-off', !c.v.on);
    }
    ctx.on('cursors', paint); ctx.on('frame', paint);
    paint();
    return { el: root, refresh: paint };
  },
};
