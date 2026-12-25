// Screenshot layouts of the media widgets: ?mshot=audio | demod | video_line | video_scan puts the widgets of that picture on a larger area (tests/shots.sh).
// Does nothing without the parameter. Runs once per page, after the preset has been built.
import { serializeLayout, PRESET_COLS, PRESET_ROWS } from '../layout.js';
import { unitsToRect } from '../geom.js';

const LAYOUTS = {
  audio: [{ type: 'scope', x: 0, y: 0, w: 8, h: 5 }, { type: 'demod', x: 8, y: 0, w: 16, h: 5 }, { type: 'audio', x: 0, y: 5, w: 24, h: 9 }],
  demod: [{ type: 'demod', x: 0, y: 0, w: 24, h: 9 }, { type: 'scope', x: 0, y: 9, w: 12, h: 5 }, { type: 'audio', x: 12, y: 9, w: 12, h: 5 }],
  video_line: [{ type: 'video', x: 0, y: 0, w: 16, h: 14 }, { type: 'scope', x: 16, y: 0, w: 8, h: 7 }, { type: 'measure', x: 16, y: 7, w: 8, h: 7 }],
  video_scan: [{ type: 'video', x: 0, y: 0, w: 15, h: 14 }, { type: 'scope', x: 15, y: 0, w: 9, h: 7 }, { type: 'control', x: 15, y: 7, w: 9, h: 7 }],
};
let done = false;
export function shotLayout(ctx) {
  if (done || typeof location === 'undefined') return;
  const name = new URLSearchParams(location.search).get('mshot');
  if (!name || !LAYOUTS[name]) return;
  done = true;
  setTimeout(() => {
    const ws = ctx.workspace, b = ws.bounds, g = ws.grid, count = {};
    ws.load(serializeLayout({ name: `Media ${name}`, grid: g, widgets: LAYOUTS[name].map((it) => { count[it.type] = (count[it.type] || 0) + 1; return { id: `${it.type}-${count[it.type]}`, type: it.type, ...unitsToRect(it, PRESET_COLS, PRESET_ROWS, b, g), mode: 'normal', state: {} }; }) }));
  }, 150);
}
