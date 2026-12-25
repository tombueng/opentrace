// AI panel: the state of the scope in plain words (live), the key numbers and cautions, and what an AI agent did through the agent port.
// The explanation is built by explain.js from STATUS and the shown record; nothing is acquired here.
import { el, toggle, button } from '../ui.js';
import { explainState } from '../explain.js';
import { installAgent } from '../agent.js';
import { formatSI, formatFreqSI, formatTimeSI } from '../frames.js';

export const aiWidget = {
  label: 'AI panel', units: { w: 10, h: 9 }, minW: 300, minH: 220,
  create(ctx) {
    const hub = ctx.hub, S = ctx.state;
    if (typeof S.numbers !== 'boolean') S.numbers = true;
    const port = hub.agent || installAgent(hub, {});
    const textEl = el('div', { class: 'ai-text', attrs: { 'aria-live': 'polite' } }), numsEl = el('div', { class: 'ai-nums' }), callsEl = el('div', { class: 'ai-calls', attrs: { role: 'log' } });
    const allow = el('input', { type: 'checkbox', id: `ai-allow-${ctx.id}` });
    allow.addEventListener('change', () => { port.setAllowControl(allow.checked); });
    const agentBox = el('div', { class: 'ai-agent' },
      el('label', { title: 'Lets an agent that calls window.opentraceAgent change the time base, the trigger and RUN / STOP / SINGLE. Off at every page load.' }, allow, el('span', { textContent: 'Allow agent control' })),
      el('div', { class: 'muted', textContent: 'Reads (explainState, getStatus, measure, capture) always work. Changes need this tick and "Enable control" in the Control widget. Everything an agent sends is marked "agent" in the link log.' }));
    const root = el('div', { class: 'ai-widget' },
      el('div', { class: 'wtools' }, el('b', { textContent: 'In plain words' }), el('span', { class: 'win-spacer' }),
        toggle('Numbers', S.numbers, (v) => { S.numbers = v; ctx.changed(); paint(); }, { title: 'Show the key numbers' }),
        button('Copy', () => { const r = state(); navigator.clipboard?.writeText(r.summary).catch(() => {}); }, { title: 'Copy the explanation as text' })),
      el('div', { class: 'ai-body' }, textEl, numsEl, el('h4', { class: 'ai-sec', textContent: 'Agent' }), agentBox, el('h4', { class: 'ai-sec', textContent: 'What the agent did (newest last)' }), callsEl));

    const state = () => explainState({ status: hub.status, frame: hub.frame, connected: hub.connected, sim: hub.sim, stats: port.stats, mode: hub.mode, held: !!hub.held });
    const card = (label, value) => el('div', { class: 'ai-num' }, el('span', { textContent: label }), el('b', { textContent: value }));
    function paint() {
      if (!ctx.visible()) return;
      const r = state();
      textEl.replaceChildren(...r.lines.map((l) => el('p', { class: l.severity, textContent: l.text })));
      const n = r.numbers, cards = [];
      if (S.numbers) {
        if (n.timebase) cards.push(card('Time per division', formatTimeSI(n.timebase.timePerDivS, 3)), card('Record length', formatTimeSI(n.timebase.recordS, 3)));
        if (n.trigger) cards.push(card('Trigger', `${n.trigger.type} ${n.trigger.slope}, ${n.trigger.mode}`), card('Level', `${n.trigger.levelCounts} cnt${n.trigger.levelV !== null ? ` / ${formatSI(n.trigger.levelV, 'V', 3)}` : ''}`));
        for (const c of (n.last && n.last.ch) || []) cards.push(card(`CH${c.ch} peak-peak`, formatSI(c.vpp, '', 3)), card(`CH${c.ch} frequency`, c.freq ? formatFreqSI(c.freq, 4) : '-'));
        if (n.stats) cards.push(card('Records', `${n.stats.records} (${n.stats.forced} forced)`));
      }
      numsEl.replaceChildren(...cards);
    }
    function paintCalls() {
      allow.checked = port.allowControl;
      const rows = port.calls.slice(-40).map((c) => el('div', { class: c.ok ? '' : 'bad' }, el('span', { class: 't', textContent: new Date(c.time).toISOString().slice(11, 19) }), el('span', { textContent: `${c.name}${Object.keys(c.args || {}).length ? ` ${JSON.stringify(c.args)}` : ''} - ${c.ok ? c.text : `refused: ${c.text}`}` })));
      callsEl.replaceChildren(...(rows.length ? rows : [el('div', { class: 'muted', textContent: 'Nothing yet. An agent calls window.opentraceAgent.explainState() and the other methods.' })]));
      callsEl.scrollTop = callsEl.scrollHeight;
    }
    let timer = null;
    const soon = () => { if (timer) return; timer = setTimeout(() => { timer = null; paint(); }, 400); };       // throttled: records arrive faster than anyone reads
    for (const ev of ['frame', 'status', 'conn', 'mode', 'held']) ctx.on(ev, soon);
    const off = port.onChange(paintCalls);
    paint(); paintCalls();
    return { el: root, refresh: () => { paint(); paintCalls(); }, destroy: () => { off(); clearTimeout(timer); } };
  },
};
