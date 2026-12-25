// Setups: named snapshots of the time base and trigger, kept in the browser, applied with one click through the guarded CONFIG command (hub.configure).
// A setup holds only CONFIG fields. The vertical stage, registers and RUN / STOP are never part of it.
import { el, button, downloadBlob } from '../ui.js';
import { SetupStore, setupFromStatus, applySetup, describeSetup } from '../setups.js';

export const setupsWidget = {
  label: 'Setups', units: { w: 8, h: 8 }, minW: 260, minH: 200,
  create(ctx) {
    const hub = ctx.hub, S = ctx.state;
    if (typeof S.name !== 'string') S.name = '';
    const store = new SetupStore(window.localStorage);
    const slots = { A: null, B: null };
    const msg = el('div', { class: 'stp-msg', attrs: { role: 'status' } }), why = el('div', { class: 'stp-why muted' });
    const nameIn = el('input', { type: 'text', placeholder: 'Name of the setup', maxLength: 60, value: S.name, class: 'name-in', autocomplete: 'off', attrs: { 'aria-label': 'Setup name' } });
    nameIn.addEventListener('change', () => { S.name = nameIn.value; ctx.changed(); });
    const bSave = button('Save current', () => saveCurrent(), { class: 'primary', title: 'Store the time base and trigger the scope has now' });
    const slotRow = el('div', { class: 'stp-slots' });
    const list = el('div', { class: 'stp-list' });
    const file = el('input', { type: 'file', accept: '.json,application/json', hidden: true });
    file.addEventListener('change', async () => { const f = file.files[0]; file.value = ''; if (!f) return; const r = store.importJson(await f.text()); msg.textContent = r.ok ? `Imported ${r.imported} setup(s)${r.problems.length ? ` (${r.problems[0]})` : ''}.` : `Not imported: ${r.problems[0]}`; paint(); });
    const root = el('div', { class: 'setups-widget' },
      el('div', { class: 'wtools' }, nameIn, bSave, el('span', { class: 'win-spacer' }), button('Export', () => downloadBlob('opentrace-setups.json', `${JSON.stringify(store.exportJson(), null, 1)}\n`), { title: 'Save all setups as a file' }), button('Import', () => file.click(), { title: 'Add setups from a file' }), file),
      slotRow, why, msg, list);

    const canApply = () => (!hub.connected ? 'Not connected.' : !hub.controlEnabled ? 'Control is not enabled (tick "Enable control" in the Control widget).' : '');
    const current = () => setupFromStatus(hub.status);

    function saveCurrent() {
      const s = current();
      if (!s) { msg.textContent = 'No status from the scope yet.'; return; }
      const r = store.save(nameIn.value, s);
      msg.textContent = r.ok ? `Saved "${r.name}".` : r.error; if (r.ok) paint();
    }
    async function doApply(s, label) {
      const w = canApply();
      if (w) { msg.textContent = w; return; }
      try { const r = await applySetup(hub, s); msg.textContent = r.ok ? `Applied ${label}.` : 'The scope refused a value; nothing was changed.'; } catch (e) { msg.textContent = String(e.message || e); }
    }
    function paint() {
      const w = canApply();
      why.textContent = w ? `Applying is off: ${w}` : '';
      slotRow.replaceChildren(el('span', { class: 'muted', textContent: 'A / B' }),
        ...['A', 'B'].flatMap((k) => [
          button(`Store ${k}`, () => { const s = current(); if (!s) { msg.textContent = 'No status from the scope yet.'; return; } slots[k] = s; msg.textContent = `Stored ${k}: ${describeSetup(s)}.`; paint(); }, { title: `Remember the current setup in slot ${k} (memory only)` }),
          button(slots[k] ? `Apply ${k}` : `${k} empty`, () => doApply(slots[k], `slot ${k}`), { disabled: !slots[k] || !!w, title: slots[k] ? describeSetup(slots[k]) : 'Nothing stored' })]));
      const names = store.names();
      list.replaceChildren(...(names.length ? names.map((n) => {
        const s = store.get(n);
        return el('div', { class: 'stp-row' },
          el('div', { class: 'stp-name' }, el('b', { textContent: n }), el('small', { class: 'muted', textContent: describeSetup(s) })),
          button('Apply', () => doApply(s, `"${n}"`), { disabled: !!w, title: w || 'Send this time base and trigger to the scope' }),
          button('Rename', () => { const to = window.prompt('New name', n); if (to === null) return; const r = store.rename(n, to); msg.textContent = r.ok ? `Renamed to "${r.name}".` : r.error; paint(); }, { class: 'stp-ren' }),
          button('×', () => { store.remove(n); paint(); }, { class: 'mx', title: `Delete "${n}"`, attrs: { 'aria-label': `Delete ${n}` } }));
      }) : [el('div', { class: 'muted stp-none', textContent: 'No saved setups yet. Set up the scope, type a name and press "Save current".' })]));
    }
    ctx.on('conn', paint); ctx.on('control', paint); ctx.on('status', () => { if (!list.children.length) paint(); });
    paint();
    return { el: root, refresh: paint, exportJson: () => ({ name: 'opentrace-setups.json', text: `${JSON.stringify(store.exportJson(), null, 1)}\n` }) };
  },
};
