// Layout model of the workspace: serialization, validation of imported JSON, presets. Pure functions (no DOM).
// A layout is {format, name, grid, widgets: [{id, type, x, y, w, h, mode, state}]}; the order of the widgets is the stacking order (last = front).

import { unitsToRect, clampRect } from './geom.js';

export const LAYOUT_FORMAT = 'opentrace-layout/1';
export const MAX_WIDGETS = 40;
export const GRIDS = [8, 12, 16, 24, 32, 48, 64];
const MAX_STATE_BYTES = 20000;

const num = (v, d) => (typeof v === 'number' && Number.isFinite(v) ? v : d);
const cleanName = (s, d = 'Layout') => (typeof s === 'string' && s.trim() ? s.trim().slice(0, 60) : d);

/** Plain data of a widget state: JSON round trip drops functions, undefined and cycles (a cycle throws and gives {}). */
export function cleanState(s) {
  if (s === null || typeof s !== 'object') return {};
  try {
    const t = JSON.stringify(s);
    if (t.length > MAX_STATE_BYTES) return {};
    const o = JSON.parse(t);
    return o && typeof o === 'object' && !Array.isArray(o) ? o : {};
  } catch (_) { return {}; }
}

export function serializeLayout({ name, grid, widgets }) {
  return {
    format: LAYOUT_FORMAT, name: cleanName(name), grid: GRIDS.includes(grid) ? grid : 16,
    widgets: widgets.map((w) => ({ id: String(w.id), type: w.type, x: Math.round(w.x), y: Math.round(w.y), w: Math.round(w.w), h: Math.round(w.h), mode: w.mode === 'min' || w.mode === 'max' ? w.mode : 'normal', state: cleanState(w.state) })),
  };
}

/** Checks an imported layout (object or JSON text). Unknown widget types and broken entries are dropped and reported; the result is always usable.
 *  Returns {ok, layout, problems}; ok is false only if nothing usable is left or the format is wrong. */
export function parseLayout(input, types, bounds) {
  const problems = [];
  let obj = input;
  if (typeof input === 'string') { try { obj = JSON.parse(input); } catch (e) { return { ok: false, layout: null, problems: [`not valid JSON: ${e.message}`] }; } }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return { ok: false, layout: null, problems: ['not a layout object'] };
  if (typeof obj.format !== 'string' || !obj.format.startsWith('opentrace-layout/')) return { ok: false, layout: null, problems: ['not an OpenTrace layout (format field missing)'] };
  if (obj.format !== LAYOUT_FORMAT) problems.push(`layout format ${obj.format} is newer than ${LAYOUT_FORMAT}; read as far as possible`);
  if (!Array.isArray(obj.widgets)) return { ok: false, layout: null, problems: ['no widgets list'] };
  const seen = new Set(), widgets = [];
  for (const [i, w] of obj.widgets.entries()) {
    if (widgets.length >= MAX_WIDGETS) { problems.push(`more than ${MAX_WIDGETS} widgets, rest ignored`); break; }
    if (!w || typeof w !== 'object') { problems.push(`widget ${i}: not an object`); continue; }
    if (!types.includes(w.type)) { problems.push(`widget ${i}: unknown type ${JSON.stringify(String(w.type).slice(0, 30))}`); continue; }
    let id = typeof w.id === 'string' && /^[A-Za-z0-9_-]{1,24}$/.test(w.id) ? w.id : `${w.type}-${i + 1}`;
    while (seen.has(id)) id += 'x';
    seen.add(id);
    let r = { x: num(w.x, 0), y: num(w.y, 0), w: Math.max(80, num(w.w, 320)), h: Math.max(48, num(w.h, 240)) };
    if (bounds && bounds.w > 0 && bounds.h > 0) r = clampRect(r, bounds);
    widgets.push({ id, type: w.type, ...r, mode: w.mode === 'min' || w.mode === 'max' ? w.mode : 'normal', state: cleanState(w.state) });
  }
  if (!widgets.length) return { ok: false, layout: null, problems: [...problems, 'no usable widget in the layout'] };
  return { ok: true, layout: { format: LAYOUT_FORMAT, name: cleanName(obj.name, 'Imported'), grid: GRIDS.includes(obj.grid) ? obj.grid : 16, widgets }, problems };
}

export const PRESET_COLS = 24, PRESET_ROWS = 14;

export const PRESETS = {
  scope: { label: 'Scope', info: 'Large scope view with controls and measurements, like the device', items: [
    { type: 'scope', x: 0, y: 0, w: 17, h: 9 }, { type: 'control', x: 17, y: 0, w: 7, h: 9 },
    { type: 'measure', x: 0, y: 9, w: 12, h: 5 }, { type: 'cursors', x: 12, y: 9, w: 6, h: 5 }, { type: 'status', x: 18, y: 9, w: 6, h: 5 } ] },
  analysis: { label: 'Analysis', info: 'Scope, spectrum and XY on top; measurements, histogram, trend and math channel below', items: [
    { type: 'scope', x: 0, y: 0, w: 10, h: 7 }, { type: 'spectrum', x: 10, y: 0, w: 9, h: 7, state: { view: 'both' } }, { type: 'xy', x: 19, y: 0, w: 5, h: 7 },
    { type: 'measure', x: 0, y: 7, w: 7, h: 7 }, { type: 'histogram', x: 7, y: 7, w: 5, h: 7 }, { type: 'trend', x: 12, y: 7, w: 6, h: 7 }, { type: 'mathch', x: 18, y: 7, w: 6, h: 7 } ] },
  bus: { label: 'Bus', info: 'Scope view of both channels, the bus decoder with timeline, packet table and the view that fits the bus, event table and link log', items: [
    { type: 'scope', x: 0, y: 0, w: 24, h: 4 }, { type: 'busdec', x: 0, y: 4, w: 17, h: 10 },
    { type: 'events', x: 17, y: 4, w: 7, h: 5 }, { type: 'status', x: 17, y: 9, w: 7, h: 5 } ] },
  history: { label: 'History', info: 'The stored records as a film strip with search, the scope view that shows the chosen record, events and measurements', items: [
    { type: 'history', x: 0, y: 0, w: 15, h: 8 }, { type: 'scope', x: 15, y: 0, w: 9, h: 8 },
    { type: 'events', x: 0, y: 8, w: 9, h: 6 }, { type: 'measure', x: 9, y: 8, w: 9, h: 6 }, { type: 'status', x: 18, y: 8, w: 6, h: 6 } ] },
  trend: { label: 'Trend', info: 'A long-term log of measurements with limits, plus scope, measurement cards and the record / replay widget', items: [
    { type: 'trend', x: 0, y: 0, w: 16, h: 8, state: { hi: '4.5', lo: '3.7' } }, { type: 'scope', x: 16, y: 0, w: 8, h: 8 },
    { type: 'trend', x: 0, y: 8, w: 8, h: 6, state: { q: 'vpp', ch: 1 } }, { type: 'measure', x: 8, y: 8, w: 8, h: 6 }, { type: 'session', x: 16, y: 8, w: 8, h: 6 } ] },
  signal: { label: 'Signal', info: 'Spectrum with waterfall, XY, eye diagram and the math channel next to the scope view', items: [
    { type: 'scope', x: 0, y: 0, w: 12, h: 8 }, { type: 'spectrum', x: 12, y: 0, w: 12, h: 8, state: { view: 'both' } },
    { type: 'xy', x: 0, y: 8, w: 6, h: 6 }, { type: 'eye', x: 6, y: 8, w: 8, h: 6 }, { type: 'mathch', x: 14, y: 8, w: 10, h: 6 } ] },
  compact: { label: 'Compact', info: 'Few large widgets for a small window or a tablet', items: [
    { type: 'scope', x: 0, y: 0, w: 24, h: 8 }, { type: 'control', x: 0, y: 8, w: 11, h: 6 }, { type: 'measure', x: 11, y: 8, w: 13, h: 6 } ] },
  panel: { label: 'Panel', info: 'Scope view, the Vertical widget (V/div, coupling, position, relay quota) and the clickable front panel; the link log shows every change', items: [
    { type: 'scope', x: 0, y: 0, w: 14, h: 7 }, { type: 'vertical', x: 14, y: 0, w: 10, h: 14 },
    { type: 'frontpanel', x: 0, y: 7, w: 9, h: 7 }, { type: 'status', x: 9, y: 7, w: 5, h: 7 } ] },
  media: { label: 'Media', info: 'Scope view, Demodulator (AM / FM / PM), Audio (Web Audio, started by a click) and Video (PAL / NTSC line view and slow scan); records, not a gapless stream', items: [
    { type: 'scope', x: 0, y: 0, w: 9, h: 7 }, { type: 'demod', x: 9, y: 0, w: 15, h: 7 },
    { type: 'audio', x: 0, y: 7, w: 11, h: 7 }, { type: 'video', x: 11, y: 7, w: 13, h: 7 } ] },
};

/** Layout for a preset on a workspace of the given size (snapped to the pixel grid; neighbouring widgets share their edges). */
export function presetLayout(key, bounds, grid = 16) {
  const p = PRESETS[key];
  if (!p) throw new Error(`unknown preset ${key}`);
  const count = {};
  return serializeLayout({ name: p.label, grid, widgets: p.items.map((it) => {
    count[it.type] = (count[it.type] || 0) + 1;
    return { id: `${it.type}-${count[it.type]}`, type: it.type, ...unitsToRect(it, PRESET_COLS, PRESET_ROWS, bounds, grid), mode: 'normal', state: it.state || {} };
  }) });
}
