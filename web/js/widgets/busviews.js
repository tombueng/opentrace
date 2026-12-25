// The protocol specific views of the bus decoder widget: terminal (UART, Modbus, LIN), ID table (CAN, CAN FD), universe grid (DMX512), LED strip / matrix (WS2812),
// transactions (I2C, SPI, 1-Wire). Each view is {el, update(d)} with d = {result, frame, dt, S, ...}; they only draw; the decoding is done by the widget.
import { el, select, toggle, button, onResize, prepCanvas } from '../ui.js';
import { terminalLines, secOf } from '../bus/model.js';
import { ledPixels, LED_ORDERS, OW_FAMILY, OW_CMDS, crc8Maxim } from '../bus/misc.js';
import { hex2, hexN, asc } from '../bus/common.js';
import { formatTimeSI, formatSI } from '../frames.js';

const num = (v) => String(v);

export function terminalView(S, ctx) {
  const out = el('div', { class: 'bus-term', attrs: { role: 'log', tabindex: '0', 'aria-label': 'Decoded text' } });
  let acc = [], lastKey = null;
  const root = el('div', { class: 'bus-view' },
    el('div', { class: 'wtools' },
      toggle('Time stamps', !!S.termTime, (v) => { S.termTime = v; ctx.changed(); paint(); }, { title: 'Time of the first character of each line (re. the trigger point)' }),
      toggle('Collect records', !!S.termAccum, (v) => { S.termAccum = v; if (!v) acc = []; ctx.changed(); paint(); }, { title: 'Append the text of every new record (records are separated by a rule)' }),
      toggle('Hex', !!S.termHex, (v) => { S.termHex = v; ctx.changed(); paint(); }, { title: 'Show the bytes as hex instead of text' }),
      button('Clear', () => { acc = []; paint(); })), out);
  let cur = null;
  function lineEl(l, dt) {
    const row = el('div', { class: 'bus-tl' });
    if (S.termTime) row.append(el('span', { class: 'bus-tt', textContent: formatTimeSI(l.t, 3) }));
    const txt = el('span', { class: 'bus-tx' });
    for (const p of l.parts) txt.append(el('span', { class: p.err ? 'tc err' : p.ctrl ? 'tc ctl' : 'tc', textContent: S.termHex ? `${hex2(p.b)} ` : p.ch, title: `0x${hex2(p.b)} ${p.b} ${asc(p.b)}` }));
    row.append(txt); void dt; return row;
  }
  function paint() {
    if (!cur) { out.replaceChildren(el('div', { class: 'muted', textContent: 'No text decoded.' })); return; }
    const lines = terminalLines(cur.result, cur.dt);
    if (S.termAccum && cur.frame && !cur.frame.shown) { if (lastKey !== cur.frame.seq) { lastKey = cur.frame.seq; acc.push({ seq: cur.frame.seq, lines }); if (acc.length > 40) acc.shift(); } }
    const groups = S.termAccum ? acc : [{ seq: cur.frame && cur.frame.seq, lines }];
    const kids = [];
    groups.forEach((g, i) => { if (i) kids.push(el('div', { class: 'bus-rule', textContent: `record ${g.seq}` })); for (const l of g.lines) kids.push(lineEl(l, cur.dt)); });
    out.replaceChildren(...kids);
    out.scrollTop = out.scrollHeight;
  }
  return { el: root, update(d) { cur = d; paint(); } };
}

export function idTableView(S, ctx, table) {
  const body = el('tbody'), info = el('div', { class: 'muted bus-note' });
  const filter = el('input', { type: 'text', placeholder: 'Filter ID (0x123)', value: S.idFilter || '', class: 'bus-filter', 'aria-label': 'Filter the ID table' });
  filter.addEventListener('input', () => { S.idFilter = filter.value; ctx.changed(); paint(); });
  const th = (key, label, title) => { const t = el('th', { textContent: label, title, class: 'sortable', on: { click: () => { if (S.idSort === key) S.idDesc = !S.idDesc; else { S.idSort = key; S.idDesc = false; } ctx.changed(); paint(); } } }); t.dataset.key = key; return t; };
  const head = el('thead', {}, el('tr', {}, th('id', 'ID', 'Sort by identifier'), th('count', 'Count', 'Sort by number of frames'), th('period', 'Period', 'Sort by the median time between frames'), el('th', { textContent: 'Last data', title: 'grey = stable, amber = changes now and then, bright = changed since the previous frame' }), el('th', { textContent: 'Bit changes', title: 'How often each bit of the first 8 bytes changed (darker = never)' })));
  const root = el('div', { class: 'bus-view' }, el('div', { class: 'wtools' }, filter, button('Reset', () => { table.reset(); paint(); }, { title: 'Forget the frames collected so far' }), info), el('div', { class: 'bus-scroll' }, el('table', { class: 'bus-table bus-ids' }, head, body)));
  let cur = null;
  function heatCell(heat) {
    const c = el('span', { class: 'bus-heat' }), mx = Math.max(1, ...heat);
    for (let b = 7; b >= 0; b--) c.append(el('i', { style: { opacity: String(heat[b] ? 0.25 + 0.75 * heat[b] / mx : 0.08) }, title: `bit ${b}: ${heat[b]} change(s)` }));
    return c;
  }
  function paint() {
    let rows = table.rows();
    const q = filter.value.trim().toLowerCase();
    if (q) rows = rows.filter((r) => `0x${r.id.toString(16)}`.includes(q.replace(/^0x/, '0x')) || String(r.id) === q);
    const key = S.idSort || 'id', dir = S.idDesc ? -1 : 1;
    rows.sort((a, b) => dir * ((key === 'period' ? (a.period ?? 1e9) - (b.period ?? 1e9) : a[key] - b[key]) || a.id - b.id));
    for (const t of head.querySelectorAll('th.sortable')) t.dataset.sort = t.dataset.key === key ? (S.idDesc ? 'desc' : 'asc') : '';
    body.replaceChildren(...rows.map((r) => el('tr', {},
      el('td', { class: 'mono', textContent: `0x${r.id.toString(16).toUpperCase().padStart(r.ext ? 8 : 3, '0')}${r.ext ? ' x' : ''}${r.fd ? ' FD' : ''}` }), el('td', { class: 'num', textContent: num(r.count) }),
      el('td', { class: 'num', textContent: r.period ? formatTimeSI(r.period, 3) : '-' }),
      el('td', { class: 'mono' }, ...r.bytes.map((b) => el('span', { class: `bus-byte ${b.state}${b.changed ? ' chg' : ''}`, textContent: hex2(b.v), title: `${b.state}${b.changed ? ', changed' : ''}` }))),
      el('td', {}, ...r.bytes.slice(0, 8).map((b) => heatCell(b.heat))))));
    info.textContent = `${rows.length} ID(s), ${rows.reduce((a, r) => a + r.count, 0)} frame(s) collected`;
    if (!rows.length) body.append(el('tr', {}, el('td', { colSpan: 5, class: 'muted', textContent: 'No valid CAN frame yet.' })));
  }
  return { el: root, update(d) { cur = d; void cur; paint(); } };
}

export const DMX_LAYOUTS = [[32, 16], [16, 32], [16, 16], [8, 64], [64, 8], [24, 22], [8, 8]];
const SCALES = {
  grey: (v) => { const g = Math.round(20 + v / 255 * 220); return `rgb(${g},${g},${g})`; },
  heat: (v) => { const t = v / 255; return `hsl(${Math.round(240 - 240 * t)},85%,${Math.round(18 + 38 * t)}%)`; },
  blue: (v) => { const t = v / 255; return `rgb(${Math.round(30 + 200 * t)},${Math.round(60 + 80 * (1 - Math.abs(2 * t - 1)))},${Math.round(230 - 200 * t)})`; },
  rainbow: (v) => `hsl(${Math.round(v / 255 * 300)},80%,${v ? 48 : 16}%)`,
};
export const dmxScaleNames = Object.keys(SCALES);
export function dmxView(S, ctx, uni) {
  const canvas = el('canvas', { class: 'bus-dmx-canvas', attrs: { 'aria-label': 'DMX universe', tabindex: '0' } }), detail = el('div', { class: 'bus-dmx-detail' });
  const key = (a) => `${a[0]}x${a[1]}`;
  const root = el('div', { class: 'bus-view' },
    el('div', { class: 'wtools' },
      select(DMX_LAYOUTS.map((l) => [key(l), `${l[0]} x ${l[1]}`]), S.dmxLayout || '32x16', (v) => { S.dmxLayout = v; ctx.changed(); draw(); }, { title: 'Columns x rows of the grid' }),
      select(dmxScaleNames.map((n) => [n, `Colour: ${n}`]), S.dmxScale || 'heat', (v) => { S.dmxScale = v; ctx.changed(); draw(); }),
      toggle('Numbers', S.dmxNums !== false, (v) => { S.dmxNums = v; ctx.changed(); draw(); }, { title: 'Value inside each cell' }),
      select([[0, 'Values 0..255'], [1, 'Percent']], S.dmxPct ? 1 : 0, (v) => { S.dmxPct = +v === 1; ctx.changed(); draw(); }),
      button('Clear', () => { uni.reset(); draw(); }, { title: 'Forget the slots collected so far' })),
    el('div', { class: 'bus-dmx-stage' }, canvas), detail);
  let sel = S.dmxSel ?? null, geo = null, hover = null;
  function layout() { const [c, r] = (S.dmxLayout || '32x16').split('x').map(Number); return { cols: c, rows: r }; }
  function draw() {
    if (!root.offsetParent && !canvas.clientWidth) return;
    const { g, w, h } = prepCanvas(canvas), cs = getComputedStyle(root), mute = cs.getPropertyValue('--mute').trim(), line = cs.getPropertyValue('--line').trim(), fg = cs.getPropertyValue('--fg').trim();
    const { cols, rows } = layout(), cw = Math.floor((w - 4) / cols), ch = Math.floor((h - 4) / rows), size = Math.max(4, Math.min(cw, ch * 1.4)), cell = { w: cw, h: Math.max(6, Math.floor(ch)) };
    void size;
    geo = { cols, rows, cw: cell.w, ch: cell.h, x0: 2, y0: 2 };
    g.clearRect(0, 0, w, h);
    const sc = SCALES[S.dmxScale || 'heat'];
    g.font = `${Math.max(8, Math.min(13, Math.floor(cell.h * 0.45), Math.floor(cell.w * 0.34)))}px ui-monospace, Menlo, Consolas, monospace`; g.textAlign = 'center'; g.textBaseline = 'middle';
    for (let i = 0; i < cols * rows && i < 512; i++) {
      const x = geo.x0 + (i % cols) * cell.w, y = geo.y0 + Math.floor(i / cols) * cell.h, v = uni.value[i];
      g.fillStyle = v === null ? 'rgba(128,128,128,0.10)' : sc(v); g.fillRect(x + 1, y + 1, cell.w - 2, cell.h - 2);
      if (v !== null && S.dmxNums !== false && cell.w >= 18 && cell.h >= 12) {
        g.fillStyle = (S.dmxScale === 'grey' ? v > 140 : S.dmxScale === 'blue' ? true : v > 100) && S.dmxScale !== 'grey' ? '#fff' : v > 140 ? '#111' : '#fff';
        g.fillText(S.dmxPct ? String(Math.round(v / 2.55)) : String(v), x + cell.w / 2, y + cell.h / 2 + 0.5);
      } else if (v === null && cell.w >= 26 && cell.h >= 14) { g.fillStyle = mute; g.globalAlpha = 0.5; g.fillText(String(i + 1), x + cell.w / 2, y + cell.h / 2 + 0.5); g.globalAlpha = 1; }
      if (sel === i) { g.strokeStyle = fg; g.lineWidth = 2; g.strokeRect(x + 1, y + 1, cell.w - 2, cell.h - 2); }
      else if (hover === i) { g.strokeStyle = line; g.lineWidth = 1; g.strokeRect(x + 1.5, y + 1.5, cell.w - 3, cell.h - 3); }
    }
    paintDetail();
  }
  function paintDetail() {
    if (sel === null) { detail.replaceChildren(el('span', { class: 'muted', textContent: `Click a cell for the channel number and its history. ${uni.count} of 512 slots seen${uni.highest ? `, highest ${uni.highest}` : ''}, ${uni.frames} frame(s), start code ${uni.startCode === null ? '-' : `0x${hex2(uni.startCode)}`}.` })); return; }
    const v = uni.value[sel], hist = uni.hist[sel];
    const spark = el('canvas', { class: 'bus-spark', width: 160, height: 28 });
    const g = spark.getContext('2d'); g.strokeStyle = '#4f8cff'; g.beginPath(); hist.forEach((x, i) => { const px = hist.length > 1 ? i / (hist.length - 1) * 158 + 1 : 1, py = 26 - x / 255 * 24; if (i) g.lineTo(px, py); else g.moveTo(px, py); }); g.stroke();
    detail.replaceChildren(el('b', { textContent: `Channel ${sel + 1}` }), el('span', { textContent: v === null ? ' not seen yet' : ` = ${v} (${(v / 2.55).toFixed(0)} %, 0x${hex2(v)})` }), el('span', { class: 'muted', textContent: `  last ${hist.length} value(s), record ${uni.seen[sel]} of ${uni.records}  ` }), spark);
  }
  const at = (e) => { const r = canvas.getBoundingClientRect(); if (!geo) return null; const c = Math.floor((e.clientX - r.left - geo.x0) / geo.cw), rw = Math.floor((e.clientY - r.top - geo.y0) / geo.ch); if (c < 0 || c >= geo.cols || rw < 0 || rw >= geo.rows) return null; const i = rw * geo.cols + c; return i < 512 ? i : null; };
  canvas.addEventListener('pointerdown', (e) => { const i = at(e); if (i !== null) { sel = i; S.dmxSel = i; ctx.changed(); draw(); } });
  canvas.addEventListener('pointermove', (e) => { const i = at(e); if (i !== hover) { hover = i; canvas.title = i === null ? '' : `Channel ${i + 1}: ${uni.value[i] ?? 'not seen'}`; draw(); } });
  canvas.addEventListener('pointerleave', () => { hover = null; draw(); });
  const stop = onResize(canvas, draw);
  return { el: root, update() { draw(); }, destroy: stop };
}

export function ledView(S, ctx) {
  const canvas = el('canvas', { class: 'bus-led-canvas', attrs: { 'aria-label': 'LED strip', tabindex: '0' } }), detail = el('div', { class: 'bus-dmx-detail' });
  const rowsIn = el('input', { type: 'number', min: 1, max: 64, value: S.ledRows || 1, class: 'num-in bus-num', title: 'Rows (1 = a strip)', 'aria-label': 'Rows' });
  const colsIn = el('input', { type: 'number', min: 1, max: 256, value: S.ledCols || 0, class: 'num-in bus-num', title: 'Columns (0 = automatic)', 'aria-label': 'Columns' });
  const num2 = (inp, k) => inp.addEventListener('change', () => { S[k] = Math.max(0, +inp.value || 0); ctx.changed(); if (cur) draw(); });
  num2(rowsIn, 'ledRows'); num2(colsIn, 'ledCols');
  const root = el('div', { class: 'bus-view' },
    el('div', { class: 'wtools' },
      select(LED_ORDERS.map((o) => [o, `${o}${o.length === 4 ? ' (4 bytes)' : ''}`]), S.ledOrder || 'GRB', (v) => { S.ledOrder = v; ctx.changed(); if (cur) draw(); }, { title: 'Colour order of the data bytes; 4 letters = RGBW, 4 bytes per LED' }),
      el('label', { class: 'bus-lbl', textContent: 'Rows ' }, rowsIn), el('label', { class: 'bus-lbl', textContent: 'Columns ' }, colsIn),
      select([['row', 'Rows left to right'], ['serp', 'Serpentine (zigzag)']], S.ledSerp ? 'serp' : 'row', (v) => { S.ledSerp = v === 'serp'; ctx.changed(); if (cur) draw(); }),
      select([['tl', 'Start: top left'], ['tr', 'Start: top right'], ['bl', 'Start: bottom left'], ['br', 'Start: bottom right']], S.ledCorner || 'tl', (v) => { S.ledCorner = v; ctx.changed(); if (cur) draw(); }),
      select([['glow', 'Glow'], ['flat', 'Flat']], S.ledStyle || 'glow', (v) => { S.ledStyle = v; ctx.changed(); if (cur) draw(); })),
    el('div', { class: 'bus-led-stage' }, canvas), detail);
  let cur = null, sel = null, geo = [], px = [];
  function pixels() {
    const frames = cur.result.params.frames || [];
    const best = [...frames].sort((a, b) => b.bytes.length - a.bytes.length)[0];
    return best ? ledPixels(best.bytes, S.ledOrder || 'GRB') : [];
  }
  function draw() {
    const { g, w, h } = prepCanvas(canvas); g.clearRect(0, 0, w, h);
    px = cur ? pixels() : [];
    const n = px.length, rows = Math.max(1, S.ledRows || 1);
    let cols = S.ledCols > 0 ? S.ledCols : Math.ceil(n / rows);
    if (!n) { g.fillStyle = getComputedStyle(root).getPropertyValue('--mute'); g.font = '13px system-ui'; g.textAlign = 'center'; g.fillText('No LED data in this record.', w / 2, h / 2); detail.textContent = ''; return; }
    cols = Math.max(1, cols);
    const cs = Math.min((w - 16) / cols, (h - 16) / rows, 120), r = cs * 0.38, ox = (w - cs * cols) / 2, oy = (h - cs * rows) / 2;
    geo = [];
    for (let i = 0; i < Math.min(n, rows * cols); i++) {
      let row = Math.floor(i / cols), col = i % cols;
      if (S.ledSerp && row % 2) col = cols - 1 - col;
      const corner = S.ledCorner || 'tl';
      if (corner[1] === 'r') col = cols - 1 - col;
      if (corner[0] === 'b') row = rows - 1 - row;
      const cx = ox + col * cs + cs / 2, cy = oy + row * cs + cs / 2, p = px[i];
      const rr = Math.min(255, p.r + p.w), gg = Math.min(255, p.g + p.w), bb = Math.min(255, p.b + p.w);
      geo.push({ cx, cy, r: cs / 2, i });
      if (S.ledStyle !== 'flat') { const gr = g.createRadialGradient(cx, cy, r * 0.2, cx, cy, cs * 0.62); gr.addColorStop(0, `rgba(${rr},${gg},${bb},0.55)`); gr.addColorStop(1, `rgba(${rr},${gg},${bb},0)`); g.fillStyle = gr; g.beginPath(); g.arc(cx, cy, cs * 0.62, 0, 6.2832); g.fill(); }
      g.fillStyle = `rgb(${rr},${gg},${bb})`; g.beginPath(); g.arc(cx, cy, r, 0, 6.2832); g.fill();
      g.strokeStyle = sel === i ? '#fff' : 'rgba(255,255,255,0.18)'; g.lineWidth = sel === i ? 2.5 : 1; g.stroke();
      if (cs >= 30) { g.fillStyle = (rr + gg + bb) > 380 ? '#000' : '#fff'; g.globalAlpha = 0.75; g.font = `${Math.max(9, Math.floor(cs * 0.22))}px ui-monospace, monospace`; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText(String(i), cx, cy); g.globalAlpha = 1; }
    }
    const f = cur.result.params.frames || [], fr = f.find((x) => x.bytes.length === Math.max(...f.map((y) => y.bytes.length)));
    const order = S.ledOrder || 'GRB';
    detail.replaceChildren(sel !== null && px[sel] ? el('span', {}, el('b', { textContent: `LED ${sel}` }), el('span', { class: 'bus-sw', style: { background: `rgb(${px[sel].r},${px[sel].g},${px[sel].b})` } }), el('span', { class: 'mono', textContent: `R ${px[sel].r}  G ${px[sel].g}  B ${px[sel].b}${order.length === 4 ? `  W ${px[sel].w}` : ''}   #${hex2(px[sel].r)}${hex2(px[sel].g)}${hex2(px[sel].b)}` }))
      : el('span', { class: 'muted', textContent: `${n} LED(s) from ${fr ? fr.bytes.length : 0} data byte(s), ${fr && fr.aligned ? 'frame start known' : 'frame start unknown (colours may be shifted)'}${fr && fr.complete ? '' : ', frame cut by the end of the record'}. Click an LED for its values.` }));
  }
  canvas.addEventListener('pointerdown', (e) => { const r = canvas.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top; const hit = geo.find((q) => (q.cx - x) ** 2 + (q.cy - y) ** 2 <= q.r * q.r); sel = hit ? hit.i : null; draw(); });
  const stop = onResize(canvas, () => { if (cur) draw(); });
  return { el: root, update(d) { cur = d; draw(); }, destroy: stop };
}

const I2C_DEVICES = [
  { match: (a) => a >= 0x48 && a <= 0x4f, name: 'temperature sensor (LM75 / TMP102 type)', regs: { 0: 'temperature', 1: 'configuration', 2: 'T low', 3: 'T high' } },
  { match: (a) => a >= 0x50 && a <= 0x57, name: 'EEPROM (24Cxx type)', regs: null },
  { match: (a) => a === 0x68 || a === 0x69, name: 'RTC / motion sensor (DS3231, MPU-6050 type)', regs: { 0: 'seconds / first register' } },
  { match: (a) => a === 0x3c || a === 0x3d, name: 'OLED display (SSD1306 type)', regs: { 0: 'command stream', 0x40: 'display data' } },
  { match: (a) => a === 0x76 || a === 0x77, name: 'pressure sensor (BMP280 / BME280 type)', regs: { 0xd0: 'chip id', 0xf4: 'control', 0xf7: 'pressure data' } },
  { match: (a) => a === 0x40, name: 'power monitor / humidity sensor (INA219, HDC1080 type)', regs: { 0: 'configuration / temperature' } },
  { match: (a) => a === 0x1d || a === 0x53, name: 'accelerometer (ADXL345 type)', regs: { 0: 'device id', 0x2d: 'power control', 0x32: 'data' } },
  { match: (a) => a === 0x20 || a === 0x21 || a === 0x27, name: 'I/O expander (PCF8574 / MCP23017 type)', regs: null },
];
export function i2cHint(p) {
  const dev = I2C_DEVICES.find((d) => d.match(p.addr));
  if (!dev) return '';
  let t = dev.name;
  if (dev.regs && p.dir === 'W' && p.bytes.length) t += `, register 0x${hex2(p.bytes[0])}${dev.regs[p.bytes[0]] ? ` (${dev.regs[p.bytes[0]]})` : ''}`;
  return t;
}
/** Words of n bytes (big endian) from a byte list. */
export function words(bytes, size) { const o = []; for (let i = 0; i + size <= bytes.length; i += size) { let v = 0; for (let k = 0; k < size; k++) v = v * 256 + bytes[i + k]; o.push(v); } return o; }

export function txnView(S, ctx, onPick) {
  const list = el('div', { class: 'bus-scroll bus-txn-list' });
  const tools = el('div', { class: 'wtools' });
  const root = el('div', { class: 'bus-view' }, tools, list);
  let cur = null;
  function build() {
    tools.replaceChildren();
    if (cur && cur.result.protocol === 'SPI') {
      tools.append(select([[8, '8-bit words'], [16, '16-bit words'], [24, '24-bit words'], [32, '32-bit words']], S.spiWord || 8, (v) => { S.spiWord = +v; ctx.changed(); paint(); }, { title: 'Group the bytes of a burst into words (most significant byte first)' }),
        select([['mosi', 'The data line is MOSI'], ['miso', 'The data line is MISO']], S.spiLine || 'mosi', (v) => { S.spiLine = v; ctx.changed(); paint(); }, { title: 'The scope has two channels: clock and one data line. Choose which column the data belongs to.' }));
    }
  }
  function paint() {
    if (!cur) { list.replaceChildren(el('div', { class: 'muted', textContent: 'No transactions.' })); return; }
    const { result, dt } = cur, P = result.packets, rows = [];
    if (result.protocol === 'I2C') {
      for (const [i, p] of P.entries()) {
        const bytes = p.fields.filter((f) => f.kind === 'data');
        rows.push(el('div', { class: `bus-txn${p.ok ? '' : ' bad'}`, on: { click: () => onPick(i) } },
          el('span', { class: 'bus-txn-t', textContent: formatTimeSI(secOf(dt, p.s), 3) }),
          el('span', { class: `bus-badge ${p.dir === 'R' ? 'rd' : 'wr'}`, textContent: p.dir === 'R' ? 'READ' : 'WRITE' }),
          el('span', { class: 'bus-txn-a mono', textContent: `0x${hex2(p.addr)}`, title: `7-bit address 0x${hex2(p.addr)}; as 8-bit write/read bytes 0x${hex2(p.addr << 1)} / 0x${hex2((p.addr << 1) | 1)}` }),
          el('span', { class: `bus-ack ${p.fields.find((f) => f.kind === 'ack').value ? 'nak' : 'ack'}`, textContent: p.fields.find((f) => f.kind === 'ack').value ? 'NAK' : 'ACK' }),
          ...bytes.map((f, k) => el('span', { class: 'bus-bytebox mono', title: `byte ${k}` }, hex2(f.value), el('small', { class: p.fields.filter((x) => x.kind === 'ack')[k + 1].value ? 'nak' : 'ack', textContent: p.fields.filter((x) => x.kind === 'ack')[k + 1].value ? 'N' : 'A' }))),
          el('span', { class: 'bus-hint', textContent: i2cHint(p) })));
      }
    } else if (result.protocol === 'SPI') {
      const size = (S.spiWord || 8) / 8, mosi = (S.spiLine || 'mosi') === 'mosi';
      rows.push(el('div', { class: 'bus-txn bus-txn-head' }, el('span', { class: 'bus-txn-t', textContent: 'Time' }), el('span', { class: 'bus-spi-col', textContent: 'MOSI' }), el('span', { class: 'bus-spi-col', textContent: 'MISO' })));
      for (const [i, p] of P.entries()) {
        const w = words(p.bytes, size), col = el('span', { class: 'bus-spi-col mono' }, ...w.map((v) => el('span', { class: 'bus-bytebox', textContent: hexN(v, size * 2) })), p.bytes.length % size ? el('small', { class: 'nak', textContent: ' +partial' }) : null);
        const none = el('span', { class: 'bus-spi-col muted', textContent: 'not probed' });
        rows.push(el('div', { class: `bus-txn${p.ok ? '' : ' bad'}`, on: { click: () => onPick(i) } }, el('span', { class: 'bus-txn-t', textContent: formatTimeSI(secOf(dt, p.s), 3) }), mosi ? col : none, mosi ? none : col, el('span', { class: 'bus-hint mono', textContent: p.bytes.map(asc).join('') })));
      }
    } else {
      for (const [i, p] of P.entries()) {
        if (p.fields[0] && p.fields[0].kind === 'reset') { rows.push(el('div', { class: `bus-txn${p.ok ? '' : ' bad'}`, on: { click: () => onPick(i) } }, el('span', { class: 'bus-txn-t', textContent: formatTimeSI(secOf(dt, p.s), 3) }), el('span', { class: 'bus-badge wr', textContent: 'RESET' }), el('span', { textContent: p.summary }))); continue; }
        const b = p.bytes, cmd = OW_CMDS[b[0]];
        const row = el('div', { class: `bus-txn${p.ok ? '' : ' bad'}`, on: { click: () => onPick(i) } }, el('span', { class: 'bus-txn-t', textContent: formatTimeSI(secOf(dt, p.s), 3) }), el('span', { class: 'bus-badge rd', textContent: cmd || 'DATA' }),
          ...b.map((v) => el('span', { class: 'bus-bytebox mono', textContent: hex2(v) })));
        const extra = [];
        if (p.rom) extra.push(`ROM ${p.rom.map(hex2).join(' ')}: ${p.family}, serial ${p.rom.slice(1, 7).reverse().map(hex2).join('')}, CRC ${crc8Maxim(p.rom.slice(0, 7)) === p.rom[7] ? 'ok' : 'WRONG'}`);
        if (b[0] === 0xcc && b[1] === 0xbe && b.length >= 4) { const raw = (b[3] << 8) | b[2], t = (raw > 32767 ? raw - 65536 : raw) / 16; extra.push(`scratchpad temperature ${t.toFixed(4)} C (DS18B20 12 bit)`); }
        if (b[0] === 0x55 && b.length >= 9) extra.push(`MATCH ROM ${b.slice(1, 9).map(hex2).join(' ')} (${OW_FAMILY[b[1]] || 'family 0x' + hex2(b[1])})`);
        if (extra.length) row.append(el('span', { class: 'bus-hint', textContent: extra.join('; ') }));
        rows.push(row);
      }
    }
    list.replaceChildren(...rows);
  }
  return { el: root, update(d) { cur = d; build(); paint(); } };
}
export { formatSI };
