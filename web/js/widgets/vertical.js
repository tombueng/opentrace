// Vertical: range (V/div), coupling, bandwidth limit, position, channel on / off, probe factor and invert of CH1 and CH2, the relay quota, the gate, auto range
// and "Restore". Everything goes through hub.vertical* = js/vertical.js (one change per call, stepwise, read back, logged) on the guarded commands of
// protocol.js. The gate is never opened from here: a closed gate is shown with its reason and the analog controls stay locked.
import { el, select, button } from '../ui.js';
import { formatSI } from '../frames.js';
import { explainUsbError } from '../errors.js';
import { RANGES_INPUT_V, PROBE_X, COUPLINGS, COUPLING_LABEL, VerticalError, relayText, relayCost, positionLimit, SENSITIVE_BELOW, MAX_AUTORANGE_CHANGES } from '../vertical.js';
import { GATE_MODES } from '../simfront.js';

const vdivText = (v) => `${formatSI(v, 'V', 3)}/div`;
const GATE_TITLE = { gate_closed: 'Gate closed', not_armed: 'Not armed', channel_locked: 'Front end locked' };
const GATE_LABEL = { open: 'open (started with -K)', closed: 'closed (default boot, locked)', locked: 'locked (hardware rule hit)' };

export const verticalWidget = {
  label: 'Vertical', units: { w: 9, h: 11 }, minW: 270, minH: 240,
  create(ctx) {
    const hub = ctx.hub;
    let allowSensitive = false, working = '';                          // never saved: every page load starts without the permission
    const msg = el('div', { class: 'vt-msg', attrs: { role: 'status', 'aria-live': 'polite' } });
    const say = (text, kind = '') => { msg.className = `vt-msg ${kind}`; msg.replaceChildren(...(Array.isArray(text) ? text : [text])); };

    async function act(label, fn) {
      working = label; say(`${label} ...`, 'busy'); sync();
      try { const r = await fn(); working = ''; sync(); return r; } catch (e) {
        working = '';
        if (e instanceof VerticalError) say([el('b', { textContent: e.message }), e.hint ? el('span', { textContent: ` ${e.hint}` }) : null], 'bad');
        else { const ex = explainUsbError(e); say([el('b', { textContent: `${ex.title}: ` }), el('span', { textContent: ex.steps[0] })], 'bad'); console.error(e); }
        sync(); return null;
      }
    }

    const enable = el('input', { type: 'checkbox', id: `ven-${ctx.id}` });
    enable.addEventListener('change', () => hub.setControlEnabled(enable.checked));
    const enableRow = el('label', { class: 'ctl-enable', htmlFor: enable.id }, enable, el('span', { textContent: 'Enable control' }),
      el('small', { class: 'muted', textContent: 'the same switch as in the Control widget; without it nothing here sends anything' }));
    const gateBox = el('div', { class: 'vt-gate', attrs: { role: 'status' } });
    const meterFill = el('i'), meter = el('div', { class: 'vt-meter', attrs: { 'aria-hidden': 'true' } }, meterFill);
    const quotaText = el('span', { class: 'vt-quota-text' });
    const quota = el('div', { class: 'vt-quota', title: 'The firmware allows at most 40 relay changes in any 10 minutes (coupling, bandwidth limit and the crossing of the 1:25 divider between 200 mV and 500 mV at the input), counted on the device for every caller alike. Shown for information: a change that would exceed it is refused by the device itself, not pre-checked here.' }, el('span', { class: 'vt-lbl', textContent: 'Relay quota' }), meter, quotaText);
    const sensCb = el('input', { type: 'checkbox', id: `vs-${ctx.id}` });
    sensCb.addEventListener('change', () => { allowSensitive = sensCb.checked; sync(); });
    const sensRow = el('label', { class: 'vt-sens', htmlFor: sensCb.id, title: 'The ranges of 2, 5 and 10 mV/div at the input are the most sensitive; the firmware only takes them with this permission' }, sensCb,
      el('span', { textContent: 'Allow sensitive ranges (below 20 mV/div at the input)' }));

    const cards = [1, 2].map((ch) => {
      const probeSel = () => (hub.vstate ? hub.vstate.channels[ch - 1].probe : 10);
      const vdivSel = el('select', { class: 'vt-vdiv', title: 'Volts per division as the scope shows them (range at the input x probe factor)', attrs: { 'aria-label': `CH${ch} volts per division` } });
      vdivSel.addEventListener('change', () => { const i = +vdivSel.value; act(`CH${ch} V/div`, () => hub.verticalSet(ch, { vdiv: +(RANGES_INPUT_V[i] * probeSel()).toPrecision(9) }, { allowSensitive })); });
      const less = button('◀', () => act(`CH${ch} V/div`, () => hub.verticalStep(ch, -1, { allowSensitive })), { class: 'sq', title: 'More sensitive: one range down, like turning the knob left' });
      const more = button('▶', () => act(`CH${ch} V/div`, () => hub.verticalStep(ch, +1, { allowSensitive })), { class: 'sq', title: 'Larger V/div: one range up, like turning the knob right' });
      const coup = COUPLINGS.map((c) => button(COUPLING_LABEL[c], () => act(`CH${ch} coupling`, () => hub.verticalSet(ch, { coupling: c })), { class: 'seg', dataset: { v: c }, title: `Coupling ${COUPLING_LABEL[c]}. DC and GND are only reached through AC; each step is one relay change.` }));
      const flip = (b, label, param) => () => { const want = !b.classList.contains('on'); act(label, () => hub.verticalSet(ch, { [param]: want })); };
      const bw = button('20 MHz limit', null, { class: 'tog', title: 'Bandwidth limit (one relay change)' }); bw.onclick = flip(bw, `CH${ch} bandwidth limit`, 'bwLimit');
      const posNum = el('input', { type: 'number', step: '0.2', min: '-4', max: '4', class: 'num-in vt-pos', title: 'Vertical position in divisions (up is plus; the visible grid is +-4 divisions)', attrs: { 'aria-label': `CH${ch} position in divisions` } });
      const posTo = (div) => act(`CH${ch} position`, () => hub.verticalSet(ch, { position: div }));
      const nudge = (d) => { const c = hub.vstate && hub.vstate.channels[ch - 1]; if (c) { const lim = positionLimit(c.rangeIndex) / 25, n = Math.max(-lim, Math.min(lim, +(c.positionDiv + d).toFixed(2))); posTo(n); } };
      posNum.addEventListener('change', () => { const c = hub.vstate && hub.vstate.channels[ch - 1], lim = c ? positionLimit(c.rangeIndex) / 25 : 4, n = Math.max(-lim, Math.min(lim, +posNum.value || 0)); posNum.value = String(n); posTo(n); });
      const down = button('▼', () => nudge(-0.2), { class: 'sq', title: 'Move the trace down by 0.2 division' }), up = button('▲', () => nudge(0.2), { class: 'sq', title: 'Move the trace up by 0.2 division' });
      const zero = button('0', () => posTo(0), { class: 'sq', title: 'Position 0' });
      const probe = PROBE_X.map((p) => button(`${p}x`, () => act(`CH${ch} probe`, () => hub.verticalSet(ch, { probe: p })), { class: 'seg', dataset: { v: String(p) }, title: `Tell the scope that your probe is ${p}x (scales every voltage; nothing is switched in the hardware)` }));
      const inv = button('Invert', null, { class: 'tog', title: 'Invert the trace (display only)' }); inv.onclick = flip(inv, `CH${ch} invert`, 'invert');
      const onOff = button('On', null, { class: 'tog vt-on', title: 'Show the channel (display only)' }); onOff.onclick = flip(onOff, `CH${ch} on / off`, 'enabled');
      const read = el('div', { class: 'vt-read' });
      const note = el('div', { class: 'muted ctl-note vt-note' });
      const row = (name, ...kids) => el('div', { class: 'vt-row' }, el('span', { class: 'vt-lbl', textContent: name }), ...kids);
      const node = el('section', { class: `vt-ch c${ch}` },
        el('div', { class: 'vt-head' }, el('b', { textContent: `CH${ch}` }), read, onOff),
        row('V/div', less, vdivSel, more), row('Coupling', el('div', { class: 'seg-group' }, ...coup), bw),
        row('Position', down, posNum, up, zero, el('span', { class: 'muted', textContent: 'div' })),
        row('Probe', el('div', { class: 'seg-group' }, ...probe), inv), note);
      return { ch, node, vdivSel, less, more, coup, bw, posNum, down, up, zero, probe, inv, onOff, read, note, hw: [vdivSel, less, more, ...coup, bw, posNum, down, up, zero], sw: [...probe, inv, onOff], optsFor: null };
    });
    const chans = el('div', { class: 'vt-chs' }, ...cards.map((c) => c.node));

    const autoBtns = [1, 2].map((ch) => button(`Autorange CH${ch}`, () => runAutorange(ch), { class: `vt-auto c${ch}`, title: `Choose V/div for CH${ch} so that the signal fills 60 to 80 % of the grid (at most ${MAX_AUTORANGE_CHANGES} range changes; coupling, position and probe stay)` }));
    const restoreBtn = button('Restore', () => act('Restore', async () => {
      const r = await hub.verticalRestore();
      say(r.changed ? `Restored ${r.restored.length} setting${r.restored.length > 1 ? 's' : ''} to the state the scope had when this page connected.` : 'Nothing to restore: the settings are those of the start.', 'ok');
    }), { title: 'Go back to the settings the scope had when this page connected, one change at a time' });
    async function runAutorange(ch) {
      await act(`Autorange CH${ch}`, async () => {
        const r = await hub.verticalAutorange(ch, { maxChanges: MAX_AUTORANGE_CHANGES, allowSensitive });
        const head = { converged: 'Autorange done', best_available: 'Autorange: the best range available', no_signal: 'Autorange: no signal', overdriven: 'Autorange: signal too large', max_changes: 'Autorange stopped (change limit)',
          relay_limit: 'Autorange stopped at the relay limit', no_record: 'Autorange: no record', refused: 'Autorange refused', cancelled: 'Autorange stopped' }[r.status] || `Autorange: ${r.status}`;
        const steps = el('details', {}, el('summary', { textContent: `${r.steps.length} step${r.steps.length === 1 ? '' : 's'}` }), el('ol', {}, ...r.steps.map((s) => el('li', { textContent: s.action === 'measure' ? `Measured at ${vdivText(s.vdiv)}: ${s.fillPct} % of the grid${s.clipped ? ', clipped' : ''}. ${s.decision || ''}` : s.action === 'set_range' && !s.refused ? `Set ${vdivText(s.toVdiv)}.` : s.message || s.action }))));
        say([el('b', { textContent: `${head}: ` }), el('span', { textContent: `CH${ch} ${vdivText(r.vdiv)}${r.fillPct !== null ? `, ${Math.round(r.fillPct)} % of the grid` : ''}, ${r.changes} change${r.changes === 1 ? '' : 's'}, ${r.relayChanges} relay change${r.relayChanges === 1 ? '' : 's'}. ${r.message}` }), steps], r.status === 'converged' ? 'ok' : r.status === 'refused' || r.status === 'relay_limit' ? 'bad' : '');
      });
    }
    const actions = el('div', { class: 'vt-actions' }, ...autoBtns, restoreBtn);

    const gateSel = select(GATE_MODES.map((m) => [m, GATE_LABEL[m]]), 'open', (m) => hub.setSimGate(m), { title: 'The gate state of the simulated front end (the real gate is opened at the scope, never from this page)' });
    const simBox = el('section', { class: 'ctl-sec sim-only vt-sim' }, el('h4', { textContent: 'Simulator: front end' }),
      el('div', { class: 'vt-row' }, el('span', { class: 'vt-lbl', textContent: 'Gate' }), gateSel),
      el('div', { class: 'vt-row' }, el('span', { class: 'vt-lbl', textContent: 'Relays' }), button('Use 30', () => hub.setSimGate(undefined, 30), { title: 'Pretend that 30 relay changes were made in the last 10 minutes' }),
        button('Use all 40', () => hub.setSimGate(undefined, 40)), button('Clear', () => hub.setSimGate(undefined, 0))));

    const root = el('div', { class: 'vertical-widget control-widget' }, enableRow, gateBox, quota, sensRow, chans, actions, msg, simBox);

    function sync() {
      const s = hub.vstate, locked = !hub.connected || !hub.controlEnabled || !!working, hwLocked = locked || !s || !s.gate.writable;
      enable.checked = hub.controlEnabled; enable.disabled = !hub.connected; enableRow.hidden = hub.sim;
      simBox.hidden = !hub.sim; if (hub.sim && hub.simScope) gateSel.value = hub.simScope.front.mode;
      root.classList.toggle('locked', !hub.controlEnabled || !hub.connected);
      if (!hub.connected) gateBox.replaceChildren(el('span', { class: 'muted', textContent: 'Not connected.' }));
      else if (!s) { gateBox.dataset.level = 'warn'; gateBox.replaceChildren(el('b', { textContent: 'No vertical state' }), el('span', { textContent: ' The scope did not report its vertical stage (an older otd), or no status has arrived yet. Nothing can be changed.' })); }
      else if (s.gate.writable) { gateBox.dataset.level = 'ok'; gateBox.replaceChildren(el('b', { textContent: 'Gate open' }), el('span', { class: 'muted', textContent: ` ${s.gate.mode}${hub.controlEnabled ? '' : '. Locked until you tick "Enable control".'}` })); }
      else {
        gateBox.dataset.level = s.gate.kind === 'channel_locked' ? 'bad' : 'warn';
        gateBox.replaceChildren(el('b', { textContent: `${GATE_TITLE[s.gate.kind] || 'Gate closed'}: V/div, coupling, bandwidth limit and position are locked.` }), el('div', { textContent: s.gate.reason }),
          el('div', { class: 'muted', textContent: 'Reading works. Probe, invert and channel on / off need no gate. This page never opens the gate; it is a deliberate step at the scope.' }));
      }
      if (s) {
        const q = relayText(s.relay); quotaText.textContent = q.text; quota.dataset.level = q.level; meterFill.style.width = `${100 * s.relay.remaining / s.relay.limit}%`;
      } else { quotaText.textContent = '-'; meterFill.style.width = '0%'; quota.dataset.level = ''; }
      for (const c of cards) {
        const d = s && s.channels[c.ch - 1];
        for (const x of c.hw) x.disabled = hwLocked; for (const x of c.sw) x.disabled = locked || !s;
        c.node.classList.toggle('off', !!d && !d.enabled);
        if (!d) { c.read.textContent = '-'; continue; }
        c.read.textContent = `${vdivText(d.vdiv)} · ${COUPLING_LABEL[d.coupling]} · ${d.probe}x${d.bwLimit ? ' · BW' : ''}`;
        if (document.activeElement !== c.vdivSel) {
          c.vdivSel.replaceChildren(...RANGES_INPUT_V.map((v, i) => el('option', { value: String(i), textContent: `${vdivText(v * d.probe)}${d.probe === 1 ? '' : `  (input ${formatSI(v, 'V', 2)})`}${i < SENSITIVE_BELOW ? '  sensitive' : ''}` })));
          c.vdivSel.value = String(d.rangeIndex);
        }
        for (const b of c.coup) { b.classList.toggle('on', b.dataset.v === d.coupling); b.setAttribute('aria-pressed', String(b.dataset.v === d.coupling)); }
        for (const b of c.probe) { b.classList.toggle('on', +b.dataset.v === d.probe); b.setAttribute('aria-pressed', String(+b.dataset.v === d.probe)); }
        for (const [b, v] of [[c.bw, d.bwLimit], [c.inv, d.invert], [c.onOff, d.enabled]]) { b.classList.toggle('on', v); b.setAttribute('aria-pressed', String(v)); }
        c.onOff.textContent = d.enabled ? 'On' : 'Off';
        if (document.activeElement !== c.posNum) { c.posNum.value = String(+d.positionDiv.toFixed(2)); }
        const lim = positionLimit(d.rangeIndex) / 25; c.posNum.min = String(-lim); c.posNum.max = String(lim);
        c.less.disabled = c.less.disabled || d.rangeIndex === 0; c.more.disabled = c.more.disabled || d.rangeIndex === 10;
        if (d.rangeIndex <= SENSITIVE_BELOW && !allowSensitive) c.less.disabled = true;
        const cost = [`Coupling to GND from DC: ${relayCost('coupling', 'dc', 'gnd')} relay changes`];
        c.note.textContent = d.enabled ? (s.menuPage !== -1 ? 'A menu is open on the scope: probe, invert and on / off are refused until it is closed.' : `Input range ${formatSI(d.inputVdiv, 'V', 3)}/div x probe ${d.probe}. ${cost[0]}.`) : 'Channel is switched off (display only).';
      }
      autoBtns.forEach((b, i) => { b.disabled = hwLocked || (hub.vstate && !hub.vstate.channels[i].enabled); });
      restoreBtn.disabled = locked || !hub.vbase;
    }
    for (const ev of ['vertical', 'conn', 'control', 'simsource']) ctx.on(ev, sync);
    const unwatch = hub.watchVertical();
    sync();
    return { el: root, refresh: sync, destroy: unwatch };
  },
};
