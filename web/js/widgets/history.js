// History: a film strip of the records the browser has seen (and of the scope's own history, fetched on request): browse, pin, compare two records
// (difference or overlay), show one in the scope views, search (glitch, runt, frequency, text).
import { el, select, toggle, button, onResize, prepCanvas, themeColors } from '../ui.js';
import { HISTORY_SIZES } from '../histstore.js';
import { searchItems, SEARCH_KINDS } from '../analysis/histsearch.js';
import { makeFrame, TRIG_INDEX, formatSI, formatTimeSI, tbLabel } from '../frames.js';
import { frameMeasure } from '../dsp.js';
import { clamp } from '../geom.js';

const DEFAULTS = { size: 100, ch: 'all', cmp: 'off', kind: 'glitch', value: '', fetchN: 25, searchCh: 0 };
const IW = 60, STRIP_H = 78;

export const historyWidget = {
  label: 'History', units: { w: 16, h: 8 }, minW: 360, minH: 240,
  create(ctx) {
    const S = ctx.state, hub = ctx.hub, store = hub.history;
    for (const [k, v] of Object.entries(DEFAULTS)) if (S[k] === undefined) S[k] = v;
    if (store.capacity !== S.size) store.setCapacity(S.size);
    let selId = null, cmpId = null, hits = new Map(), searching = null, fetching = null, hover = null, scroll = 0, raf = 0;
    const strip = el('canvas', { class: 'hist-strip', tabindex: 0, attrs: { 'aria-label': 'Film strip of stored records. Arrow keys browse, P pins, Enter shows the record in the scope views.' } });
    const detail = el('canvas', { class: 'hist-detail', attrs: { 'aria-label': 'Selected record' } });
    const info = el('div', { class: 'hist-note' }), hitList = el('div', { class: 'hist-hits' }), progress = el('span', { class: 'muted hist-progress' });
    const showBtn = button('Show in scope', () => toggleShow(), { title: 'Show the selected record in all views and keep it there; click again to go back to the live record', class: 'primary' });
    const pinBtn = toggle('Pin', false, () => pinSel(), { title: 'Keep this record: pinned records are never dropped (P)' });
    const valueIn = el('input', { type: 'text', class: 'num-in hist-value', value: S.value, placeholder: 'value', title: 'Frequency in Hz (SI suffixes allowed) or the text to look for', 'aria-label': 'Search value' });
    valueIn.addEventListener('change', () => { S.value = valueIn.value; ctx.changed(); });
    const searchBtn = button('Search', () => (searching ? (searching.cancel = true) : runSearch()), { title: 'Search all stored records' });
    const fetchBtn = button('Fetch from scope', () => (fetching ? (fetching.cancel = true) : fetchDevice()), { title: 'Read the newest records of the scope\'s own history (several requests per record) and add them to the strip' });
    const cmpSel = select([['off', 'No compare'], ['diff', 'Compare: difference'], ['overlay', 'Compare: overlay']], S.cmp, (v) => { S.cmp = v; ctx.changed(); redraw(); }, { title: 'Shift+click a record in the strip to set the record B to compare with' });
    const root = el('div', { class: 'hist-widget' },
      el('div', { class: 'wtools' },
        select(HISTORY_SIZES.map((n) => [n, `Keep ${n}`]), S.size, (v) => { S.size = +v; store.setCapacity(S.size); ctx.changed(); }, { title: 'How many records the browser keeps (pinned ones are kept in addition)' }),
        button('◀', () => step(-1), { class: 'sq', title: 'Older record (Left)' }), button('▶', () => step(1), { class: 'sq', title: 'Newer record (Right)' }),
        pinBtn, showBtn,
        select([['all', 'CH1 + CH2'], ['0', 'CH1'], ['1', 'CH2']], S.ch, (v) => { S.ch = v; ctx.changed(); redraw(); }),
        cmpSel,
        button('Clear', () => { store.clear({ keepPinned: true }); selId = cmpId = null; hits = new Map(); redraw(); }, { title: 'Remove all records except the pinned ones' })),
      el('div', { class: 'wtools' },
        select(SEARCH_KINDS, S.kind, (v) => { S.kind = v; ctx.changed(); }), select([[0, 'CH1'], [1, 'CH2']], S.searchCh, (v) => { S.searchCh = +v; ctx.changed(); }), valueIn, searchBtn,
        button('Clear hits', () => { hits = new Map(); redraw(); }), el('span', { class: 'win-spacer' }),
        select([[10, '10'], [25, '25'], [50, '50'], [100, '100']], S.fetchN, (v) => { S.fetchN = +v; ctx.changed(); }, { title: 'Number of records to fetch' }), fetchBtn, progress),
      strip, el('div', { class: 'spec-stage hist-stage' }, detail), info, hitList);

    const items = () => store.items;
    const idxOf = (id) => store.index(id);
    function selected() { const it = items(); if (!it.length) return null; return (selId !== null && store.get(selId)) || it[it.length - 1]; }
    function select_(id, { show = false } = {}) {
      selId = id; const it = store.get(id); if (it && show) showItem(it);
      ensureVisible(); redraw();
    }
    function step(d) { const it = items(); if (!it.length) return; const cur = selected(), i = clamp(idxOf(cur.id) + d, 0, it.length - 1); select_(it[i].id, { show: !!hub.held }); }
    function pinSel() { const it = selected(); if (it) { store.pin(it.id, !it.pinned); } redraw(); }
    function showItem(it) { hub.showFrame(it.frame); }
    function toggleShow() { if (hub.held) hub.release(); else { const it = selected(); if (it) showItem(it); } updateBtns(); }
    function updateBtns() { const it = selected(); showBtn.textContent = hub.held ? 'Live' : 'Show in scope'; showBtn.title = hub.held ? 'Release the held record and show live records again' : showBtn.title; pinBtn.classList.toggle('on', !!(it && it.pinned)); pinBtn.setAttribute('aria-pressed', String(!!(it && it.pinned))); }
    function ensureVisible() {
      const it = selected(); if (!it) return; const i = idxOf(it.id), w = strip.clientWidth || 400;
      if (i * IW < scroll) scroll = i * IW; else if ((i + 1) * IW > scroll + w) scroll = (i + 1) * IW - w;
    }

    async function runSearch() {
      const kind = S.kind; if (kind === 'text' && !String(S.value).trim()) { info.textContent = 'Enter the text to look for.'; return; }
      searching = { cancel: false }; searchBtn.textContent = 'Cancel';
      const mine = searching, list = items().slice();
      hits = await searchItems(list, kind, S.searchCh, S.value, { cancelled: () => mine.cancel, onProgress: (d, n) => { progress.textContent = `searching ${d} / ${n}`; } });
      progress.textContent = mine.cancel ? 'search cancelled' : '';
      searching = null; searchBtn.textContent = 'Search';
      if (hits.size) { const first = list.find((x) => hits.has(x.id)); if (first) { selId = first.id; ensureVisible(); } }
      redraw();
    }
    async function fetchDevice() {
      if (!hub.scope) { info.textContent = 'Not connected.'; return; }
      fetching = { cancel: false }; fetchBtn.textContent = 'Cancel';
      const mine = fetching, wasLive = hub.live; let got = 0;
      try {
        await hub.pause();
        const inf = await hub.scope.historyInfo();
        if (!inf.ok || !inf.count) throw new Error(inf.ok ? 'the scope history is empty' : `history info refused (result ${inf.result})`);
        const n = Math.min(S.fetchN, inf.count), first = inf.count - n + 1;
        for (let pos = first; pos <= inf.count && !mine.cancel; pos++) {
          progress.textContent = `fetching ${pos - first + 1} / ${n}`;
          const rec = await hub.scope.historyRecord(pos);
          if (!rec.ok) throw new Error(rec.reason);
          const h = rec.header, st = { ...(hub.status || {}), timebase: h.tb, sample_period_ns: h.periodNs || (hub.status && hub.status.sample_period_ns), level: h.level, slope: h.slope };
          const f = makeFrame(rec, st, ++hub.seq); f.time = Date.now() - h.ageMs; f.fromDevice = true;
          store.add(f, { label: `device #${h.recSeq}` }); got++; redraw();
        }
        info.textContent = `${got} record(s) read from the scope's history${mine.cancel ? ' (cancelled)' : ''}. Vertical scale: that of the live view.`;
      } catch (e) { info.textContent = `Fetch failed: ${e.message || e}`; }
      progress.textContent = ''; fetching = null; fetchBtn.textContent = 'Fetch from scope';
      if (wasLive && hub.scope && !hub.live) hub.start();
    }

    function redraw() { if (raf) return; raf = requestAnimationFrame(() => { raf = 0; drawStrip(); drawDetail(); updateBtns(); drawHits(); }); }
    const chs = () => (S.ch === 'all' ? [0, 1] : [+S.ch]);
    function drawStrip() {
      if (!ctx.visible()) return;
      const { g, w, h } = prepCanvas(strip), C = themeColors(), list = items(), cur = selected();
      g.fillStyle = C.field; g.fillRect(0, 0, w, h);
      if (!list.length) { g.fillStyle = C.mute; g.font = '12px system-ui'; g.fillText('No records yet. Start the live view or fetch the scope\'s history.', 10, h / 2); return; }
      const total = list.length * IW; scroll = clamp(scroll, 0, Math.max(0, total - w));
      const a = Math.max(0, Math.floor(scroll / IW)), b = Math.min(list.length, Math.ceil((scroll + w) / IW));
      for (let i = a; i < b; i++) {
        const it = list[i], x = i * IW - scroll, f = it.frame, ih = h - 6;
        g.fillStyle = it === cur ? 'rgba(79,140,255,0.18)' : '#04080b'; g.fillRect(x + 2, 3, IW - 4, ih);
        for (const k of chs()) {
          const c = f.ch[k].counts, n = c.length, cols = IW - 8; g.strokeStyle = k ? C.c2 : C.c1; g.globalAlpha = 0.9; g.lineWidth = 1; g.beginPath();
          for (let X = 0; X < cols; X++) {
            const s0 = Math.floor(X / cols * n), s1 = Math.max(s0 + 1, Math.floor((X + 1) / cols * n)); let mn = 127, mx = -128;
            for (let j = s0; j < s1; j += 2) { if (c[j] < mn) mn = c[j]; if (c[j] > mx) mx = c[j]; }
            const ya = 3 + ih / 2 - mx / 128 * ih / 2, yb = 3 + ih / 2 - mn / 128 * ih / 2; g.moveTo(x + 4 + X + 0.5, ya); g.lineTo(x + 4 + X + 0.5, Math.max(yb, ya + 1));
          }
          g.stroke(); g.globalAlpha = 1;
        }
        g.strokeStyle = it === cur ? C.acc : it.id === cmpId ? C.warn : C.line; g.lineWidth = it === cur || it.id === cmpId ? 2 : 1; g.setLineDash(it.id === cmpId ? [4, 3] : []); g.strokeRect(x + 2.5, 3.5, IW - 5, ih - 1); g.setLineDash([]);
        g.font = '10px ui-monospace, monospace'; g.textBaseline = 'top'; g.fillStyle = C.mute; g.fillText(String(i + 1), x + 5, 5);
        if (it.pinned) { g.fillStyle = C.warn; g.fillText('★', x + IW - 15, 5); }
        if (it.id === cmpId) { g.fillStyle = C.warn; g.fillText('B', x + IW - 14, h - 17); }
        if (hits.has(it.id)) { g.fillStyle = '#ffb02e'; g.fillRect(x + 4, h - 8, IW - 8, 4); }
        if (it.frame.fromDevice) { g.fillStyle = C.acc; g.fillRect(x + 4, 3, 6, 3); }
      }
    }
    function drawTrace(g, c, color, alpha, plot, cpd, lw = 1.3) {
      const n = c.length; g.strokeStyle = color; g.globalAlpha = alpha; g.lineWidth = lw; g.beginPath();
      const cols = Math.floor(plot.w);
      for (let X = 0; X < cols; X++) {
        const s0 = Math.floor(X / cols * n), s1 = Math.max(s0 + 1, Math.floor((X + 1) / cols * n)); let mn = 1e9, mx = -1e9;
        for (let j = s0; j < s1; j++) { if (c[j] < mn) mn = c[j]; if (c[j] > mx) mx = c[j]; }
        const ya = plot.y + plot.h / 2 - mx / cpd * plot.h / 2, yb = plot.y + plot.h / 2 - mn / cpd * plot.h / 2;
        if (X) g.lineTo(plot.x + X + 0.5, ya); else g.moveTo(plot.x + X + 0.5, ya); g.lineTo(plot.x + X + 0.5, Math.max(yb, ya + 1));
      }
      g.stroke(); g.globalAlpha = 1;
    }
    function drawDetail() {
      if (!ctx.visible()) return;
      const { g, w, h } = prepCanvas(detail), C = themeColors(), cur = selected(), B = cmpId !== null ? store.get(cmpId) : null;
      g.fillStyle = '#04080b'; g.fillRect(0, 0, w, h);
      const plot = { x: 0, y: 0, w, h: h - 18 };
      g.strokeStyle = '#1b2a30'; g.lineWidth = 1;
      for (let i = 0; i <= 10; i++) { const x = Math.round(w * i / 10) + 0.5; g.beginPath(); g.moveTo(x, 0); g.lineTo(x, plot.h); g.stroke(); }
      for (let j = 0; j <= 8; j++) { const y = Math.round(plot.h * j / 8) + 0.5; g.beginPath(); g.moveTo(0, y); g.lineTo(w, y); g.stroke(); }
      if (!cur) { info.textContent = ''; return; }
      const f = cur.frame, n = f.n, mode = B ? S.cmp : 'off';
      g.strokeStyle = 'rgba(255,140,40,0.4)'; g.setLineDash([3, 5]); g.beginPath(); g.moveTo(Math.round(TRIG_INDEX / n * w) + 0.5, 0); g.lineTo(Math.round(TRIG_INDEX / n * w) + 0.5, plot.h); g.stroke(); g.setLineDash([]);
      let note = '';
      for (const k of chs()) {
        const col = k ? C.c2 : C.c1;
        if (mode === 'diff') {
          const a = f.ch[k].counts, b = B.frame.ch[k].counts, d = new Float32Array(n); let mx = 0, s2 = 0;
          for (let i = 0; i < n; i++) { d[i] = a[i] - (b[i] ?? 0); mx = Math.max(mx, Math.abs(d[i])); s2 += d[i] * d[i]; }
          drawTrace(g, d, col, 1, plot, 128 * 0.5 > mx * 1.2 ? Math.max(8, mx * 1.2) * 2 : 128);
          note += ` CH${k + 1} difference: max ${Math.round(mx)} cnt, rms ${Math.sqrt(s2 / n).toFixed(1)} cnt.`;
        } else {
          if (mode === 'overlay') drawTrace(g, B.frame.ch[k].counts, '#ff9a3c', 0.55, plot, 128 * 0.6, 1);
          drawTrace(g, f.ch[k].counts, col, 1, plot, 128 * 0.6);
        }
      }
      if (mode === 'diff') { g.strokeStyle = '#35505a'; g.beginPath(); g.moveTo(0, Math.round(plot.h / 2) + 0.5); g.lineTo(w, Math.round(plot.h / 2) + 0.5); g.stroke(); }
      if (B && Math.abs(B.frame.dt - f.dt) > f.dt * 1e-3) note += ' (the two records have different time bases)';
      for (const hh of hits.get(cur.id) || []) if (hh.width) { g.fillStyle = 'rgba(255,176,46,0.35)'; g.fillRect(hh.s / n * w - 2, 0, Math.max(5, hh.width / n * w + 4), plot.h); }
      g.fillStyle = C.mute; g.font = '11px ui-monospace, monospace'; g.textBaseline = 'alphabetic'; g.textAlign = 'center';
      for (let i = 0; i <= 10; i += 2) g.fillText(formatTimeSI((i / 10 * n - TRIG_INDEX) * f.dt, 2), clamp(w * i / 10, 28, w - 28), h - 4);
      g.textAlign = 'left'; g.fillStyle = '#c4d6dc'; g.textBaseline = 'top'; g.fillText(`#${idxOf(cur.id) + 1}${mode === 'diff' ? '  A minus B' : mode === 'overlay' ? '  A (B in orange)' : ''}`, 8, 6);
      const m = frameMeasure(f, S.ch === '1' ? 1 : 0);
      info.textContent = `Record ${idxOf(cur.id) + 1} of ${items().length}${cur.pinned ? ', pinned' : ''}${f.fromDevice ? `, from the scope (${cur.label})` : ''}  ·  ${new Date(f.time).toLocaleTimeString()}  ·  ${tbLabel(f.status ? f.status.timebase : 0)}, ${formatSI(1 / f.dt, 'Sa/s', 3)}  ·  CH${(S.ch === '1' ? 1 : 0) + 1}: ${Number.isFinite(m.freq) ? formatSI(m.freq, 'Hz', 4) : 'no frequency'}${note}`;
    }
    function drawHits() {
      const rows = [];
      for (const [id, hh] of hits) { const it = store.get(id); if (!it) continue; for (const x of hh.slice(0, 3)) rows.push({ it, x }); }
      rows.sort((a, b) => idxOf(a.it.id) - idxOf(b.it.id));
      hitList.hidden = !rows.length;
      hitList.replaceChildren(el('div', { class: 'hist-hits-head', textContent: `${hits.size} record(s) match` }), ...rows.slice(0, 60).map(({ it, x }) => {
        const r = el('button', { type: 'button', class: `hist-hit${it === selected() ? ' on' : ''}`, title: 'Show this hit in the scope views', textContent: `#${idxOf(it.id) + 1}  CH${x.ch + 1}  ${x.label}${x.width ? `  at ${formatTimeSI((x.s - TRIG_INDEX) * it.frame.dt, 3)}` : ''}` });
        r.addEventListener('click', () => { select_(it.id, { show: true }); if (x.width || x.s) { hub.jump({ s0: x.s, s1: x.s + Math.max(1, x.width) }); hub.setMark({ s0: x.s, s1: x.s + Math.max(1, x.width), label: x.label }); } });
        return r;
      }));
    }

    const hitIndex = (e) => { const r = strip.getBoundingClientRect(); return Math.floor((e.clientX - r.left + scroll) / IW); };
    strip.addEventListener('click', (e) => {
      const i = hitIndex(e), it = items()[i]; if (!it) return;
      if (e.shiftKey) { cmpId = cmpId === it.id ? null : it.id; if (cmpId !== null && S.cmp === 'off') { S.cmp = 'diff'; ctx.changed(); cmpSel.value = 'diff'; } redraw(); } else select_(it.id, { show: !!hub.held });
    });
    strip.addEventListener('dblclick', (e) => { const it = items()[hitIndex(e)]; if (it) select_(it.id, { show: true }); });
    strip.addEventListener('wheel', (e) => { e.preventDefault(); step(Math.sign(e.deltaY || e.deltaX)); }, { passive: false });
    strip.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowLeft') step(-1); else if (e.key === 'ArrowRight') step(1); else if (e.key === 'Home') { const it = items()[0]; if (it) select_(it.id); } else if (e.key === 'End') { const it = items(); if (it.length) select_(it[it.length - 1].id); }
      else if (e.key === 'p' || e.key === 'P') pinSel(); else if (e.key === 'Enter') { const it = selected(); if (it) { select_(it.id, { show: true }); } } else return;
      e.preventDefault();
    });
    const offStore = store.onChange(() => { if (selId === null) ensureVisible(); redraw(); });
    ctx.on('held', () => { updateBtns(); redraw(); });
    ctx.on('conn', () => redraw());
    void hover;
    const s1 = onResize(strip, redraw), s2 = onResize(detail, redraw);
    redraw();
    return { el: root, refresh: redraw, destroy: () => { s1(); s2(); offStore(); cancelAnimationFrame(raf); } };
  },
};
