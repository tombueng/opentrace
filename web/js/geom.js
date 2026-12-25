// Geometry of the workspace: grid snapping, move, resize, clamping, free-spot search. Pure functions (no DOM), tested in tests/suite.js.
// A rect is {x, y, w, h} in pixels, relative to the workspace; bounds is {w, h}. grid = 0 means "no snapping".

export const clamp = (v, lo, hi) => (hi < lo ? lo : Math.min(hi, Math.max(lo, v)));

/** Nearest multiple of the grid cell (a cell of 0 or less leaves the value alone). */
export function snap(v, grid) { return grid > 0 ? Math.round(v / grid) * grid : v; }

/** Keeps a rect fully inside the bounds (a rect larger than the bounds sticks to the top left corner). */
export function clampRect(r, b) {
  const w = Math.min(r.w, b.w), h = Math.min(r.h, b.h);
  return { x: clamp(r.x, 0, b.w - w), y: clamp(r.y, 0, b.h - h), w, h };
}

/** Move by (dx, dy) from the start rect. o: {grid, bounds}. The top left corner snaps to the grid; the result stays inside the bounds. */
export function moveRect(start, dx, dy, o = {}) {
  const g = o.grid || 0;
  let x = snap(start.x + dx, g), y = snap(start.y + dy, g);
  const r = { x, y, w: start.w, h: start.h };
  return o.bounds ? clampRect(r, o.bounds) : r;
}

/** Resize by dragging the handle `dir` (any of n, s, e, w, ne, nw, se, sw) by (dx, dy). o: {grid, bounds, minW, minH}.
 *  The dragged edges snap to the grid; the opposite edges stay where they are; the minimum size wins over the grid. */
export function resizeRect(start, dir, dx, dy, o = {}) {
  const g = o.grid || 0, b = o.bounds;
  const minW = Math.min(o.minW ?? 120, b ? b.w : Infinity), minH = Math.min(o.minH ?? 80, b ? b.h : Infinity);
  let l = start.x, t = start.y, r = start.x + start.w, bt = start.y + start.h;
  if (dir.includes('e')) r = snap(r + dx, g);
  if (dir.includes('w')) l = snap(l + dx, g);
  if (dir.includes('s')) bt = snap(bt + dy, g);
  if (dir.includes('n')) t = snap(t + dy, g);
  if (b) { l = Math.max(0, l); t = Math.max(0, t); r = Math.min(b.w, r); bt = Math.min(b.h, bt); }
  if (r - l < minW) { if (dir.includes('w')) l = r - minW; else r = l + minW; }
  if (bt - t < minH) { if (dir.includes('n')) t = bt - minH; else bt = t + minH; }
  if (b) { if (l < 0) { r -= l; l = 0; } if (t < 0) { bt -= t; t = 0; } if (r > b.w) { l -= r - b.w; r = b.w; } if (bt > b.h) { t -= bt - b.h; bt = b.h; } }
  return { x: l, y: t, w: r - l, h: bt - t };
}

/** Snaps a whole rect to the grid (position and size), at least one cell large. */
export function snapRect(r, grid) {
  if (!(grid > 0)) return { ...r };
  const x0 = snap(r.x, grid), y0 = snap(r.y, grid);
  return { x: x0, y: y0, w: Math.max(grid, snap(r.x + r.w, grid) - x0), h: Math.max(grid, snap(r.y + r.h, grid) - y0) };
}

export const overlaps = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

/** First free place (row by row, in steps of one cell) for a rect of size w x h that overlaps none of `others`; null if there is none. */
export function findFreeSpot(others, w, h, b, grid = 16) {
  const step = grid > 0 ? grid : 16;
  for (let y = 0; y + h <= b.h; y += step) {
    for (let x = 0; x + w <= b.w; x += step) {
      const c = { x, y, w, h };
      if (!others.some((o) => overlaps(c, o))) return c;
    }
  }
  return null;
}

/** Position for a new widget: a free spot if there is one, else cascaded behind the last (offset of two cells per widget). */
export function placeNew(others, w, h, b, grid = 16) {
  const free = findFreeSpot(others, Math.min(w, b.w), Math.min(h, b.h), b, grid);
  if (free) return free;
  const off = (others.length % 8) * 2 * (grid > 0 ? grid : 16);
  return clampRect({ x: off, y: off, w, h }, b);
}

/** A rect given in units of a cols x rows grid, converted to pixels of the bounds and snapped to the pixel grid. Neighbouring units share edges exactly. */
export function unitsToRect(u, cols, rows, b, grid = 0) {
  const sx = b.w / cols, sy = b.h / rows;
  const x0 = snap(u.x * sx, grid), y0 = snap(u.y * sy, grid);
  const x1 = u.x + u.w >= cols ? b.w : Math.min(b.w, snap((u.x + u.w) * sx, grid)), y1 = u.y + u.h >= rows ? b.h : Math.min(b.h, snap((u.y + u.h) * sy, grid));   // the last unit ends flush with the bounds
  return { x: x0, y: y0, w: Math.max(grid || 1, x1 - x0), h: Math.max(grid || 1, y1 - y0) };
}
