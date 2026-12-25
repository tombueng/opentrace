// The front panel of the scope as data: every key and knob with the name the firmware uses (docs/manual/02-front-panel.md, reference.md; the index of a name
// is the key number of the link command UI_KEY, hantek.KEYS). Pure (no DOM); the widget (widgets/frontpanel.js) draws it and calls run() below.
// Every key is clickable and sent; the road only decides how:
//   'key'       the key itself through UI_KEY 0x72 (target/otd/link.c do_ui_key, menu.c / vert.c decide the effect from the current state)
//   'config'    the same effect through CONFIG 0x70 (RUN / STOP, time base, trigger level): a nicer form of the same key for this UI (relative steps,
//               a computed trigger level) that still ends up at the same device validation as the key would
//   'vertical'  the same effect through vertical.js (V/div step, position): reads back and logs the result, which a bare key press would not
// A key without a nicer form goes out as a plain UI_KEY press (AUTOSET, DEFAULT SETUP, SAVE TO USB, HELP, menu keys, V0, ...); the firmware decides the effect from its state.
import { UI_KEYS } from './protocol.js';
import { TB_MIN, TB_MAX, COUNTS_PER_DIV } from './frames.js';

/** hantek.KEYS: the index is the key number of UI_KEY. */
export const KEYS = [
  'FN-0', 'FN-1', 'FN-2', 'FN-3', 'FN-4', 'FN-5', 'FN-6', 'FN-7', 'FN-MLEFT', 'FN-MRIGHT', 'FN-MZERO',
  'MENU-SR', 'MENU-MEASURE', 'MENU-ACQUIRE', 'MENU-UTILITY', 'MENU-CURSOR', 'MENU-DISPLAY',
  'CT-AUTOSET', 'CT-SINGLESEQ', 'CT-RS', 'CT-HELP', 'CT-DS', 'CT-STU', 'VT-MATH-MENU',
  'VT-CH1-MENU', 'VT-CH1-PSUB', 'VT-CH1-PADD', 'VT-CH1-PZERO', 'VT-CH1-VBSUB', 'VT-CH1-VBADD',
  'VT-CH2-MENU', 'VT-CH2-PSUB', 'VT-CH2-PADD', 'VT-CH2-PZERO', 'VT-CH2-VBSUB', 'VT-CH2-VBADD',
  'HZ-MENU', 'HZ-PSUB', 'HZ-PADD', 'HZ-PZERO', 'HZ-TBSUB', 'HZ-TBADD',
  'TG-MENU', 'TG-PSUB', 'TG-PADD', 'TG-PZERO', 'TG-PHALF', 'TG-FORCE', 'TG-PROBECHECK',
];

// Informational notes for keys that have no nicer form than a plain press.
const WHY = {
  'CT-AUTOSET': 'AUTOSET changes several settings at once on the scope itself. For just V/div, Autorange in the Vertical widget reads back and logs the result.',
  'CT-DS': 'DEFAULT SETUP resets the scope\'s settings and needs two presses on the real panel to confirm; the same applies here.',
  'CT-STU': 'SAVE TO USB writes files to a stick at the scope.',
  'CT-HELP': 'The help page is drawn on the scope\'s own screen.',
  'FN-7': 'What FN-7 does on this model is not confirmed.',
  'TG-FORCE': 'A forced record; SINGLE or RUN / STOP give the same result through CONFIG with a read-back.',
  'TG-PROBECHECK': 'The probe compensation help opens a page on the scope.',
  'FN-MLEFT': 'V0 turns whatever menu is open on the scope at the time.',
  'FN-MRIGHT': 'V0 turns whatever menu is open on the scope at the time.',
  'FN-MZERO': 'V0 opens the knob menu on the scope.',
  'HZ-PSUB': 'Horizontal position: the waveform moves left on the scope (the window over the record, a display setting). While a stored record is shown or a History page is open it walks through the records instead. The Horizontal widget sets the position exactly.',
  'HZ-PADD': 'Horizontal position: the waveform moves right on the scope (the window over the record, a display setting). While a stored record is shown or a History page is open it walks through the records instead. The Horizontal widget sets the position exactly.',
  'HZ-PZERO': 'The press of the horizontal position knob: position 0 (the trigger point in the middle), and back to the live record when a stored record is shown.',
};
const keyNote = (name) => `${WHY[name] ? `${WHY[name]} ` : ''}Pressed through UI_KEY; the firmware decides what it does in the scope's current state.`;

/** Action descriptors. Turns carry `dir` (+1 / -1 = right / left), `ch` where it belongs to a channel. */
const ACTIONS = {
  'VT-CH1-MENU': { via: 'key', key: UI_KEYS.CH1_MENU, note: 'Opens or closes the channel page on the scope\'s screen. While it is open the software settings (probe, invert, on / off) are refused: close it again.' },
  'VT-CH2-MENU': { via: 'key', key: UI_KEYS.CH2_MENU, note: 'Opens or closes the channel page on the scope\'s screen. While it is open the software settings (probe, invert, on / off) are refused: close it again.' },
  'CT-RS': { via: 'config', what: 'toggle-run', note: 'RUN / STOP through CONFIG.' },
  'CT-SINGLESEQ': { via: 'config', what: 'single', note: 'SINGLE through CONFIG (no such key is known on this model).' },
  'HZ-TBSUB': { via: 'config', what: 'tb', dir: -1, note: 'One time base step faster (CONFIG).' },
  'HZ-TBADD': { via: 'config', what: 'tb', dir: +1, note: 'One time base step slower (CONFIG).' },
  'TG-PSUB': { via: 'config', what: 'level', dir: -1, note: 'Trigger level -2 counts (CONFIG).' },
  'TG-PADD': { via: 'config', what: 'level', dir: +1, note: 'Trigger level +2 counts (CONFIG).' },
  'TG-PZERO': { via: 'config', what: 'level-zero', note: 'Trigger level 0 (CONFIG).' },
  'TG-PHALF': { via: 'config', what: 'level-half', note: 'Trigger level to the middle of CH1 (CONFIG, computed from the record on screen).' },
};
for (const ch of [1, 2]) {
  Object.assign(ACTIONS, {
    [`VT-CH${ch}-VBSUB`]: { via: 'vertical', what: 'range', ch, dir: -1, note: 'One range more sensitive (gated writer, one step like the knob).' },
    [`VT-CH${ch}-VBADD`]: { via: 'vertical', what: 'range', ch, dir: +1, note: 'One range larger (gated writer, one step like the knob).' },
    [`VT-CH${ch}-PSUB`]: { via: 'vertical', what: 'position', ch, dir: -1, note: 'Position down by one detent, 4 counts (gated writer).' },
    [`VT-CH${ch}-PADD`]: { via: 'vertical', what: 'position', ch, dir: +1, note: 'Position up by one detent, 4 counts (gated writer).' },
    [`VT-CH${ch}-PZERO`]: { via: 'vertical', what: 'position-zero', ch, note: 'Position 0 (gated writer).' },
  });
}

/** Every key of the panel with its road: {name, index, via: 'key' | 'config' | 'vertical', note}. All 49 names; a key without a nicer form is a plain UI_KEY press (key = its own index). */
export const PANEL_KEYS = KEYS.map((name, index) => ({ name, index, ...(ACTIONS[name] || { via: 'key', key: index, note: keyNote(name) }) }));
export const PANEL_KEY = Object.fromEntries(PANEL_KEYS.map((k) => [k.name, k]));
/** Every name of the panel (all of KEYS). */
export const POSITIVE_LIST = PANEL_KEYS.map((k) => k.name);
/** The names that go out as UI_KEY frames (as opposed to 'config' or 'vertical'). */
export const UI_KEY_NAMES = PANEL_KEYS.filter((k) => k.via === 'key').map((k) => k.name);
/** Every key is sendable (kept for callers that check before drawing a key). */
export const keyAllowed = (name) => !!PANEL_KEY[name];

/** The knobs: the wheel of the mouse turns them. left / right name the keys of a turn; `press` the key of a click on the knob (if any). */
export const KNOBS = [
  { id: 'ch1-vb', label: 'VOLTS/DIV', ch: 1, left: 'VT-CH1-VBSUB', right: 'VT-CH1-VBADD', press: null },
  { id: 'ch1-pos', label: 'POSITION', ch: 1, left: 'VT-CH1-PSUB', right: 'VT-CH1-PADD', press: 'VT-CH1-PZERO' },
  { id: 'ch2-vb', label: 'VOLTS/DIV', ch: 2, left: 'VT-CH2-VBSUB', right: 'VT-CH2-VBADD', press: null },
  { id: 'ch2-pos', label: 'POSITION', ch: 2, left: 'VT-CH2-PSUB', right: 'VT-CH2-PADD', press: 'VT-CH2-PZERO' },
  { id: 'hz-tb', label: 'TIME/DIV', left: 'HZ-TBSUB', right: 'HZ-TBADD', press: null },
  { id: 'hz-pos', label: 'H POSITION', left: 'HZ-PSUB', right: 'HZ-PADD', press: 'HZ-PZERO' },
  { id: 'tg-level', label: 'LEVEL', left: 'TG-PSUB', right: 'TG-PADD', press: 'TG-PZERO' },
  { id: 'v0', label: 'V0', left: 'FN-MLEFT', right: 'FN-MRIGHT', press: 'FN-MZERO' },
];

const POS_DETENT = 4, LEVEL_STEP = 2;          // counts per detent of the position knob; counts per step of the level knob (docs/manual/02-front-panel.md)

/** The LEDs the panel has (register 0x41) and what the web app can say about each from STATUS. These are derived, not read: the scope does not report the
 *  LED register, so a lit LED here means "the state it stands for", which is what the LED shows when otd drives it. */
export const LEDS = [
  { id: 'ch1', label: 'CH1', mask: 0x10, color: 'c1' }, { id: 'ch2', label: 'CH2', mask: 0x40, color: 'c2' }, { id: 'math', label: 'MATH', mask: 0x20 },
  { id: 'run', label: 'RUN', mask: 0x04 }, { id: 'stop', label: 'STOP', mask: 0x08 }, { id: 'v0', label: 'V0', mask: 0x01 },
];
/** LED states (true / false) from STATUS; null for an LED the status cannot tell (AUTOSET level). */
export function ledStates(st) {
  if (!st) return {};
  const on = (v, k) => !!(v && v[k] && v[k].on);
  return { ch1: on(st.vert, 0), ch2: on(st.vert, 1), math: !!st.math_on, run: st.state === 0, stop: st.state === 1, v0: st.menu_page !== undefined && st.menu_page !== -1 };
}

const clampInt = (v, a, b) => Math.max(a, Math.min(b, Math.round(v)));

/** Presses a key (or turns a knob `steps` detents with dir +1 / -1 for knob keys): the road this key has (see PANEL_KEY), nothing more.
 *  `hub` is the data hub (control enabled is checked there); resolves to {ok, text} or throws what the road throws (VerticalError ...). */
export async function runKey(hub, name, { steps = 1 } = {}) {
  const k = PANEL_KEY[name];
  if (!k) throw new Error(`unknown key ${name}`);
  if (!hub.controlEnabled) return { ok: false, text: 'Control is not enabled. Tick "Enable control" first.' };
  const st = hub.status;
  if (k.via === 'key') {
    const code = await hub.pressKey(k.key);
    return { ok: code === 0, text: code === 0 ? `${name} pressed.` : `The scope refused ${name} (code ${code}).` };
  }
  if (k.via === 'vertical') {
    const n = Math.max(1, Math.abs(steps));
    const cur = hub.vstate && hub.vstate.channels[k.ch - 1];
    if (!cur) return { ok: false, text: 'The vertical state is not known yet.' };
    if (k.what === 'range') {                                   // one detent = one step; several detents at once = one change to the range that many steps away
      if (n === 1) await hub.verticalStep(k.ch, k.dir); else await hub.verticalSet(k.ch, { range: clampInt(cur.rangeIndex + k.dir * n, 0, 10) });
      return { ok: true, text: `CH${k.ch} V/div ${k.dir > 0 ? 'larger' : 'more sensitive'}.` };
    }
    const target = k.what === 'position-zero' ? 0 : cur.positionCounts + k.dir * POS_DETENT * n;
    const lim = Math.min(100, cur.positionLimit);
    await hub.verticalSet(k.ch, { positionCounts: clampInt(target, -lim, lim) });
    return { ok: true, text: `CH${k.ch} position ${(clampInt(target, -lim, lim) / COUNTS_PER_DIV).toFixed(2)} div.` };
  }
  // config
  if (!st) return { ok: false, text: 'No status from the scope yet.' };
  let fields;
  if (k.what === 'toggle-run') fields = { mode: st.state === 0 ? 1 : 0 };
  else if (k.what === 'single') fields = { mode: 2 };
  else if (k.what === 'tb') fields = { tb: clampInt(st.timebase + k.dir * Math.max(1, Math.abs(steps)), TB_MIN, TB_MAX) };
  else if (k.what === 'level') fields = { level: clampInt(st.level + k.dir * LEVEL_STEP * Math.max(1, Math.abs(steps)), -127, 127) };
  else if (k.what === 'level-zero') fields = { level: 0 };
  else if (k.what === 'level-half') {
    const f = hub.frame, c = f && f.ch[0].counts;
    if (!c) return { ok: false, text: 'No record on the screen to take the middle of.' };
    let mn = 127, mx = -128; for (let i = 0; i < c.length; i++) { if (c[i] < mn) mn = c[i]; if (c[i] > mx) mx = c[i]; }
    fields = { level: clampInt((mn + mx) / 2, -127, 127) };
  } else return { ok: false, text: 'No road for this key.' };
  const r = await hub.configure(fields);
  return { ok: r.ok, text: r.ok ? `${name}: done.` : 'The scope refused this value.' };
}

/** A wheel (or arrow) turn of a knob by `dir` (+1 right, -1 left): the key of that side. */
export const knobKey = (knob, dir) => (dir > 0 ? knob.right : knob.left);
