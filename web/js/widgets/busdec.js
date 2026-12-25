// Bus decoder: the browser decodes the shown record (UART, I2C, SPI, CAN, CAN FD, LIN, Modbus RTU, DMX512, WS2812, 1-Wire), recognises the bus by itself and shows
// the result as a timeline with bit raster and fields, a packet table with filter and search, and a view that fits the bus (terminal, ID table, universe grid,
// LED strip, transactions). A click on a packet or field scrolls and marks the scope views. Export: CSV, JSON, VCD.
import { el, select, toggle, button, onResize, prepCanvas, downloadBlob } from '../ui.js';
import { decodeFrame, PROTOCOLS } from '../bus/detect.js';
import { packetRows, filterRows, rowsToCsv, resultToJson, toVcd, busStats, secOf, CanIdTable, DmxUniverse } from '../bus/model.js';
import { terminalView, idTableView, dmxView, ledView, txnView } from './busviews.js';
import { formatTimeSI, formatSI, formatFreqSI, TRIG_INDEX } from '../frames.js';
import { hex2 } from '../bus/common.js';
import { clamp } from '../geom.js';

const KIND_COL = { start: '#7a8ca0', sof: '#7a8ca0', brk: '#7a8ca0', stop: '#7a8ca0', eof: '#7a8ca0', delim: '#7a8ca0', id: '#4f8cff', addr: '#4f8cff', rw: '#9b6cff', ctrl: '#9b6cff', func: '#9b6cff', cmd: '#9b6cff',
  data: '#2fb37c', slot: '#2fb37c', sc: '#9b6cff', crc: '#e5b34a', chk: '#e5b34a', ack: '#4cc38a', sync: '#4fb3d9', pid: '#4f8cff', mab: '#7a8ca0', pixel: '#2fb37c', reset: '#9aa5b1', presence: '#4fb3d9' };
const DEFAULTS = { proto: 'auto', ch: 'auto', view: 'timeline', follow: true, filter: '', errOnly: false, stopOnHit: false };
const PROTO_VIEW = { UART: 'terminal', Modbus: 'terminal', LIN: 'terminal', CAN: 'ids', 'CAN FD': 'ids', DMX512: 'dmx', WS2812: 'leds', I2C: 'txn', SPI: 'txn', '1-Wire': 'txn' };
const VIEW_LABEL = { timeline: 'Timeline', packets: 'Packets', terminal: 'Text', ids: 'IDs', dmx: 'Universe', leds: 'LEDs', txn: 'Transactions', stats: 'Statistics' };
const PROTO_ICON = { UART: 'TX RX', I2C: 'SDA SCL', SPI: 'CLK DAT', CAN: 'H L', 'CAN FD': 'H L', LIN: 'LIN', Modbus: 'RTU', DMX512: 'DMX', WS2812: 'LED', '1-Wire': '1W' };

function viewsFor(result) {
  const v = ['timeline', 'packets'], special = result && PROTO_VIEW[result.protocol];
  if (special) v.splice(1, 0, special);
  v.push('stats');
  return v;
}

export const busdecWidget = {
  label: 'Bus decoder', units: { w: 16, h: 10 }, minW: 420, minH: 280,
  create(ctx) {
    const S = ctx.state, hub = ctx.hub;
    for (const [k, v] of Object.entries(DEFAULTS)) if (S[k] === undefined) S[k] = v;
    let userChose = !!S.userChose, lastProto = null, frame = null, det = null, result = null, rows = [], shown = [], sel = null, hover = null, view0 = null, pending = null, lastDecode = 0, dragging = null;
    const canIds = new CanIdTable(), dmxUni = new DmxUniverse();

    const protoSel = select([['auto', 'Auto detect'], ...PROTOCOLS.map((p) => [p, p])], S.proto, (v) => { S.proto = v; result = null; ctx.changed(); decode(); }, { title: 'Recognise the bus automatically or force one decoder' });
    const chSel = select([['auto', 'CH1 + CH2'], ['ch1', 'CH1 only'], ['ch2', 'CH2 only']], S.ch, (v) => { S.ch = v; ctx.changed(); decode(); }, { title: 'Channels the decoders may use. I2C and SPI need both.' });
    const followTog = toggle('Follow live', S.follow, (v) => { S.follow = v; ctx.changed(); if (v && hub.frame) onFrame(hub.frame); }, { title: 'Decode every new record. Off keeps the record you see.' });
    const stopTog = toggle('Stop on match', S.stopOnHit, (v) => { S.stopOnHit = v; ctx.changed(); }, { title: 'Stop following when a new record has a packet that matches the filter of the Packets view' });
    const exportSel = el('select', { class: 'bus-export', title: 'Export the decoded packets', 'aria-label': 'Export' }, el('option', { value: '', textContent: 'Export ...' }), el('option', { value: 'csv', textContent: 'Packets (CSV)' }), el('option', { value: 'json', textContent: 'Packets and fields (JSON)' }), el('option', { value: 'vcd', textContent: 'Bits (VCD, sigrok / PulseView)' }));
    exportSel.addEventListener('change', () => { doExport(exportSel.value); exportSel.value = ''; });
    const toolbar = el('div', { class: 'wtools' }, protoSel, chSel, followTog, stopTog, el('span', { class: 'win-spacer' }), exportSel);

    const card = el('div', { class: 'bus-card' });
    const tabs = el('div', { class: 'bus-tabs', attrs: { role: 'tablist' } });
    const stage = el('div', { class: 'bus-stage' });
    const detail = el('div', { class: 'bus-detail' });
    const root = el('div', { class: 'busdec-widget' }, toolbar, card, tabs, stage, detail);

    const pickPacket = (i) => { select_(i, null); };
    const views = {
      timeline: makeTimeline(), packets: makePackets(),
      terminal: terminalView(S, ctx), ids: idTableView(S, ctx, canIds), dmx: dmxView(S, ctx, dmxUni), leds: ledView(S, ctx), txn: txnView(S, ctx, pickPacket), stats: makeStats(),
    };
    let active = null;

    const curView = () => { const l = viewsFor(result); return l.includes(S.view) ? S.view : l[0]; };   // the chosen tab if this bus has it, else the timeline
    function setView(name) { S.view = name; syncView(); ctx.changed(); }
    function syncView() {
      const v = curView();
      if (active !== v) { if (active) views[active].el.remove(); active = v; stage.append(views[v].el); }
      paintTabs(); updateView();
    }
    function updateView() { if (!active) return; const d = { result, frame, dt: frame ? frame.dt : 1e-6, S, det }; views[active].update?.(d); }
    function paintTabs() {
      const list = viewsFor(result), cur = curView();
      tabs.replaceChildren(...list.map((v) => el('button', { type: 'button', class: `bus-tab${v === cur ? ' on' : ''}`, textContent: VIEW_LABEL[v], attrs: { role: 'tab', 'aria-selected': String(v === cur) }, on: { click: () => { userChose = true; S.userChose = true; setView(v); } } })));
    }

    function decode() {
      if (!frame) { result = null; det = null; paintAll(); return; }
      const opts = { protocol: S.proto, channel: S.ch };
      det = decodeFrame(frame, opts);
      const pick = pending && det.all.find((r) => r.protocol === pending.protocol && r.source === pending.source);
      result = pick || det.best;
      lastDecode = performance.now(); pending = null;
      if (result) { rows = packetRows(result, frame.dt); view0 = null; } else rows = [];
      sel = null;
      if (!userChose && result && result.protocol !== lastProto && PROTO_VIEW[result.protocol]) S.view = PROTO_VIEW[result.protocol];   // the view that fits the bus, until the user picks a tab
      lastProto = result ? result.protocol : null;
      paintAll();
    }
    function accumulate() {
      if (!frame || !result || frame.shown) return;
            if (result.protocol === 'CAN' || result.protocol === 'CAN FD') canIds.add(result.packets, frame.dt);
      if (result.protocol === 'DMX512') { const pk = result.packets.find((p) => p.slots); if (pk) dmxUni.add(pk.slots, pk.startCode); else if (result.params.slots) dmxUni.add(result.params.slots, 0); else dmxUni.records++; }
    }
    function onFrame(f) {
      if (!S.follow && !f.shown) return;
      if (!ctx.visible()) return;
      if (!f.shown && performance.now() - lastDecode < 200) { pending = null; }
      frame = f; decode(); accumulate(); updateView();
      if (S.stopOnHit && S.filter && !f.shown && filterRows(rows, S.filter).length) { S.follow = false; followTog.classList.remove('on'); ctx.changed(); }
    }

    function paintCard() {
      if (!frame) { card.className = 'bus-card empty'; card.replaceChildren(el('div', { class: 'bus-empty' }, el('b', { textContent: 'No record yet.' }), el('span', { textContent: ' Connect the scope or use the simulator; the decoder works on the record that the scope views show.' }))); return; }
      if (!result) {
        card.className = 'bus-card empty';
        card.replaceChildren(el('div', { class: 'bus-empty' }, el('b', { textContent: 'No bus recognised in this record.' }), el('span', { textContent: ' Check the time base (at least 4 samples per bit), the trigger on the first edge, and that the signal swings 0.8 division or more. You can also choose the protocol by hand.' })));
        return;
      }
      const r = result, st = busStats(r, frame), pc = Math.round(r.confidence * 100), cls = r.confidence >= 0.8 ? 'good' : r.confidence >= 0.5 ? 'fair' : 'weak';
      card.className = `bus-card ${cls}`;
      const p = r.params, facts = [];
      const rate = p.bitrate || p.baud || p.sclHz || p.clockHz || (p.bitNs ? 1e9 / p.bitNs : null);
      if (r.protocol === 'CAN FD') facts.push(['Rate', `${formatSI(p.bitrate, 'bit/s', 3)} / ${formatSI(p.dataRate || p.bitrate, 'bit/s', 3)}`]);
      else if (rate && r.protocol !== '1-Wire') facts.push(['Rate', r.protocol === 'I2C' || r.protocol === 'SPI' ? formatFreqSI(rate, 3) : formatSI(rate, r.protocol === 'UART' || r.protocol === 'Modbus' || r.protocol === 'LIN' ? 'Bd' : 'bit/s', 3)]);
      facts.push(['Source', r.source === 'pair' ? 'CH1 + CH2' : r.source.toUpperCase()], ['Packets', String(st.packets)], ['Errors', `${st.errors}${st.packets ? ` (${st.errorPct.toFixed(0)} %)` : ''}`], ['Bus load', `${st.busLoadPct.toFixed(0)} %`]);
      const alts = det.all.filter((x) => x !== r && x.confidence >= 0.3).slice(0, 4);
      card.replaceChildren(
        el('div', { class: 'bus-id' }, el('div', { class: 'bus-ico', textContent: PROTO_ICON[r.protocol] || r.protocol }), el('div', { class: 'bus-name' }, el('b', { textContent: r.protocol }), el('small', { textContent: r.variant || '' }))),
        el('div', { class: 'bus-conf', title: `Confidence ${pc} % (a ranking score, not a probability)` }, el('div', { class: 'bus-bar' }, el('i', { style: { width: `${pc}%` } })), el('small', { textContent: `${pc} %  ${cls === 'good' ? 'recognised' : cls === 'fair' ? 'probable' : 'possible'}` })),
        el('dl', { class: 'bus-facts' }, ...facts.flatMap(([k, v]) => [el('dt', { textContent: k }), el('dd', { textContent: v, class: k === 'Errors' && st.errors ? 'bad' : '' })])),
        el('div', { class: 'bus-why' }, el('span', { textContent: r.reasons[0] || '' }), r.partial ? el('span', { class: 'warn', textContent: ' Record cuts the message.' }) : null, ...(r.notes.slice(0, 2).map((n) => el('small', { class: 'muted', textContent: ` ${n}` }))),
          alts.length ? el('div', { class: 'bus-alts' }, el('small', { class: 'muted', textContent: 'Also: ' }), ...alts.map((a) => el('button', { type: 'button', class: 'bus-alt', textContent: `${a.protocol} ${Math.round(a.confidence * 100)} %${a.source !== 'pair' ? ` ${a.source.toUpperCase()}` : ''}`, title: 'Show this reading instead', on: { click: () => { pending = { protocol: a.protocol, source: a.source }; if (S.proto === 'auto') { det.best = a; result = a; rows = packetRows(result, frame.dt); sel = null; view0 = null; paintAll(); } else { S.proto = a.protocol; protoSel.value = a.protocol; decode(); } } } }))) : null));
    }

    function paintAll() { paintCard(); syncView(); paintDetail(); }

    function select_(pi, fi) {
      if (!result || pi === null || !result.packets[pi]) { sel = null; hub.setMark(null); paintDetail(); redraw(); return; }
      sel = { pi, fi };
      const p = result.packets[pi], f = fi !== null && fi !== undefined ? p.fields[fi] : null, a = f ? f : p;
      hub.setMark({ s0: a.s, s1: a.e, label: f ? `${p.kind} ${f.name} ${f.text}` : `${p.kind} ${p.summary}`.slice(0, 40) });
      hub.jump({ s0: a.s, s1: a.e });
      paintDetail(); redraw();
    }
    function redraw() { views.timeline.draw?.(); views.packets.paintSel?.(); }

    function paintDetail() {
      if (!result) { detail.replaceChildren(); detail.hidden = true; return; }
      detail.hidden = false;
      const dt = frame.dt;
      if (!sel) { detail.replaceChildren(el('span', { class: 'muted', textContent: `${result.packets.length} packet(s). Click a packet or a cell: the scope views scroll to it and mark it. Wheel zooms the timeline, drag moves, double click shows everything.` })); return; }
      const p = result.packets[sel.pi], f = sel.fi !== null && sel.fi !== undefined ? p.fields[sel.fi] : null;
      const kv = [];
      kv.push(['Packet', `${sel.pi + 1} of ${result.packets.length} (${p.kind})`], ['Time', `${formatTimeSI(secOf(dt, p.s), 4)} ... ${formatTimeSI(secOf(dt, p.e), 4)}, ${formatTimeSI((p.e - p.s) * dt, 3)} long`]);
      if (p.bytes.length) kv.push(['Bytes', p.bytes.map(hex2).join(' ')]);
      if (f) {
        const v = typeof f.value === 'number' && Number.isFinite(f.value) ? f.value : null;
        kv.push(['Field', `${f.name || f.kind}: ${f.text}`], ['Field time', `${formatTimeSI(secOf(dt, f.s), 4)}, ${formatTimeSI((f.e - f.s) * dt, 3)} (${Math.round(f.e - f.s)} samples)`]);
        if (v !== null && v >= 0 && v < 2 ** 32 && !['pixel'].includes(f.kind)) kv.push(['Value', `hex 0x${v.toString(16).toUpperCase()}   dec ${v}   bin ${v.toString(2).padStart(Math.min(32, Math.max(4, Math.ceil(Math.log2(v + 1)))), '0')}${v >= 32 && v < 127 ? `   ascii '${String.fromCharCode(v)}'` : ''}`]);
        if (f.err) kv.push(['Problem', f.err]); if (f.warn) kv.push(['Note', f.warn]);
      } else p.summary && kv.push(['Summary', p.summary]);
      if (p.errors.length) kv.push(['Errors', p.errors.join('; ')]);
      detail.replaceChildren(el('dl', { class: 'bus-dl' }, ...kv.flatMap(([k, v]) => [el('dt', { textContent: k }), el('dd', { textContent: v, class: k === 'Errors' || k === 'Problem' ? 'bad' : '' })])));
    }

    function makeTimeline() {
      const canvas = el('canvas', { class: 'bus-canvas', attrs: { tabindex: '0', 'aria-label': 'Decoded bus timeline. Wheel zooms, drag moves, click selects a field.' } });
      const wrap = el('div', { class: 'bus-view bus-tlwrap' }, canvas);
      let geo = { x0: 0, w: 1, laneY: [] }, cells = [];
      const lanesOf = () => {
        if (!result) return [];
        const src = result.source, labels = { ch1: 'CH1', ch2: 'CH2' };
        if (src === 'pair') {
          let n1 = 'CH1', n2 = 'CH2';
          if (result.protocol === 'I2C') { n1 = result.params.sdaIs === 0 ? 'SDA' : 'SCL'; n2 = result.params.sdaIs === 0 ? 'SCL' : 'SDA'; }
          else if (result.protocol === 'SPI') { n1 = result.params.clkIs === 0 ? 'CLK' : 'DATA'; n2 = result.params.clkIs === 0 ? 'DATA' : 'CLK'; }
          else if (result.protocol === 'CAN' || result.protocol === 'CAN FD') { n1 = 'CAN_H'; n2 = 'CAN_L'; }
          return [{ ch: 0, name: n1 }, { ch: 1, name: n2 }];
        }
        return [{ ch: src === 'ch2' ? 1 : 0, name: labels[src] || 'CH1' }];
      };
      const extent = () => {
        if (view0) return view0;
        if (!result || !result.packets.length) return { a: 0, b: frame ? frame.n : 4064 };
        let a = Infinity, b = -Infinity;
        for (const p of result.packets) { a = Math.min(a, p.s); b = Math.max(b, p.e); }
        const m = Math.max(10, (b - a) * 0.03);
        return { a: Math.max(0, a - m), b: Math.min(frame.n, b + m) };
      };
      function draw() {
        if (active !== 'timeline' || !frame) return;
        const { g, w, h } = prepCanvas(canvas), cs = getComputedStyle(root);
        const fg = cs.getPropertyValue('--fg').trim(), mute = cs.getPropertyValue('--mute').trim(), line = cs.getPropertyValue('--line').trim(), field = cs.getPropertyValue('--field').trim(), bad = cs.getPropertyValue('--bad').trim(), c1 = cs.getPropertyValue('--c1').trim(), c2 = cs.getPropertyValue('--c2').trim();
        g.fillStyle = field; g.fillRect(0, 0, w, h);
        if (!result) { g.fillStyle = mute; g.font = '13px system-ui'; g.textAlign = 'center'; g.fillText('Nothing decoded.', w / 2, h / 2); return; }
        const ext = extent(), L = 52, R = 8, pw = w - L - R, span = ext.b - ext.a, X = (s) => L + (s - ext.a) / span * pw;
        const lanes = lanesOf(), laneH = clamp((h - 18 - 86) / Math.max(1, lanes.length), 36, 150);
        geo = { x0: L, w: pw, a: ext.a, b: ext.b, laneY: [] }; cells = [];
        g.font = '11px ui-monospace, Menlo, Consolas, monospace'; g.textBaseline = 'middle';
        const dt = frame.dt, tick = niceTick(span * dt / Math.max(2, pw / 110));
        g.strokeStyle = line; g.fillStyle = mute; g.textAlign = 'center';
        for (let t = Math.ceil(secOf(dt, ext.a) / tick) * tick; t <= secOf(dt, ext.b); t += tick) { const x = X(t / dt + TRIG_INDEX); g.beginPath(); g.moveTo(Math.round(x) + 0.5, 14); g.lineTo(Math.round(x) + 0.5, h); g.globalAlpha = 0.35; g.stroke(); g.globalAlpha = 1; g.fillText(formatTimeSI(t, 3), x, 7); }
        let y = 18;
        for (const ln of lanes) {
          const counts = frame.ch[ln.ch].counts, col = ln.ch ? c2 : c1, top = y + 3, bot = y + laneH - 3;
          geo.laneY.push(y);
          let mn = 127, mx = -128; for (let i = Math.max(0, Math.floor(ext.a)); i < Math.min(counts.length, Math.ceil(ext.b)); i++) { if (counts[i] < mn) mn = counts[i]; if (counts[i] > mx) mx = counts[i]; }
          if (mx - mn < 4) { mn -= 2; mx += 2; }
          const Y = (c) => bot - (c - mn) / (mx - mn) * (bot - top);
          g.fillStyle = mute; g.textAlign = 'right'; g.fillText(ln.name, L - 6, y + laneH / 2);
          g.strokeStyle = col; g.lineWidth = 1.3; g.beginPath();
          const spp = span / pw;
          if (spp > 1.2) { let first = true; for (let c = 0; c < pw; c++) { const a = Math.floor(ext.a + c * spp), b = Math.max(a + 1, Math.floor(ext.a + (c + 1) * spp)); let lo = 127, hi = -128; for (let i = Math.max(0, a); i < Math.min(counts.length, b); i++) { if (counts[i] < lo) lo = counts[i]; if (counts[i] > hi) hi = counts[i]; } if (lo <= hi) { if (first) { g.moveTo(L + c + 0.5, Y(hi)); first = false; } else g.lineTo(L + c + 0.5, Y(hi)); g.lineTo(L + c + 0.5, Y(lo)); } } }
          else { for (let i = Math.max(0, Math.floor(ext.a) - 1); i <= Math.min(counts.length - 1, Math.ceil(ext.b) + 1); i++) { if (i === Math.max(0, Math.floor(ext.a) - 1)) g.moveTo(X(i), Y(counts[i])); else g.lineTo(X(i), Y(counts[i])); } }
          g.stroke();
          y += laneH;
        }
        const pl = y + 2, plH = 18, fl = pl + plH + 3, flH = 30, bl = fl + flH + 3, blH = 22;
        g.save(); g.beginPath(); g.rect(L, 14, pw, h); g.clip();
        result.packets.forEach((p, pi) => {
          const xa = X(p.s), xb = Math.max(X(p.e), xa + 2);
          if (xb < L || xa > L + pw) return;
          const isSel = sel && sel.pi === pi;
          g.fillStyle = p.errors.length ? bad : '#4f8cff'; g.globalAlpha = isSel ? 0.95 : 0.45; g.fillRect(xa, pl, xb - xa, plH); g.globalAlpha = 1;
          if (xb - xa > 40) { g.fillStyle = '#fff'; g.textAlign = 'left'; g.save(); g.beginPath(); g.rect(xa, pl, xb - xa, plH); g.clip(); g.fillText(p.summary.replace(/\\n/g, '⏎').slice(0, 80), xa + 4, pl + plH / 2 + 0.5); g.restore(); }
          p.fields.forEach((f, fi) => {
            const fa = X(f.s), fb = Math.max(X(f.e), fa + 1.5);
            if (fb < L || fa > L + pw) return;
            const col = f.kind === 'pixel' && f.color ? `rgb(${f.color.r},${f.color.g},${f.color.b})` : (KIND_COL[f.kind] || '#2fb37c'), fsel = sel && sel.pi === pi && sel.fi === fi, hov = hover && hover.pi === pi && hover.fi === fi;
            g.fillStyle = f.err ? bad : col; g.globalAlpha = fsel ? 1 : hov ? 0.85 : 0.55; g.fillRect(fa + 0.5, fl, Math.max(1, fb - fa - 1), flH); g.globalAlpha = 1;
            if (f.err) { g.strokeStyle = bad; g.lineWidth = 2; g.strokeRect(fa + 1, fl + 1, Math.max(1, fb - fa - 2), flH - 2); }
            if (fsel) { g.strokeStyle = fg; g.lineWidth = 2; g.strokeRect(fa + 1, fl + 1, Math.max(1, fb - fa - 2), flH - 2); }
            if (fb - fa > 16) { const txt = fb - fa > 60 && f.name && f.kind !== 'data' && f.kind !== 'slot' && f.kind !== 'pixel' ? `${f.name} ${f.text}` : f.text; g.fillStyle = '#fff'; g.textAlign = 'center'; g.save(); g.beginPath(); g.rect(fa, fl, fb - fa, flH); g.clip(); g.fillText(txt, (fa + fb) / 2, fl + flH / 2 + 0.5); g.restore(); }
            if (f.err || f.warn) { g.fillStyle = f.err ? bad : '#e5b34a'; g.beginPath(); g.moveTo(fa + 1, fl - 1); g.lineTo(fa + 9, fl - 1); g.lineTo(fa + 1, fl - 9); g.fill(); }
            cells.push({ pi, fi, a: fa, b: fb, f, p });
          });
        });
        const bitW = result.bits.length ? (result.bits[0].e - result.bits[0].s) / span * pw : 0;
        if (result.bits.length && bitW >= 5) {
          for (const b of result.bits) {
            const xa = X(b.s), xb = X(b.e);
            if (xb < L || xa > L + pw) continue;
            const stuff = b.kind === 'stuff';
            g.fillStyle = b.v ? '#e6eaef' : '#0b0f12'; g.globalAlpha = stuff ? 0.25 : 0.8; g.fillRect(xa + 0.5, bl, Math.max(1, xb - xa - 1), blH); g.globalAlpha = 1;
            g.strokeStyle = stuff ? '#e5b34a' : line; g.lineWidth = 1; g.strokeRect(xa + 0.5, bl + 0.5, Math.max(1, xb - xa - 1), blH - 1);
            if (xb - xa > 12) { g.fillStyle = b.v ? '#111' : '#ddd'; g.textAlign = 'center'; g.fillText(stuff ? 's' : b.kind === 'start' ? 'S' : String(b.v), (xa + xb) / 2, bl + blH / 2 + 0.5); }
          }
          g.fillStyle = mute; g.textAlign = 'right'; g.restore(); g.save(); g.fillText('bits', L - 6, bl + blH / 2);
        }
        g.restore();
        g.fillStyle = mute; g.textAlign = 'right'; g.fillText('packets', L - 6, pl + plH / 2); g.fillText('fields', L - 6, fl + flH / 2);
        const tx = X(TRIG_INDEX); if (tx > L && tx < L + pw) { g.strokeStyle = '#ff9a3c'; g.globalAlpha = 0.5; g.setLineDash([3, 4]); g.beginPath(); g.moveTo(Math.round(tx) + 0.5, 14); g.lineTo(Math.round(tx) + 0.5, h); g.stroke(); g.setLineDash([]); g.globalAlpha = 1; }
        if (hover && hover.f) {
          const f = hover.f, lines = [`${f.name || f.kind}: ${f.text}`, `${formatTimeSI(secOf(dt, f.s), 3)}  (${formatTimeSI((f.e - f.s) * dt, 3)})`]; if (f.err) lines.push(f.err); else if (f.warn) lines.push(f.warn);
          g.font = '11px system-ui'; const tw = Math.max(...lines.map((t) => g.measureText(t).width)) + 12, th = lines.length * 15 + 6, bx = clamp(hover.x + 10, L, w - tw - 4), by = clamp(hover.y - th - 6, 16, h - th - 4);
          g.fillStyle = 'rgba(8,14,18,0.92)'; g.fillRect(bx, by, tw, th); g.strokeStyle = line; g.strokeRect(bx + 0.5, by + 0.5, tw, th); g.fillStyle = f.err ? bad : '#e6eaef'; g.textAlign = 'left';
          lines.forEach((t, i) => g.fillText(t, bx + 6, by + 11 + i * 15));
        }
        g.textAlign = 'left';
      }
      const niceTick = (v) => { const e = 10 ** Math.floor(Math.log10(Math.max(v, 1e-12))); return [1, 2, 5, 10].map((m) => m * e).find((x) => x >= v) || 10 * e; };
      const pos = (e) => { const r = canvas.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
      const cellAt = (p) => cells.slice().reverse().find((c) => p.x >= c.a && p.x <= c.b && p.y >= 0 && p.y <= canvas.clientHeight && fieldBand(p.y));
      const fieldBand = (y) => { const yy = geo.laneY.length ? geo.laneY[geo.laneY.length - 1] : 18; return y >= yy && y < canvas.clientHeight; };
      canvas.addEventListener('pointermove', (e) => {
        const p = pos(e);
        if (dragging) { const ext = extent(), dx = (p.x - dragging.x) / geo.w * (dragging.b - dragging.a); view0 = { a: dragging.a - dx, b: dragging.b - dx }; clampView(); draw(); return; }
        const c = cellAt(p); hover = c ? { pi: c.pi, fi: c.fi, f: c.f, x: p.x, y: p.y } : null; canvas.style.cursor = c ? 'pointer' : 'grab'; draw();
      });
      canvas.addEventListener('pointerleave', () => { hover = null; draw(); });
      canvas.addEventListener('pointerdown', (e) => { canvas.focus({ preventScroll: true }); const p = pos(e), ext = extent(); dragging = { x: p.x, a: ext.a, b: ext.b, moved: false, p }; canvas.setPointerCapture(e.pointerId); });
      canvas.addEventListener('pointerup', (e) => {
        const p = pos(e);
        if (dragging && Math.abs(p.x - dragging.p.x) < 4) { const c = cellAt(p); if (c) select_(c.pi, c.fi); else { const pk = result && result.packets.findIndex((q) => { const xa = geo.x0 + (q.s - geo.a) / (geo.b - geo.a) * geo.w, xb = geo.x0 + (q.e - geo.a) / (geo.b - geo.a) * geo.w; return p.x >= xa && p.x <= xb; }); select_(pk >= 0 ? pk : null, null); } }
        dragging = null;
      });
      canvas.addEventListener('dblclick', () => { view0 = null; draw(); });
      canvas.addEventListener('wheel', (e) => {
        e.preventDefault(); const p = pos(e), ext = extent(), f = Math.exp(Math.sign(e.deltaY) * Math.min(120, Math.abs(e.deltaY)) * 0.002), s = ext.a + (p.x - geo.x0) / geo.w * (ext.b - ext.a);
        const span = clamp((ext.b - ext.a) * f, 20, frame ? frame.n : 4064); view0 = { a: s - (p.x - geo.x0) / geo.w * span, b: s + (geo.x0 + geo.w - p.x) / geo.w * span }; clampView(); draw();
      }, { passive: false });
      canvas.addEventListener('keydown', (e) => {
        if (!result) return; const n = result.packets.length;
        if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') { e.preventDefault(); const d = e.key === 'ArrowRight' ? 1 : -1; if (!sel) return select_(0, null); const p = result.packets[sel.pi]; if (sel.fi !== null && sel.fi !== undefined && e.shiftKey) { const fi = clamp(sel.fi + d, 0, p.fields.length - 1); select_(sel.pi, fi); } else select_(clamp(sel.pi + d, 0, n - 1), null); }
        else if (e.key === 'Escape') select_(null, null);
      });
      function clampView() { if (!view0 || !frame) return; const span = view0.b - view0.a; if (view0.a < 0) { view0.a = 0; view0.b = span; } if (view0.b > frame.n) { view0.b = frame.n; view0.a = frame.n - span; } }
      const stop = onResize(canvas, draw);
      return { el: wrap, update: draw, draw, destroy: stop };
    }

    function makePackets() {
      const filter = el('input', { type: 'text', class: 'bus-filter', value: S.filter, placeholder: 'Search: id=0x123  addr=0x48  byte=AA  text=hello  err  or any word', 'aria-label': 'Filter or search the packets', title: 'Terms are combined with AND: id=0x123, addr=0x48, byte=DE AD, text=ack, dir=r, err, ok, or plain words' });
      const errT = toggle('Errors only', S.errOnly, (v) => { S.errOnly = v; ctx.changed(); paint(); });
      const count = el('span', { class: 'muted bus-count' });
      const body = el('tbody');
      const head = ['#', 'Time', 'ID / addr', 'Dir', 'Len', 'Data (hex)', 'Text / meaning', 'Result'];
      const table = el('table', { class: 'bus-table bus-pk' }, el('thead', {}, el('tr', {}, ...head.map((t) => el('th', { textContent: t })))), body);
      const wrap = el('div', { class: 'bus-view' }, el('div', { class: 'wtools' }, filter, errT, count, el('span', { class: 'win-spacer' }), button('CSV', () => doExport('csv'), { title: 'Save the listed packets as CSV' })), el('div', { class: 'bus-scroll' }, table));
      filter.addEventListener('input', () => { S.filter = filter.value; ctx.changed(); paint(); });
      function paint() {
        if (!result) { body.replaceChildren(el('tr', {}, el('td', { colSpan: 8, class: 'muted', textContent: 'No packets.' }))); count.textContent = ''; return; }
        shown = filterRows(rows, S.filter); if (S.errOnly) shown = shown.filter((r) => !r.ok);
        count.textContent = `${shown.length} of ${rows.length}`;
        body.replaceChildren(...shown.slice(0, 600).map((r) => {
          const tr = el('tr', { class: `${r.ok ? '' : 'err'}${sel && sel.pi === r.n - 1 ? ' sel' : ''}`, dataset: { n: String(r.n) }, on: { click: () => select_(r.n - 1, null) } },
            el('td', { class: 'num', textContent: String(r.n) }), el('td', { class: 'num', textContent: formatTimeSI(r.t, 3) }), el('td', { class: 'mono', textContent: r.id }), el('td', { textContent: r.dir }), el('td', { class: 'num', textContent: String(r.len) }),
            el('td', { class: 'mono bus-hexcell', textContent: r.bytes || r.summary, title: r.summary }), el('td', { class: 'mono', textContent: (['modbus', 'lin', '1wire'].includes(r.kind) ? r.summary : r.text).slice(0, 70), title: r.summary }), el('td', { class: r.ok ? 'okc' : 'bad', textContent: r.ok ? 'ok' : r.errors }));
          return tr;
        }));
        if (shown.length > 600) body.append(el('tr', {}, el('td', { colSpan: 8, class: 'muted', textContent: `${shown.length - 600} more: narrow the filter.` })));
        if (!shown.length) body.append(el('tr', {}, el('td', { colSpan: 8, class: 'muted', textContent: rows.length ? 'No packet matches the filter.' : 'No packets.' })));
      }
      return { el: wrap, update: paint, paintSel() { for (const tr of body.children) tr.classList.toggle('sel', !!sel && tr.dataset.n === String(sel.pi + 1)); } };
    }

    function makeStats() {
      const wrap = el('div', { class: 'bus-view bus-stats' });
      return {
        el: wrap, update() {
          if (!result) { wrap.replaceChildren(el('div', { class: 'muted bus-pad', textContent: 'Nothing decoded.' })); return; }
          const st = busStats(result, frame), kv = [['Packets', st.packets], ['Packets with errors', `${st.errors} (${st.errorPct.toFixed(1)} %)`], ['Data bytes', st.bytes], ['Bus load in this record', `${st.busLoadPct.toFixed(1)} % of ${formatTimeSI(st.recordMs / 1e3, 3)}`],
            ['First packet', st.firstT === null ? '-' : formatTimeSI(st.firstT, 3)], ['Bit rate', st.bitrate ? formatSI(st.bitrate, '', 4) : '-'], ['Confidence', `${(result.confidence * 100).toFixed(0)} %`]];
          const errs = Object.entries(st.errorTypes);
          const reasons = result.reasons.concat(result.notes);
          wrap.replaceChildren(el('dl', { class: 'bus-dl bus-pad' }, ...kv.flatMap(([k, v]) => [el('dt', { textContent: k }), el('dd', { textContent: String(v) })])),
            el('div', { class: 'bus-pad' }, el('h5', { textContent: 'Error counters' }), errs.length ? el('ul', {}, ...errs.map(([k, n]) => el('li', {}, el('span', { class: 'bad', textContent: k }), ` x ${n}`))) : el('span', { class: 'okc', textContent: 'No errors in this record.' }),
              el('h5', { textContent: 'Why this reading' }), el('ul', {}, ...reasons.map((r) => el('li', { textContent: r })))));
        },
      };
    }

    function doExport(kind) {
      if (!result || !frame) { hub.emit('toast', { kind: 'warn', text: 'Nothing decoded to export.' }); return; }
      const stem = `opentrace-${result.protocol.toLowerCase().replace(/[^a-z0-9]+/g, '')}`;
      if (kind === 'csv') downloadBlob(`${stem}.csv`, rowsToCsv(S.filter || S.errOnly ? (shown.length ? shown : rows) : rows), 'text/csv');
      else if (kind === 'json') downloadBlob(`${stem}.json`, `${JSON.stringify(resultToJson(result, frame), null, 1)}\n`, 'application/json');
      else if (kind === 'vcd') downloadBlob(`${stem}.vcd`, toVcd(result, frame, det ? det.preps : {}), 'text/plain');
    }

    ctx.on('frame', onFrame);
    ctx.on('conn', (c) => { if (!c.connected && !hub.frame) { frame = null; result = null; det = null; rows = []; canIds.reset(); dmxUni.reset(); paintAll(); } });
    if (hub.frame) { frame = hub.frame; decode(); accumulate(); } else paintAll();
    syncView();
    return {
      el: root, refresh() { paintAll(); },
      exportCsv() { return result ? { name: 'bus-packets.csv', text: rowsToCsv(rows) } : null },
      destroy() { for (const v of Object.values(views)) v.destroy?.(); },
      // used by the tests and the screenshots
      api: { get result() { return result; }, select: select_, setView: (v) => { userChose = true; setView(v); }, decode },
    };
  },
};
