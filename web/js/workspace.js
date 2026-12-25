// Widget window manager: free positioning on a grid, resize by the edges and corners, overlap, minimize / maximize / close, focus and stacking,
// keyboard control, layout save / load. No dependencies; the geometry lives in geom.js and the layout format in layout.js (both unit tested).
import { moveRect, resizeRect, clampRect, snapRect, placeNew, unitsToRect } from './geom.js';
import { serializeLayout, parseLayout, cleanState, PRESET_COLS, PRESET_ROWS, MAX_WIDGETS } from './layout.js';
import { el } from './ui.js';
import { openWindowExportMenu } from './export.js';

const DIRS = ['n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw'];

export class Workspace {
  /** root: the positioned container; registry: {type: {label, units: {w, h}, minW, minH, create(ctx) -> instance}}; hub: passed on to the widgets. */
  constructor(root, registry, hub) {
    this.root = root; this.registry = registry; this.hub = hub;
    this.grid = 16; this.snap = true; this.showGrid = true;
    this.wins = [];                  // stacking order, last = front
    this.focused = null;
    this.listeners = new Set();
    this.counter = 0;
    this.refit = null;               // function that recomputes the geometry of an untouched preset; any manual change clears it
    this.lastFit = { w: 0, h: 0 };
    root.classList.add('ws');
    root.addEventListener('pointerdown', (e) => { if (e.target === root) this.focus(null); });
    new ResizeObserver(() => this.fitToBounds()).observe(root);
    this.applyGridStyle();
  }

  onChange(fn) { this.listeners.add(fn); }
  changed() { for (const f of this.listeners) f(); }
  get bounds() { return { w: this.root.clientWidth, h: this.root.clientHeight }; }
  get types() { return Object.keys(this.registry); }
  get(id) { return this.wins.find((w) => w.id === id) || null; }

  applyGridStyle() { this.root.style.setProperty('--grid', `${this.grid}px`); this.root.classList.toggle('show-grid', this.showGrid); }
  setGrid(g) { this.grid = g; this.applyGridStyle(); if (this.refit) this.refit(); this.changed(); }
  setSnap(v) { this.snap = !!v; this.changed(); }
  setShowGrid(v) { this.showGrid = !!v; this.applyGridStyle(); this.changed(); }
  /** Snap size and position of every widget to the current grid. */
  snapAll() {
    const b = this.bounds;
    for (const w of this.wins) { w.rect = clampRect(snapRect(w.rect, this.grid), b); this.apply(w); }
    this.changed();
  }

  newId(type) { let id; do { id = `${type}-${++this.counter}`; } while (this.get(id)); return id; }

  /** Adds a widget. opts: id, rect, mode, state, focus. Without a rect it takes its default size at the first free place. */
  add(type, opts = {}) {
    const def = this.registry[type];
    if (!def) throw new Error(`unknown widget type ${type}`);
    if (this.wins.length >= MAX_WIDGETS) return null;
    const b = this.bounds;
    let rect = opts.rect;
    if (!rect) {
      const u = unitsToRect({ x: 0, y: 0, ...def.units }, PRESET_COLS, PRESET_ROWS, b, this.grid);
      const size = { w: Math.max(def.minW, u.w), h: Math.max(def.minH, u.h) };
      rect = placeNew(this.wins.filter((w) => w.mode !== 'min').map((w) => w.rect), size.w, size.h, b, this.grid);
    }
    const id = opts.id && !this.get(opts.id) ? opts.id : this.newId(type);
    const m = /-(\d+)$/.exec(id); if (m) this.counter = Math.max(this.counter, +m[1]);
    const win = { id, type, def, rect: { ...rect }, mode: opts.mode || 'normal', state: cleanState(opts.state), el: null, inst: null, offs: [] };
    this.refit = null;
    this.build(win);
    this.wins.push(win);
    this.stack();
    this.apply(win);
    if (opts.focus !== false) this.focus(id);
    this.changed();
    return win;
  }

  build(win) {
    const { def } = win;
    const title = el('span', { class: 'win-title', textContent: def.label });
    const bExp = el('button', { type: 'button', class: 'wb wb-export', title: 'Export this widget (picture, data)', textContent: '\u2913', attrs: { 'aria-label': `Export ${def.label}`, 'aria-haspopup': 'menu' } });
    const bMin = el('button', { type: 'button', class: 'wb wb-min', title: 'Minimize (M)', textContent: '–', attrs: { 'aria-label': `Minimize ${def.label}` } });
    const bMax = el('button', { type: 'button', class: 'wb wb-max', title: 'Maximize (Enter)', textContent: '□', attrs: { 'aria-label': `Maximize ${def.label}` } });
    const bClose = el('button', { type: 'button', class: 'wb wb-close', title: 'Close (Delete)', textContent: '×', attrs: { 'aria-label': `Close ${def.label}` } });
    const head = el('div', { class: 'win-head', attrs: { tabindex: '0', title: 'Drag to move. Arrow keys move, Shift+arrows resize, Alt or Shift while dragging = free' } }, title, el('span', { class: 'win-spacer' }), bExp, bMin, bMax, bClose);
    const body = el('div', { class: 'win-body' });
    const hud = el('div', { class: 'win-hud', attrs: { 'aria-hidden': 'true' } });
    const node = el('section', { class: 'win', dataset: { type: win.type, id: win.id }, attrs: { role: 'group', 'aria-label': def.label } }, head, body, hud);
    for (const d of DIRS) node.append(el('i', { class: `rz rz-${d}`, dataset: { dir: d }, attrs: { 'aria-hidden': 'true' } }));
    Object.assign(win, { el: node, head, body, hud, titleEl: title });
    this.root.append(node);

    node.addEventListener('pointerdown', () => this.focus(win.id), true);
    bExp.addEventListener('click', () => openWindowExportMenu(bExp, win, this.hub, (t, k) => this.hub.emit('toast', { text: t, kind: k })));
    bMin.addEventListener('click', () => this.toggleMin(win.id));
    bMax.addEventListener('click', () => this.toggleMax(win.id));
    bClose.addEventListener('click', () => this.remove(win.id));
    head.addEventListener('dblclick', (e) => { if (!e.target.closest('button')) this.toggleMax(win.id); });
    this.bindDrag(win);
    head.addEventListener('keydown', (e) => this.onKey(win, e));

    const ctx = {
      id: win.id, hub: this.hub, state: win.state, workspace: this,
      changed: () => this.changed(),
      setTitle: (t) => { title.textContent = t ? `${def.label}: ${t}` : def.label; },
      visible: () => win.mode !== 'min' && this.root.offsetParent !== null,
      on: (ev, fn) => { const off = this.hub.on(ev, (d) => { if (win.mode !== 'min') fn(d); }); win.offs.push(off); return off; },
    };
    try { win.inst = def.create(ctx, body) || {}; } catch (e) {
      console.error(`widget ${win.type} failed:`, e);
      body.replaceChildren(el('div', { class: 'win-error', textContent: `This widget could not start: ${e.message || e}` }));
      win.inst = {};
    }
    if (win.inst.el) body.append(win.inst.el);
  }

  apply(win) {
    const b = this.bounds, s = win.el.style;
    win.el.classList.toggle('is-min', win.mode === 'min');
    win.el.classList.toggle('is-max', win.mode === 'max');
    win.head.querySelector('.wb-max').textContent = win.mode === 'max' ? '❏' : '□';
    if (win.mode === 'max') { s.left = '0px'; s.top = '0px'; s.width = `${b.w}px`; s.height = `${b.h}px`; }
    else { s.left = `${win.rect.x}px`; s.top = `${win.rect.y}px`; s.width = `${win.rect.w}px`; s.height = win.mode === 'min' ? 'auto' : `${win.rect.h}px`; }
  }

  stack() { this.wins.forEach((w, i) => { w.el.style.zIndex = String(i + 1); }); }

  focus(id) {
    const win = id ? this.get(id) : null;
    this.focused = win ? win.id : null;
    for (const w of this.wins) w.el.classList.toggle('focused', w === win);
    if (win && this.wins[this.wins.length - 1] !== win) { this.wins.splice(this.wins.indexOf(win), 1); this.wins.push(win); this.stack(); this.changed(); }
  }

  focusNext(dir = 1) {
    if (!this.wins.length) return;
    const order = [...this.wins].sort((a, b) => a.rect.y - b.rect.y || a.rect.x - b.rect.x);
    const i = order.findIndex((w) => w.id === this.focused);
    const next = order[(i + dir + order.length) % order.length];
    this.focus(next.id); next.head.focus();
  }

  remove(id) {
    const win = this.get(id);
    if (!win) return;
    this.refit = null;
    for (const off of win.offs) off();
    try { win.inst.destroy?.(); } catch (e) { console.error(e); }
    win.el.remove();
    this.wins.splice(this.wins.indexOf(win), 1);
    if (this.focused === id) this.focused = null;
    this.stack(); this.changed();
  }
  clear() { for (const w of [...this.wins]) this.remove(w.id); }

  /** Moves existing widgets to the rects of a layout (matched by id) without recreating them. */
  setRects(layout) {
    for (const w of layout.widgets) { const win = this.get(w.id); if (win) { win.rect = { x: w.x, y: w.y, w: w.w, h: w.h }; this.apply(win); } }
  }

  setMode(win, mode) {
    this.refit = null;
    win.mode = mode; this.apply(win);
    if (mode !== 'min') win.inst.refresh?.();
    this.changed();
  }
  toggleMin(id) { const w = this.get(id); if (w) this.setMode(w, w.mode === 'min' ? 'normal' : 'min'); }
  toggleMax(id) { const w = this.get(id); if (w) { this.setMode(w, w.mode === 'max' ? 'normal' : 'max'); this.focus(id); } }

  free(e) { return e.altKey || e.shiftKey || !this.snap; }
  gridFor(e) { return this.free(e) ? 0 : this.grid; }

  bindDrag(win) {
    const start = (e, dir) => {
      if (e.button !== 0 || (!dir && e.target.closest('button'))) return;
      if (win.mode === 'max') return;
      e.preventDefault();
      const h = e.currentTarget; h.setPointerCapture(e.pointerId);
      const r0 = { ...win.rect }, x0 = e.clientX, y0 = e.clientY;
      win.el.classList.add('dragging'); this.refit = null;
      const move = (ev) => {
        const o = { grid: this.gridFor(ev), bounds: this.bounds, minW: win.def.minW, minH: win.def.minH };
        const dx = ev.clientX - x0, dy = ev.clientY - y0;
        win.rect = dir ? resizeRect(r0, dir, dx, dy, o) : moveRect(r0, dx, dy, o);
        this.apply(win);
        const g = this.grid;
        win.hud.textContent = dir ? `${+(win.rect.w / g).toFixed(1)} × ${+(win.rect.h / g).toFixed(1)}` : `${+(win.rect.x / g).toFixed(1)}, ${+(win.rect.y / g).toFixed(1)}`;
      };
      const end = () => {
        h.removeEventListener('pointermove', move); h.removeEventListener('pointerup', end); h.removeEventListener('pointercancel', end);
        win.el.classList.remove('dragging'); win.hud.textContent = '';
        this.changed();
      };
      h.addEventListener('pointermove', move); h.addEventListener('pointerup', end); h.addEventListener('pointercancel', end);
    };
    win.head.addEventListener('pointerdown', (e) => start(e, null));
    for (const r of win.el.querySelectorAll('.rz')) r.addEventListener('pointerdown', (e) => start(e, r.dataset.dir));
  }

  onKey(win, e) {
    if (e.target !== win.head) return;
    const step = e.altKey ? 1 : this.grid, b = this.bounds;
    const dx = { ArrowLeft: -1, ArrowRight: 1 }[e.key] || 0, dy = { ArrowUp: -1, ArrowDown: 1 }[e.key] || 0;
    if (dx || dy) {
      e.preventDefault();
      if (win.mode === 'max') return;
      this.refit = null;
      const o = { grid: 0, bounds: b, minW: win.def.minW, minH: win.def.minH };
      win.rect = e.shiftKey ? resizeRect(win.rect, 'se', dx * step, dy * step, o) : moveRect(win.rect, dx * step, dy * step, o);
      this.apply(win); this.changed(); return;
    }
    if (e.key === 'Enter') { e.preventDefault(); this.toggleMax(win.id); }
    else if (e.key === 'm' || e.key === 'M') { e.preventDefault(); this.toggleMin(win.id); }
    else if (e.key === 'Delete') { e.preventDefault(); this.remove(win.id); this.focusNext(); }
    else if (e.key === 'Escape' && win.mode === 'max') { e.preventDefault(); this.setMode(win, 'normal'); }
  }

  fitToBounds() {
    const b = this.bounds;
    if (b.w < 120 || b.h < 80) return;
    if (this.refit && (Math.abs(b.w - this.lastFit.w) > 1 || Math.abs(b.h - this.lastFit.h) > 1)) { this.lastFit = b; this.refit(); return; }
    for (const w of this.wins) { w.rect = clampRect(w.rect, b); this.apply(w); }
  }

  toLayout(name = 'Layout') {
    return serializeLayout({ name, grid: this.grid, widgets: this.wins.map((w) => ({ id: w.id, type: w.type, ...w.rect, mode: w.mode, state: w.state })) });
  }

  /** Replaces all widgets by those of a (validated) layout. */
  load(layout) {
    this.clear();
    this.refit = null;
    this.counter = 0;
    if ([8, 12, 16, 24, 32, 48, 64].includes(layout.grid)) this.grid = layout.grid;
    this.applyGridStyle();
    for (const w of layout.widgets) this.add(w.type, { id: w.id, rect: { x: w.x, y: w.y, w: w.w, h: w.h }, mode: w.mode, state: w.state, focus: false });
    this.focus(null);
    this.lastFit = this.bounds;
    this.changed();
  }

  /** Parses (object or JSON text), validates and loads; returns {ok, problems}. */
  loadChecked(input) {
    const r = parseLayout(input, this.types, this.bounds);
    if (r.ok) this.load(r.layout);
    return { ok: r.ok, problems: r.problems, layout: r.layout };
  }
}
