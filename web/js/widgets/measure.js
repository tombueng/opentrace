// Measurement cards: freely chosen quantities per channel, computed in the browser from the samples; the shown value is the median of the last
// records with its spread (standard deviation), and a small history curve.
import { el, select, button, onResize, prepCanvas } from '../ui.js';
import { QUANTITIES, Stat, frameMeasure, formatQuantity } from '../dsp.js';

const DEFAULT_CARDS = [{ ch: 0, q: 'freq' }, { ch: 0, q: 'vpp' }, { ch: 0, q: 'rms' }, { ch: 0, q: 'mean' }, { ch: 1, q: 'freq' }, { ch: 1, q: 'vpp' }, { ch: 1, q: 'duty' }, { ch: 1, q: 'rise' }];
const QOPTS = QUANTITIES.map((q) => [q.id, q.label]);
const SPARK = 60;

export const measureWidget = {
  label: 'Measurements', units: { w: 12, h: 5 }, minW: 220, minH: 120,
  create(ctx) {
    const S = ctx.state;
    if (!Array.isArray(S.cards) || !S.cards.length) S.cards = DEFAULT_CARDS.map((c) => ({ ...c }));
    if (!(S.window >= 2)) S.window = 20;
    S.cards = S.cards.filter((c) => (c.ch === 0 || c.ch === 1) && QUANTITIES.some((q) => q.id === c.q)).slice(0, 24);
    const runtime = new Map();                               // card object -> {stat, hist, nodes}
    let key = '', last = null;
    const grid = el('div', { class: 'mgrid' });
    let addCh = 0, addQ = 'freq';
    const bar = el('div', { class: 'wtools' },
      select([[0, 'CH1'], [1, 'CH2']], addCh, (v) => { addCh = +v; }, { title: 'Channel of the new card' }),
      select(QOPTS, addQ, (v) => { addQ = v; }, { title: 'Quantity of the new card' }),
      button('+ Add card', () => { S.cards.push({ ch: addCh, q: addQ }); ctx.changed(); build(); }),
      el('span', { class: 'win-spacer' }),
      select([[5, 'Average 5'], [20, 'Average 20'], [50, 'Average 50']], S.window, (v) => { S.window = +v; for (const r of runtime.values()) r.stat.size = S.window; ctx.changed(); }, { title: 'Number of records the shown value is taken from' }),
      button('Reset', () => { for (const r of runtime.values()) { r.stat.reset(); r.hist = []; } paint(); }, { title: 'Clear the statistics' }));
    const root = el('div', { class: 'measure-widget' }, bar, grid);

    function build() {
      grid.replaceChildren(); runtime.clear();
      S.cards.forEach((card, i) => {
        const num = el('span', { class: 'num', textContent: '-' }), unit = el('span', { class: 'unit' }), sp = el('div', { class: 'mspread' }), spark = el('canvas', { class: 'spark' });
        const chSel = select([[0, 'CH1'], [1, 'CH2']], card.ch, (v) => { card.ch = +v; r.stat.reset(); r.hist = []; ctx.changed(); paint(); }, { class: `msel ch${card.ch}` });
        const node = el('div', { class: `mcard ch${card.ch}` },
          el('div', { class: 'mhead' }, chSel, select(QOPTS, card.q, (v) => { card.q = v; r.stat.reset(); r.hist = []; ctx.changed(); paint(); }, { class: 'msel' }),
            button('×', () => { S.cards.splice(S.cards.indexOf(card), 1); ctx.changed(); build(); }, { class: 'mx', title: 'Remove this card' })),
          el('div', { class: 'mval' }, num, unit), sp, spark);
        const r = { stat: new Stat(S.window), hist: [], num, unit, sp, spark, node, chSel };
        runtime.set(card, r);
        grid.append(node);
      });
      paint();
    }

    function feed(f) {
      const st = f.status, k = `${st ? st.timebase : ''}/${f.ch[0].vpc}/${f.ch[1].vpc}`;
      if (k !== key) { key = k; for (const r of runtime.values()) { r.stat.reset(); r.hist = []; } }
      for (const [card, r] of runtime) {
        const m = frameMeasure(f, card.ch);
        r.stat.add(m[card.q]); r.limit = m[`${card.q}Limit`];
        if (r.stat.n) { r.hist.push(r.stat.median); if (r.hist.length > SPARK) r.hist.shift(); }
      }
    }

    function paint() {
      if (!ctx.visible()) return;
      const unitV = last && last.ch[0].unit === 'V' ? 'V' : 'cnt';
      for (const [card, r] of runtime) {
        const q = QUANTITIES.find((x) => x.id === card.q), vu = last ? (last.ch[card.ch].unit === 'V' ? 'V' : 'cnt') : unitV;
        r.node.className = `mcard ch${card.ch}`; r.chSel.className = `msel ch${card.ch}`;
        if (!r.stat.n) {
          r.num.textContent = r.limit ? `< ${formatQuantity(q.kind, r.limit, vu, 3)}` : '-'; r.unit.textContent = '';
          r.sp.textContent = r.limit ? 'edge faster than the sample rate resolves' : last ? 'not measurable' : 'no data'; drawSpark(r, q);
          continue;
        }
        const med = r.stat.median, txt = formatQuantity(q.kind, med, vu, 4, true), cut = txt.lastIndexOf(' ');
        r.num.textContent = cut > 0 ? txt.slice(0, cut) : txt; r.unit.textContent = cut > 0 ? txt.slice(cut + 1) : '';
        const sd = r.stat.sd, rel = med ? Math.abs(sd / med) * 100 : 0;
        const still = sd <= Math.abs(med) * 1e-9;
        r.sp.textContent = r.stat.n < 3 ? 'collecting ...' : `\u00b1 ${still ? '0' : formatQuantity(q.kind, sd, vu, 2)}${q.kind !== '%' && !still && rel <= 50 ? ` (${rel < 0.01 ? '<0.01' : rel.toFixed(rel < 1 ? 2 : 1)} %)` : ''}  n=${r.stat.n}`;
        drawSpark(r, q);
      }
    }

    function drawSpark(r) {
      const { g, w, h } = prepCanvas(r.spark);
      g.clearRect(0, 0, w, h);
      const v = r.hist;
      if (v.length < 2 || w < 10) return;
      let mn = Math.min(...v), mx = Math.max(...v);
      if (mx - mn < Math.abs(mx) * 1e-3) { const c = (mx + mn) / 2, d = Math.abs(c) * 0.005 || 1; mn = c - d; mx = c + d; }
      const cs = getComputedStyle(r.node);
      g.strokeStyle = cs.getPropertyValue('--spark').trim() || '#888'; g.lineWidth = 1.4; g.beginPath();
      v.forEach((y, i) => { const X = i / (SPARK - 1) * w, Y = h - 2 - (y - mn) / (mx - mn) * (h - 4); if (i === 0) g.moveTo(X, Y); else g.lineTo(X, Y); });
      g.stroke();
    }

    ctx.on('frame', (f) => { last = f; feed(f); paint(); });
    ctx.on('conn', (c) => { if (!c.connected) { last = null; for (const r of runtime.values()) { r.stat.reset(); r.hist = []; } paint(); } });
    build();
    if (ctx.hub.frame) { last = ctx.hub.frame; feed(last); paint(); }
    const stop = onResize(grid, paint);
    return { el: root, refresh: paint, destroy: stop };
  },
};
