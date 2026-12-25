// Small DOM helpers shared by the widgets (no framework).

export function el(tag, props = {}, ...kids) {
  const { class: cls, dataset, style, attrs, on, ...rest } = props;
  const e = Object.assign(document.createElement(tag), rest);
  if (cls) e.className = cls;
  if (dataset) Object.assign(e.dataset, dataset);
  if (style) Object.assign(e.style, style);
  if (attrs) for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (on) for (const [k, f] of Object.entries(on)) e.addEventListener(k, f);
  for (const k of kids) if (k !== null && k !== undefined && k !== false) e.append(k);
  return e;
}

/** <select> from [[value, label], ...] (or plain values); onchange gets the chosen value as written in the list. */
export function select(options, value, onchange, props = {}) {
  const list = options.map((o) => (Array.isArray(o) ? o : [o, String(o)]));
  const s = el('select', props, ...list.map(([v, t]) => el('option', { value: String(v), textContent: t })));
  s.value = String(value);
  s.addEventListener('change', () => { const hit = list.find(([v]) => String(v) === s.value); onchange(hit ? hit[0] : s.value); });
  return s;
}

export function button(text, onclick, props = {}) { return el('button', { type: 'button', textContent: text, on: { click: onclick }, ...props }); }

/** Toggle button: class "on" while active. */
export function toggle(text, value, onchange, props = {}) {
  const b = el('button', { type: 'button', textContent: text, class: `tog${value ? ' on' : ''}`, attrs: { 'aria-pressed': String(!!value) }, ...props });
  b.addEventListener('click', () => { const v = !b.classList.contains('on'); b.classList.toggle('on', v); b.setAttribute('aria-pressed', String(v)); onchange(v); });
  return b;
}

/** Calls fn(width, height) when the element changes size (and once at the start). Returns a stop function. */
export function onResize(node, fn) {
  const ro = new ResizeObserver(() => fn(node.clientWidth, node.clientHeight));
  ro.observe(node);
  return () => ro.disconnect();
}

/** Canvas sized to its box at the device pixel ratio; returns the 2D context set to CSS pixels, and {w, h}. */
export function prepCanvas(canvas) {
  const dpr = window.devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight;
  const W = Math.max(1, Math.round(w * dpr)), H = Math.max(1, Math.round(h * dpr));
  if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
  const g = canvas.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { g, w, h };
}

/** Style of the page's theme as plain values for canvas drawing. */
export function themeColors() {
  const cs = getComputedStyle(document.documentElement), v = (n) => cs.getPropertyValue(n).trim();
  return { fg: v('--fg'), mute: v('--mute'), line: v('--line'), panel: v('--panel'), bg: v('--bg'), acc: v('--acc'), field: v('--field'), c1: v('--c1'), c2: v('--c2'), ok: v('--ok'), bad: v('--bad'), warn: v('--warn') };
}

export function downloadBlob(name, text, type = 'application/json') {
  const a = el('a', { href: URL.createObjectURL(new Blob([text], { type })), download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
