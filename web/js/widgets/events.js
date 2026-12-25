// Event table: every glitch, runt, ringing and bus error frame found in the incoming records, with time stamps; a click shows it in the scope views.
import { el, select, toggle, button, downloadBlob } from '../ui.js';
import { detectEvents, eventsCsv, eventTime, EVENT_TYPES } from '../analysis/events.js';
import { formatTimeSI } from '../frames.js';

const MAX_EVENTS = 1000, KEEP_FRAMES = 100, SHOWN_ROWS = 300;
const DEFAULTS = { types: { glitch: true, runt: true, ringing: true, error: false }, busErrors: false, ringPct: 12, filter: 'all', paused: false };

export const eventsWidget = {
  label: 'Events', units: { w: 10, h: 8 }, minW: 300, minH: 200,
  create(ctx) {
    const S = ctx.state, hub = ctx.hub;
    for (const [k, v] of Object.entries(DEFAULTS)) if (S[k] === undefined) S[k] = typeof v === 'object' ? { ...v } : v;
    const events = []; let nextN = 1, records = 0, lastKey = '';
    const tbody = el('tbody'), info = el('div', { class: 'events-info' });
    const types = el('div', { class: 'events-types' }, ...EVENT_TYPES.map(([id, label]) => toggle(label, !!S.types[id], (v) => { S.types[id] = v; ctx.changed(); }, { title: `Detect: ${label}` })));
    const root = el('div', { class: 'events-widget' },
      el('div', { class: 'wtools' }, types,
        select([[8, 'Ringing 8 %'], [12, 'Ringing 12 %'], [20, 'Ringing 20 %'], [35, 'Ringing 35 %']], S.ringPct, (v) => { S.ringPct = +v; ctx.changed(); }, { title: 'Smallest overshoot that counts as ringing (share of the swing)' }),
        select([['all', 'Show all'], ...EVENT_TYPES], S.filter, (v) => { S.filter = v; ctx.changed(); paint(); }, { title: 'Filter the table' }),
        toggle('Pause', S.paused, (v) => { S.paused = v; ctx.changed(); }, { title: 'Stop looking for events' }),
        button('Clear', () => { events.length = 0; records = 0; paint(); }), button('Export CSV', () => downloadBlob('opentrace-events.csv', eventsCsv(rows()), 'text/csv'), { title: 'Save the events of the table' })),
      el('div', { class: 'events-scroll' }, el('table', { class: 'events-table' },
        el('thead', {}, el('tr', {}, ...['#', 'Type', 'Ch', 'Time (re. trigger)', 'Record time', 'Detail'].map((t) => el('th', { textContent: t })))), tbody)), info);

    const rows = () => events.filter((e) => S.filter === 'all' || e.type === S.filter);
    function onRecord(f) {
      if (S.paused || f.shown) return;
      records++;
      const want = new Set(Object.keys(S.types).filter((k) => S.types[k]));
      let found = [];
      try { found = detectEvents(f, { types: want, busErrors: want.has('error'), ringPct: S.ringPct }); } catch (e) { console.error('event detection:', e); }
      for (const e of found) {
        events.push({ n: nextN++, type: e.type, ch: e.ch, seq: f.seq, s: e.s, width: e.width, size: e.size, tRel: eventTime(f, e.s), tAbs: f.time || Date.now(), dt: f.dt });
        const k = events.length - 1; void k;
      }
      for (const e of events.slice(-KEEP_FRAMES)) if (e.seq === f.seq) e.frame = f;
      if (events.length > MAX_EVENTS) events.splice(0, events.length - MAX_EVENTS);
      if (events.length > KEEP_FRAMES) for (const e of events.slice(0, events.length - KEEP_FRAMES)) delete e.frame;
      if (found.length || records % 10 === 0) paint();
    }
    const off = hub.on('record', onRecord);

    function open(e) {
      let f = e.frame || hub.history.items.find((x) => x.frame.seq === e.seq)?.frame;
      if (hub.frame && hub.frame.seq === e.seq) f = hub.frame;
      const s0 = e.s, s1 = e.s + Math.max(1, e.width), label = `${e.type} ${e.size}`;
      if (!f) { info.textContent = 'This record is no longer stored (raise the history size in the History widget).'; return; }
      if (!hub.frame || hub.frame.seq !== e.seq || (!hub.held && f !== hub.frame)) hub.showFrame(f);
      hub.jump({ s0, s1 }); hub.setMark({ s0, s1, label });
    }
    function paint() {
      if (!ctx.visible()) return;
      const list = rows().slice(-SHOWN_ROWS).reverse();
      tbody.replaceChildren(...list.map((e) => {
        const tr = el('tr', { class: `events-row ev-${e.type}`, tabindex: 0, title: 'Show in the scope view' },
          el('td', { textContent: String(e.n) }), el('td', {}, el('span', { class: `events-chip ev-${e.type}`, textContent: EVENT_TYPES.find((t) => t[0] === e.type)[1] })), el('td', { textContent: `CH${e.ch + 1}`, class: e.ch ? 'c2' : 'c1' }),
          el('td', { textContent: formatTimeSI(e.tRel, 4) }), el('td', { textContent: new Date(e.tAbs).toTimeString().slice(0, 8) }), el('td', { textContent: e.size }));
        tr.addEventListener('click', () => open(e)); tr.addEventListener('keydown', (k) => { if (k.key === 'Enter') open(e); });
        return tr;
      }));
      const counts = {}; for (const e of events) counts[e.type] = (counts[e.type] || 0) + 1;
      info.textContent = events.length ? `${events.length} event(s) in ${records} record(s): ${EVENT_TYPES.map(([id, l]) => `${counts[id] || 0} ${l.toLowerCase()}`).join(', ')}${list.length < rows().length ? `  ·  newest ${SHOWN_ROWS} shown` : ''}` : `${records} record(s) checked, no events.${S.paused ? ' Paused.' : ''}`;
    }
    void lastKey;
    paint();
    return { el: root, refresh: paint, destroy: () => off(), events };
  },
};
