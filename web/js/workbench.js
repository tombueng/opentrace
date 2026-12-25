// The workbench: toolbar (widgets, layouts, grid, live), menus, keyboard shortcuts, theme and UI scale, persistence of the layout in localStorage.
import { Workspace } from './workspace.js';
import { REGISTRY } from './widgets/index.js';
import { PRESETS, presetLayout, GRIDS } from './layout.js';
import { el, select, toggle, button, downloadBlob } from './ui.js';
import * as X from './export.js';

const KEY_LAST = 'opentrace.layout.last', KEY_LAYOUTS = 'opentrace.layouts', KEY_PREFS = 'opentrace.prefs';
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (_) { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch (_) { return false; } },
};
const SCALES = [0.85, 1, 1.15, 1.3, 1.5];

export const SHORTCUTS = [
  ['F6 / Shift+F6', 'Focus the next / previous widget'],
  ['Arrow keys (title bar focused)', 'Move the widget by one grid cell (Alt: 1 pixel)'],
  ['Shift+Arrows (title bar focused)', 'Resize the widget by one grid cell'],
  ['Enter / M / Delete (title bar focused)', 'Maximize / minimize / close the widget'],
  ['Alt or Shift while dragging', 'Move or resize without snapping to the grid'],
  ['1 .. 9', 'Load the preset Scope, Analysis, Bus, History, Trend, Signal, Compact, Panel, Media'],
  ['Ctrl+Z', 'Go back to the layout before the last preset'],
  ['Space', 'RUN / STOP (control enabled)'],
  ['S', 'SINGLE (control enabled)'],
  ['G', 'Snap to the grid on / off'],
  ['T', 'Dark / light theme'],
  ['Scope view: wheel / Shift+wheel / drag', 'Zoom time / zoom voltage / pan; double click or 0 resets, F fits the voltage'],
  ['?', 'This list'],
];

export function initWorkbench({ hub, root, bar, toast }) {
  const ws = new Workspace(root, REGISTRY, hub);
  const prefs = { theme: null, scale: 1, snap: true, showGrid: true, interval: 500, ...store.get(KEY_PREFS, {}) };
  const savePrefs = () => store.set(KEY_PREFS, prefs);

  function applyTheme() {
    const t = prefs.theme || (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
    document.documentElement.dataset.theme = t;
    for (const w of ws.wins) w.inst.refresh?.();
    return t;
  }
  function setTheme(t) { prefs.theme = t; savePrefs(); applyTheme(); }
  const toggleTheme = () => setTheme(document.documentElement.dataset.theme === 'light' ? 'dark' : 'light');
  function setScale(s) {
    prefs.scale = Math.max(SCALES[0], Math.min(SCALES[SCALES.length - 1], s)); savePrefs();
    document.documentElement.style.setProperty('--ui', String(prefs.scale));
    ws.fitToBounds(); for (const w of ws.wins) w.inst.refresh?.();
  }
  const stepScale = (d) => { const i = SCALES.findIndex((v) => Math.abs(v - prefs.scale) < 0.01); setScale(SCALES[Math.max(0, Math.min(SCALES.length - 1, (i < 0 ? 1 : i) + d))]); };

  const savedLayouts = () => { const o = store.get(KEY_LAYOUTS, {}); return o && typeof o === 'object' && !Array.isArray(o) ? o : {}; };
  let undoLayout = null;                                   // the layout before the last preset or import, for Ctrl+Z
  function applyPreset(key, quiet = false) {
    if (ws.wins.length) undoLayout = ws.toLayout('Before');
    ws.load(presetLayout(key, ws.bounds, ws.grid)); gridSel.value = String(ws.grid);
    ws.refit = () => ws.setRects(presetLayout(key, ws.bounds, ws.grid));   // an untouched preset follows the window size
    if (!quiet) toast(`Preset "${PRESETS[key].label}" loaded (Ctrl+Z undoes).`);
  }
  function saveAs(name) {
    name = name.trim().slice(0, 60);
    if (!name) { toast('Enter a name for the layout.', 'bad'); return false; }
    const all = savedLayouts(); all[name] = ws.toLayout(name);
    if (!store.set(KEY_LAYOUTS, all)) { toast('The browser did not allow saving (storage blocked). Use Export.', 'bad'); return false; }
    toast(`Layout "${name}" saved.`); return true;
  }
  function loadSaved(name) {
    const all = savedLayouts(), r = ws.loadChecked(all[name]);
    toast(r.ok ? `Layout "${name}" loaded.` : `Layout "${name}" is damaged: ${r.problems[0]}`, r.ok ? '' : 'bad'); gridSel.value = String(ws.grid);
  }
  function deleteSaved(name) { const all = savedLayouts(); delete all[name]; store.set(KEY_LAYOUTS, all); }
  function exportLayout() { const l = ws.toLayout(nameIn.value.trim() || 'My layout'); downloadBlob(`opentrace-layout-${(l.name || 'layout').replace(/[^A-Za-z0-9_-]+/g, '_')}.json`, JSON.stringify(l, null, 2) + '\n'); }
  async function importFile(file) {
    try {
      if (ws.wins.length) undoLayout = ws.toLayout('Before');
      const r = ws.loadChecked(await file.text());
      if (!r.ok) toast(`This file is not a usable layout: ${r.problems[0]}`, 'bad');
      else { gridSel.value = String(ws.grid); toast(`Layout "${r.layout.name}" imported${r.problems.length ? ` (${r.problems.length} note(s): ${r.problems[0]})` : ''}.`, r.problems.length ? 'warn' : ''); }
    } catch (e) { toast(`Import failed: ${e.message || e}`, 'bad'); }
  }

  const ADD_GROUPS = [['Scope and control', ['scope', 'control', 'vertical', 'horizontal', 'frontpanel', 'measure', 'cursors', 'status']], ['Analysis', ['spectrum', 'histogram', 'trend', 'events', 'xy', 'eye', 'mathch', 'history']], ['Bus', ['busdec']], ['Media', ['audio', 'demod', 'video']], ['Session', ['session', 'setups', 'ai', 'pairing']]];
  const addMenu = el('div', { class: 'menu add-menu', hidden: true, role: 'dialog', attrs: { 'aria-label': 'Add a widget' } });
  const addBtn = button('Add widget \u25be', () => { addMenu.hidden = !addMenu.hidden; if (!addMenu.hidden) fillAdd(); }, { class: 'primary', title: 'Add a widget at the first free place; any number of each kind', attrs: { 'aria-haspopup': 'true' } });
  function fillAdd() {
    addMenu.replaceChildren(...ADD_GROUPS.flatMap(([title, types]) => [el('h4', { textContent: title }),
      el('div', { class: 'menu-list' }, ...types.filter((t) => REGISTRY[t]).map((t) => el('button', { type: 'button', class: 'mi', title: `Add a ${REGISTRY[t].label} widget`, on: { click: () => { const w = ws.add(t); if (!w) toast('Too many widgets.', 'bad'); addMenu.hidden = true; } } }, el('span', { textContent: REGISTRY[t].label }))))]));
  }
  const widgetBar = el('div', { class: 'bar-group', attrs: { role: 'group', 'aria-label': 'Add a widget' } }, addBtn, addMenu);
  const gridSel = select(GRIDS.map((g) => [g, `${g} px`]), ws.grid, (v) => ws.setGrid(+v), { title: 'Grid cell size', attrs: { 'aria-label': 'Grid cell size' } });
  const snapTog = toggle('Snap', prefs.snap, (v) => { prefs.snap = v; savePrefs(); ws.setSnap(v); }, { title: 'Snap to the grid (hold Alt or Shift while dragging to move freely) [G]' });
  const showTog = toggle('Grid', prefs.showGrid, (v) => { prefs.showGrid = v; savePrefs(); ws.setShowGrid(v); }, { title: 'Show the grid dots' });
  const liveTog = toggle('Live', false, (v) => { if (v) hub.start(); else hub.pause(); }, { title: 'Continuous acquisition' });
  const rateSel = select([[100, 'fast'], [250, '4 / s'], [500, '2 / s'], [1000, '1 / s'], [2000, '0.5 / s']], prefs.interval, (v) => { prefs.interval = +v; savePrefs(); hub.setInterval(+v); }, { title: 'Refresh rate of the live view' });
  const onceBtn = button('Capture', () => hub.cycle(), { title: 'Fetch one record now' });
  const nameIn = el('input', { type: 'text', placeholder: 'Layout name', maxLength: 60, class: 'name-in', autocomplete: 'off', 'aria-label': 'Layout name' });
  const menu = el('div', { class: 'menu', hidden: true, role: 'dialog', attrs: { 'aria-label': 'Layouts' } });
  const menuBtn = button('Layouts ▾', () => { menu.hidden = !menu.hidden; if (!menu.hidden) { fillMenu(); } }, { title: 'Presets, saved layouts, export and import', attrs: { 'aria-haspopup': 'true' } });
  const importIn = el('input', { type: 'file', accept: '.json,application/json', hidden: true });
  importIn.addEventListener('change', () => { if (importIn.files[0]) importFile(importIn.files[0]); importIn.value = ''; menu.hidden = true; });

  function fillMenu() {
    const all = savedLayouts(), names = Object.keys(all).sort();
    menu.replaceChildren(
      el('h4', { textContent: 'Presets' }),
      el('div', { class: 'menu-list' }, ...Object.entries(PRESETS).map(([k, p], i) => el('button', { type: 'button', class: 'mi', title: p.info, on: { click: () => { applyPreset(k); menu.hidden = true; } } }, el('span', { textContent: p.label }), el('kbd', { textContent: String(i + 1) })))),
      el('h4', { textContent: 'Saved layouts' }),
      el('div', { class: 'menu-list' }, ...(names.length ? names.map((n) => el('div', { class: 'mi-row' },
        el('button', { type: 'button', class: 'mi', on: { click: () => { loadSaved(n); menu.hidden = true; } } }, el('span', { textContent: n }), el('small', { class: 'muted', textContent: `${all[n].widgets ? all[n].widgets.length : 0} widgets` })),
        el('button', { type: 'button', class: 'mx', title: `Delete "${n}"`, 'aria-label': `Delete ${n}`, textContent: '×', on: { click: () => { deleteSaved(n); fillMenu(); } } }))) : [el('div', { class: 'muted', textContent: 'None yet.' })])),
      el('h4', { textContent: 'Current layout' }),
      el('div', { class: 'menu-save' }, nameIn, button('Save', () => { if (saveAs(nameIn.value)) fillMenu(); }, { class: 'primary' })),
      el('div', { class: 'menu-actions' }, button('Export (.json)', () => { exportLayout(); }), button('Import ...', () => importIn.click()), button('Snap all to grid', () => { ws.snapAll(); menu.hidden = true; }), button('Remove all', () => { ws.clear(); menu.hidden = true; })));
    nameIn.focus();
  }
  document.addEventListener('pointerdown', (e) => { if (!menu.hidden && !menu.contains(e.target) && e.target !== menuBtn) menu.hidden = true; if (!addMenu.hidden && !addMenu.contains(e.target) && e.target !== addBtn) addMenu.hidden = true; });

  const help = el('div', { class: 'help-pop', hidden: true, role: 'dialog', attrs: { 'aria-label': 'Keyboard shortcuts' } },
    el('h3', { textContent: 'Keyboard and mouse' }), el('dl', {}, ...SHORTCUTS.flatMap(([k, d]) => [el('dt', {}, el('kbd', { textContent: k })), el('dd', { textContent: d })])),
    el('p', { class: 'muted', textContent: 'Windows: drag the title bar to move, drag the edges and corners to resize, double click the title bar to maximize.' }), button('Close', () => { help.hidden = true; }));
  const helpBtn = button('?', () => { help.hidden = !help.hidden; }, { class: 'sq', title: 'Keyboard shortcuts [?]', attrs: { 'aria-label': 'Keyboard shortcuts' } });

  const expMenu = el('div', { class: 'menu exp-bar-menu', hidden: true, role: 'dialog', attrs: { 'aria-label': 'Export' } });
  const expBtn = button('Export \u25be', () => { expMenu.hidden = !expMenu.hidden; if (!expMenu.hidden) fillExport(); }, { title: 'Pictures, data and the report page', attrs: { 'aria-haspopup': 'true' } });
  const guardFrame = () => { if (!hub.frame) { toast('There is no record yet.', 'bad'); return null; } return hub.frame; };
  const run = (fn) => async () => { try { await fn(); } catch (e) { toast(`Export failed: ${e.message || e}`, 'bad'); } };
  function fillExport() {
    const wavCh = select([[0, 'CH1'], [1, 'CH2'], ['both', 'CH1 + CH2 (stereo)']], 0, () => {}, { attrs: { 'aria-label': 'WAV channel' } });
    const wavRate = select(X.AUDIO_RATES.map((r) => [r, `${r / 1000} kHz`]), 48000, () => {}, { attrs: { 'aria-label': 'WAV sample rate' } });
    const wavMode = select([['real', 'real frequencies'], ['stretch', 'slowed down (as is)']], 'real', () => {}, { title: 'real: the signal keeps its frequencies (use for signals in the audio range, needs a record sample rate of at least the WAV rate); slowed down: the samples are played at the WAV rate as they are' });
    const notes = el('textarea', { rows: 2, placeholder: 'Notes for the report (optional)', class: 'exp-notes', maxLength: 2000, attrs: { 'aria-label': 'Report notes' } });
    expMenu.replaceChildren(
      el('h4', { textContent: 'Pictures' }),
      el('div', { class: 'menu-actions' }, button('Workspace PNG', run(() => X.exportWorkspacePng(ws))), button('Workspace SVG', run(() => X.exportWorkspaceSvg(ws)))),
      el('p', { class: 'muted exp-note', textContent: 'Each window also has its own export button in the title bar.' }),
      el('h4', { textContent: 'Shown record' }),
      el('div', { class: 'menu-actions' },
        button('CSV of the samples', run(() => { const f = guardFrame(); if (f) X.downloadData(`opentrace-samples-${X.dateStamp()}.csv`, X.samplesCsv(f), 'text/csv'); })),
        button('JSON with samples', run(() => { const f = guardFrame(); if (f) X.downloadData(`opentrace-record-${X.dateStamp()}.json`, `${JSON.stringify(X.frameJson(f, { samples: true }))}\n`, 'application/json'); }))),
      el('h4', { textContent: 'WAV (audio range)' }),
      el('div', { class: 'menu-actions' }, wavCh, wavRate, wavMode, button('Save WAV', run(() => { const f = guardFrame(); if (f) X.downloadData(`opentrace-${wavCh.value === 'both' ? 'ch12' : `ch${+wavCh.value + 1}`}-${X.dateStamp()}.wav`, X.wavBytes(f, { ch: wavCh.value === 'both' ? 'both' : +wavCh.value, rate: +wavRate.value, mode: wavMode.value }), 'audio/wav'); }))),
      el('h4', { textContent: 'Report page' }),
      notes,
      el('div', { class: 'menu-actions' }, button('Save report (.html)', run(async () => {
        toast('Making the report ...');
        const shots = await X.widgetShots(ws), html = X.reportHtml({ frame: hub.frame, shots, notes: notes.value, device: hub.connected ? (hub.sim ? 'simulator' : hub.deviceName || 'scope') : 'no scope' });
        X.downloadData(`opentrace-report-${X.dateStamp()}.html`, html, 'text/html'); toast('Report saved.');
      }))));
  }
  document.addEventListener('pointerdown', (e) => { if (!expMenu.hidden && !expMenu.contains(e.target) && e.target !== expBtn) expMenu.hidden = true; });

  bar.replaceChildren(widgetBar,
    el('div', { class: 'bar-group' }, el('span', { class: 'bar-label', textContent: 'Layout' }), menuBtn, menu, importIn),
    el('div', { class: 'bar-group' }, el('span', { class: 'bar-label', textContent: 'Grid' }), gridSel, snapTog, showTog),
    el('div', { class: 'bar-group' }, el('span', { class: 'bar-label', textContent: 'Export' }), expBtn, expMenu),
    el('div', { class: 'bar-group bar-right' }, liveTog, rateSel, onceBtn, helpBtn));
  root.parentElement.append(help);

  hub.on('live', (v) => liveTog.classList.toggle('on', v));
  hub.on('conn', (c) => { liveTog.disabled = onceBtn.disabled = !c.connected; });
  liveTog.disabled = onceBtn.disabled = true;
  hub.setInterval(prefs.interval);

  document.addEventListener('keydown', (e) => {
    const t = e.target, typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
    if (!root.offsetParent) return;                    // workspace tab not shown
    if ((e.ctrlKey || e.metaKey) && (e.key === 'z' || e.key === 'Z') && !typing && undoLayout) { e.preventDefault(); const l = undoLayout; undoLayout = null; ws.load(l); gridSel.value = String(ws.grid); toast('Layout restored.'); return; }
    if (e.defaultPrevented || e.ctrlKey || e.metaKey) return;
    if (e.key === 'F6') { e.preventDefault(); ws.focusNext(e.shiftKey ? -1 : 1); return; }
    if (e.key === 'Escape') { menu.hidden = true; addMenu.hidden = true; expMenu.hidden = true; help.hidden = true; X.closeExportMenu(); return; }
    if (typing || e.altKey) return;
    const onWinHead = t && t.classList && t.classList.contains('win-head');
    if (e.key === '?') { help.hidden = !help.hidden; e.preventDefault(); }
    else if (e.key >= '1' && e.key <= String(Math.min(9, Object.keys(PRESETS).length))) { applyPreset(Object.keys(PRESETS)[+e.key - 1]); }
    else if (e.key === 'g' || e.key === 'G') { snapTog.click(); }
    else if (e.key === 't' || e.key === 'T') { toggleTheme(); }
    else if ((e.key === ' ' || e.key === 'Spacebar') && hub.controlEnabled && !onWinHead && !(t && t.tagName === 'BUTTON')) { e.preventDefault(); hub.setMode(hub.status && hub.status.state === 0 ? 'stop' : 'run').catch(() => {}); }
    else if ((e.key === 's' || e.key === 'S') && hub.controlEnabled) { hub.setMode('single').catch(() => {}); }
    else if ((e.key === 'r' || e.key === 'R') && hub.controlEnabled) { hub.setMode('run').catch(() => {}); }
  });

  let timer = null;
  ws.onChange(() => { clearTimeout(timer); timer = setTimeout(() => store.set(KEY_LAST, ws.toLayout('Last')), 300); });
  ws.setSnap(prefs.snap); ws.setShowGrid(prefs.showGrid);
  setScale(prefs.scale); applyTheme();
  const last = store.get(KEY_LAST, null);
  let restored = false;
  if (last) { const r = ws.loadChecked(last); restored = r.ok; }
  if (!restored) applyPreset('scope', true);
  gridSel.value = String(ws.grid);
  return { ws, applyPreset, setTheme, toggleTheme, stepScale, prefs, restored };
}
