// Front panel: the operating panel of the scope as a clickable SVG with all keys and knobs under the firmware's names (js/frontpanel.js).
// A click is a key press, the mouse wheel turns a knob; keys go out as CONFIG / vertical-stage changes or a plain UI_KEY press. Nothing is sent
// until "Enable control" is ticked. The LEDs are derived from STATUS (the scope does not report its LED register).
// The SCREEN area shows the real screen picture (Experimental, link command 0x66, js/screenshot.js): live at a chosen rate, only while visible,
// with a pause switch and "Save screenshot". Clicking the picture does nothing: the scope's screen has no touch input.
import { el, select, toggle, button } from '../ui.js';
import { ScreenFeed, rgb565ToRgba, SCREEN_W, SCREEN_H, SCREEN_RAW_BYTES, OLD_FIRMWARE_TEXT } from '../screenshot.js';
import { downloadData, dateStamp } from '../export.js';
import { PANEL_KEY, KNOBS, LEDS, ledStates, runKey, knobKey } from '../frontpanel.js';
import { explainUsbError } from '../errors.js';
import { VerticalError } from '../vertical.js';

const NS = 'http://www.w3.org/2000/svg';
const sv = (tag, attrs = {}, ...kids) => { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, String(v)); for (const c of kids) if (c) e.append(c); return e; };
const svt = (tag, attrs, text) => { const e = sv(tag, attrs); e.textContent = text; return e; };

// layout in a 1000 x 350 picture (the F keys are a row of their own under the screen; positions below are those of the groups before they are moved into place): [name, label, x, y, w, h]; the label may have two lines separated by "|"
const KEYS = [
  ['FN-0', 'F0', 584, 24, 56, 28], ['FN-1', 'F1', 584, 76, 56, 28], ['FN-2', 'F2', 584, 124, 56, 28], ['FN-3', 'F3', 584, 172, 56, 28], ['FN-4', 'F4', 584, 220, 56, 28], ['FN-5', 'F5', 584, 268, 56, 28],
  ['FN-6', 'F6|MODE', 584, 318, 56, 32], ['FN-7', 'F7', 650, 24, 36, 28],
  ['MENU-SR', 'REF', 706, 52, 120, 28], ['MENU-MEASURE', 'MEASURE', 836, 52, 120, 28], ['MENU-ACQUIRE', 'ACQUIRE', 706, 88, 120, 28], ['MENU-UTILITY', 'UTILITY', 836, 88, 120, 28],
  ['MENU-CURSOR', 'CURSOR', 706, 124, 120, 28], ['MENU-DISPLAY', 'DISPLAY', 836, 124, 120, 28],
  ['CT-AUTOSET', 'AUTO|SET', 706, 190, 120, 32], ['CT-RS', 'RUN|STOP', 836, 190, 120, 32], ['CT-SINGLESEQ', 'SINGLE', 706, 230, 120, 28], ['CT-HELP', 'HELP', 836, 230, 120, 28],
  ['CT-DS', 'DEFAULT|SETUP', 706, 266, 120, 32], ['CT-STU', 'SAVE|TO USB', 836, 266, 120, 32],
  ['VT-CH1-MENU', 'CH1', 24, 396, 76, 28], ['VT-CH2-MENU', 'CH2', 254, 396, 76, 28], ['VT-MATH-MENU', 'MATH', 168, 396, 66, 28],
  ['HZ-MENU', 'HORI|MENU', 476, 398, 76, 32], ['TG-MENU', 'TRIG|MENU', 676, 398, 76, 32], ['TG-PHALF', '50 %', 676, 436, 76, 26], ['TG-FORCE', 'FORCE', 676, 468, 76, 26], ['TG-PROBECHECK', 'PROBE|CHECK', 676, 500, 76, 32],
];
// knobs: [id, cx, cy, r, ledClass]
const KNOB_POS = { 'ch1-vb': [52, 484, 28], 'ch1-pos': [134, 484, 28], 'ch2-vb': [282, 484, 28], 'ch2-pos': [364, 484, 28], 'hz-tb': [514, 484, 28], 'hz-pos': [596, 484, 28], 'tg-level': [818, 450, 28], v0: [926, 450, 32] };
const GROUPS = [['VERTICAL', 14, 366, 396, 186], ['HORIZONTAL', 466, 366, 196, 186], ['TRIGGER', 666, 366, 100, 186]];

export const frontpanelWidget = {
  label: 'Front panel', units: { w: 14, h: 10 }, minW: 360, minH: 260,
  create(ctx) {
    const hub = ctx.hub;
    const msg = el('div', { class: 'fp-msg', attrs: { role: 'status', 'aria-live': 'polite' } });
    const enable = el('input', { type: 'checkbox', id: `fen-${ctx.id}` });
    enable.addEventListener('change', () => hub.setControlEnabled(enable.checked));
    const enableRow = el('label', { class: 'ctl-enable fp-enable', htmlFor: enable.id }, enable, el('span', { textContent: 'Enable control' }),
      el('small', { class: 'muted', textContent: 'keys and knobs send nothing until this is ticked' }));
    const svg = sv('svg', { viewBox: '0 0 1000 350', class: 'fp-svg', role: 'group', 'aria-label': 'Front panel of the scope. Click a key to press it, turn the mouse wheel over a knob to turn it.', preserveAspectRatio: 'xMidYMid meet' });
    const svgF = sv('svg', { viewBox: '0 0 800 44', class: 'fp-svg-f', role: 'group', 'aria-label': 'Function keys F0 to F7 under the screen', preserveAspectRatio: 'xMidYMid meet' });
    svgF.append(sv('rect', { class: 'fp-body', x: 1, y: 1, width: 798, height: 42, rx: 8 }));
    // the panel is drawn in four groups that are moved into place: menu keys, control keys, LEDs and the lower boxes (vertical, horizontal, trigger)
    const gMenu = sv('g', { transform: 'translate(-692 -20)' }), gCtl = sv('g', { transform: 'translate(-430 -160)' }), gLed = sv('g', { transform: 'translate(-146 -264)' }), gBot = sv('g', { transform: 'translate(0 -210)' });
    const groupFor = (name) => (name.startsWith('MENU-') ? gMenu : name.startsWith('CT-') ? gCtl : gBot);
    // the screen is a canvas of 800 x 480 device pixels in its own box (zoom: fit, 1:1, 2x), the function keys sit right under it like on the scope, the rest of the panel below
    const stage = el('div', { class: 'fp-stage' }); stage.append(svg);
    const canvas = el('canvas', { class: 'fp-canvas', width: SCREEN_W, height: SCREEN_H, attrs: { role: 'img', 'aria-label': 'The screen of the scope (Experimental picture, updated live)', title: 'The screen of the scope. Clicking it does nothing; use the keys and knobs of the panel.' } });
    const shotNote = el('div', { class: 'fp-shot-note', attrs: { role: 'status', 'aria-live': 'polite' } });
    const shotInfo = el('span', { class: 'fp-shot-info muted', attrs: { 'aria-live': 'off' } });
    const S = ctx.state; if (typeof S.rate !== 'number') S.rate = 1; if (typeof S.paused !== 'boolean') S.paused = false; if (!['fit', '1', '2'].includes(S.zoom)) S.zoom = 'fit';
    const zoomSel = select([['fit', 'Fit'], ['1', '1:1'], ['2', '2x']], S.zoom, (v) => { S.zoom = v; applyZoom(); ctx.changed(); }, { attrs: { 'aria-label': 'size of the screen picture' }, title: '1:1 = one pixel of the picture per pixel of the page (sharp); 2x doubles it; Fit fills the width' });
    const screenCol = el('div', { class: 'fp-screen-col' }, el('div', { class: 'fp-shot' }, canvas, shotNote), svgF);
    const scroll = el('div', { class: 'fp-scroll' }, screenCol, stage);
    function applyZoom() {
      const z = S.zoom; scroll.dataset.zoom = z;
      const w = z === 'fit' ? '100%' : `${SCREEN_W * +z}px`;
      screenCol.style.width = w; stage.style.width = z === '2' ? '100%' : w; stage.style.maxWidth = z === '2' ? `${SCREEN_W * 2}px` : '';
      canvas.style.imageRendering = z === 'fit' ? 'auto' : 'pixelated';
    }
    const pauseBtn = toggle('Pause', S.paused, (v) => { S.paused = v; feed.setPaused(v); ctx.changed(); });
    const rateSel = select([[0.5, '0.5 / s'], [1, '1 / s'], [2, '2 / s']], S.rate, (v) => { S.rate = +v; feed.setRate(+v); ctx.changed(); }, { attrs: { 'aria-label': 'pictures per second' } });
    const saveBtn = button('Save screenshot', () => saveShot(), { disabled: true, title: 'Saves the picture shown as a PNG (800 x 480)' });
    const retryBtn = button('Try again', () => feed.retry(), { hidden: true });
    const shotBar = el('div', { class: 'fp-shot-bar' }, el('strong', { textContent: 'Screen' }), el('span', { class: 'fp-badge', textContent: 'Experimental', title: 'Link command 0x66 of newer versions of otd' }), pauseBtn, el('label', { class: 'fp-rate' }, 'rate ', rateSel), el('label', { class: 'fp-rate' }, 'size ', zoomSel), saveBtn, retryBtn, shotInfo);
    const root = el('div', { class: 'frontpanel-widget' }, enableRow, shotBar, scroll, msg, el('div', { class: 'fp-legend muted' },
      el('span', { class: 'fp-sw ok' }), ' every key is sent (hover for how)', el('span', { class: 'fp-sw no' }), ' locked until connected and enabled', el('span', { class: 'fp-sw led' }), ' LEDs follow STATUS'));

    svg.append(sv('rect', { class: 'fp-body', x: 2, y: 2, width: 996, height: 346, rx: 14 }), gMenu, gCtl, gLed, gBot);
    gMenu.append(svt('text', { class: 'fp-grp', x: 706, y: 40 }, 'MENU')); gCtl.append(svt('text', { class: 'fp-grp', x: 706, y: 180 }, 'CONTROL'));
    for (const [name, x, y, w, h] of GROUPS) { gBot.append(sv('rect', { class: 'fp-box', x, y, width: w, height: h, rx: 8 }), svt('text', { class: 'fp-grp', x: x + 10, y: y + 16 }, name)); }
    const keyEls = new Map(), knobEls = new Map(), ledEls = new Map();

    function keyNode(name, label, x, y, w, h, target) {
      const k = PANEL_KEY[name], g = sv('g', { class: 'fp-key ok', tabindex: '0', role: 'button', 'aria-label': name, 'data-key': name });
      g.append(sv('title', {}), sv('rect', { x, y, width: w, height: h, rx: 6 }));
      const lines = label.split('|');
      lines.forEach((t, i) => g.append(svt('text', { x: x + w / 2, y: y + h / 2 + (lines.length === 1 ? 4 : i === 0 ? -2 : 10), 'text-anchor': 'middle' }, t)));
      if (name === 'VT-CH1-MENU' || name === 'VT-CH2-MENU') g.dataset.ch = name === 'VT-CH1-MENU' ? '1' : '2';
      g.querySelector('title').textContent = `${name}: ${k.note}`;
      g.addEventListener('click', () => press(name));
      g.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); press(name); } });
      keyEls.set(name, g); target.append(g);
    }
    for (const [name, label, x, y, w, h] of KEYS) {
      if (name.startsWith('FN-')) keyNode(name, label, 20 + +name.slice(3) * 95, 6, 80, 32, svgF);
      else keyNode(name, label, x, y, w, h, groupFor(name));
    }

    function knobNode(kn) {
      const [cx, cy, r] = KNOB_POS[kn.id];
      const g = sv('g', { class: `fp-knob ok${kn.ch ? ` c${kn.ch}` : ''}`, 'data-knob': kn.id, role: 'group', 'aria-label': `${kn.label}${kn.ch ? ` CH${kn.ch}` : ''} knob` });
      const note = `${PANEL_KEY[kn.left].note} / ${PANEL_KEY[kn.right].note}${kn.press ? ` Click the centre: ${PANEL_KEY[kn.press].note}` : ''}`;
      g.append(svt('title', {}, `${kn.label}${kn.ch ? ` CH${kn.ch}` : ''} (${kn.left} / ${kn.right}${kn.press ? ` / ${kn.press}` : ''}): turn with the mouse wheel. ${note}`),
        sv('circle', { class: 'fp-knob-o', cx, cy, r }), sv('circle', { class: 'fp-knob-i', cx, cy, r: r - 8 }),
        sv('line', { class: 'fp-tick', x1: cx, y1: cy - r + 11, x2: cx, y2: cy - r + 3 }));
      g.append(svt('text', { class: 'fp-knob-l', x: cx, y: cy + r + 16, 'text-anchor': 'middle' }, kn.label));
      // left and right arrows turn one step (for a mouse without a wheel and for the keyboard); the centre presses the knob
      const arrow = (side) => {
        const key = side < 0 ? kn.left : kn.right, a = sv('path', { class: 'fp-arrow', d: side < 0 ? `M ${cx - r - 14} ${cy} l 9 -8 v 16 z` : `M ${cx + r + 14} ${cy} l -9 -8 v 16 z`, tabindex: '0', role: 'button', 'aria-label': `${kn.label} ${side < 0 ? 'left' : 'right'}` });
        a.append(svt('title', {}, `${key}: ${PANEL_KEY[key].note}`));
        a.addEventListener('click', (e) => { e.stopPropagation(); turn(kn, side, 1); });
        a.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); turn(kn, side, 1); } });
        return a;
      };
      g.append(arrow(-1), arrow(1));
      if (kn.press) {
        const c = sv('circle', { class: 'fp-press', cx, cy, r: r - 16, tabindex: '0', role: 'button', 'aria-label': `${kn.label} press` });
        c.append(svt('title', {}, `${kn.press}: ${PANEL_KEY[kn.press].note}`)); c.addEventListener('click', (e) => { e.stopPropagation(); press(kn.press); });
        c.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); press(kn.press); } });
        g.append(c);
      }
      g.addEventListener('wheel', (e) => { e.preventDefault(); wheel(kn, e.deltaY < 0 ? 1 : -1); }, { passive: false });
      knobEls.set(kn.id, { g, tick: g.querySelector('.fp-tick'), cx, cy, angle: 0 }); gBot.append(g);
    }
    for (const kn of KNOBS) knobNode(kn);

    LEDS.forEach((l, i) => {
      const x = 706 + i * 52, y = 344, g = sv('g', { class: `fp-led ${l.color || ''}`, 'data-led': l.id }, sv('circle', { cx: x, cy: y, r: 6 }), svt('text', { x, y: y + 20, 'text-anchor': 'middle' }, l.label));
      g.append(svt('title', {}, `${l.label} LED (mask 0x${l.mask.toString(16).padStart(2, '0')}): derived from STATUS, the scope does not report its LED register`));
      ledEls.set(l.id, g); gLed.append(g);
    });

    let working = false, wheelAcc = new Map();
    let idle = true;                                             // the message is the generic hint (it follows the state) until a key gives a result
    const say = (text, kind = '') => { idle = false; msg.className = `fp-msg ${kind}`; msg.textContent = text; };
    async function run(label, fn) {
      if (working) { say('Still working on the last key ...', 'busy'); return; }
      working = true; sync(); say(`${label} ...`, 'busy');
      try { const r = await fn(); say(r.text, r.ok ? 'ok' : 'bad'); } catch (e) {
        if (e instanceof VerticalError) say(`${e.message}${e.hint ? ` ${e.hint}` : ''}`, 'bad'); else { const ex = explainUsbError(e); say(`${ex.title}: ${ex.steps[0]}`, 'bad'); console.error(e); }
      }
      working = false; sync(); feed.nudge();                   // the screen shows what the key did soon, whatever the rate is
    }
    const press = (name) => { flash(keyEls.get(name)); return run(name, () => runKey(hub, name)); };
    const turn = (kn, dir, steps) => { const key = knobKey(kn, dir); spin(kn, dir * steps); return run(`${kn.label}${kn.ch ? ` CH${kn.ch}` : ''}`, () => runKey(hub, key, { steps })); };
    function wheel(kn, dir) {                                    // notches are summed for 200 ms, then sent as one action
      const key = knobKey(kn, dir);
      const w = wheelAcc.get(kn.id) || { sum: 0, t: null };
      w.sum += dir; spin(kn, dir); clearTimeout(w.t);
      w.t = setTimeout(() => { const n = w.sum; w.sum = 0; if (n) turn(kn, Math.sign(n), Math.abs(n)); }, 200);
      wheelAcc.set(kn.id, w);
    }
    function spin(kn, d) { const k = knobEls.get(kn.id); k.angle += d * 24; k.tick.setAttribute('transform', `rotate(${k.angle} ${k.cx} ${k.cy})`); }
    function flash(g) { if (!g) return; g.classList.add('hit'); setTimeout(() => g.classList.remove('hit'), 160); }

    const g2 = canvas.getContext('2d'); let img = null, shown = null, lastMs = 0;
    const feed = new ScreenFeed({
      fetch: async () => { const t0 = performance.now(); const f = await hub.scope.screen({ rle: true }); lastMs = performance.now() - t0; return f; },
      visible: () => ctx.visible() && rootVisible && !document.hidden,
      rate: S.rate,
      onFrame: (f) => {
        img = img || g2.createImageData(SCREEN_W, SCREEN_H); rgb565ToRgba(f.rgb565, img.data); g2.putImageData(img, 0, 0); shown = f;
        shotNote.textContent = ''; shotNote.hidden = true; saveBtn.disabled = false;
        shotInfo.textContent = `${f.info.bytes} of ${SCREEN_RAW_BYTES} bytes (${Math.round(100 * f.info.bytes / SCREEN_RAW_BYTES)} %) in ${f.info.requests} request${f.info.requests > 1 ? 's' : ''}, ${Math.round(lastMs)} ms${hub.sim ? ', simulated picture' : ''}`;
      },
      onState: (st, detail) => {
        retryBtn.hidden = !(st === 'unsupported' || st === 'error');
        if (st === 'unsupported') { shotNote.textContent = OLD_FIRMWARE_TEXT; shotNote.hidden = false; shotInfo.textContent = ''; }
        else if (st === 'error') { shotNote.textContent = shown ? '' : `No picture yet: ${detail}`; shotNote.hidden = !!shown; shotInfo.textContent = `last request failed: ${detail}`; }
        else if (st === 'paused') shotInfo.textContent = shown ? 'paused (the picture is not current)' : 'paused';
        else if (st === 'hidden') shotInfo.textContent = 'window not visible: no pictures are requested';
      },
    });
    let rootVisible = true;
    const io = typeof IntersectionObserver !== 'undefined' ? new IntersectionObserver((es) => { for (const e of es) rootVisible = e.isIntersecting; }) : null;
    if (io) io.observe(root);
    async function saveShot() {
      if (!shown) return;
      const blob = await new Promise((res) => canvas.toBlob(res, 'image/png'));
      if (blob) downloadData(`opentrace-screen${hub.sim ? '-sim' : ''}-${dateStamp()}.png`, blob);
    }
    function syncScreen() {
      if (!hub.connected) { feed.stop(); g2.clearRect(0, 0, SCREEN_W, SCREEN_H); shown = null; saveBtn.disabled = true; shotNote.hidden = false; shotNote.textContent = 'Not connected: the picture of the scope\'s screen appears here.'; shotInfo.textContent = ''; return; }
      if (!feed.started) { shotNote.hidden = !!shown; if (!shown) shotNote.textContent = 'Waiting for the first picture of the scope\'s screen ...'; feed.setRate(S.rate); feed.paused = S.paused; feed.start(); }
    }
    ctx.on('conn', syncScreen);

    function sync() {
      const live = hub.connected && hub.controlEnabled, vs = hub.vstate, gateOk = !!(vs && vs.gate.writable);
      enable.checked = hub.controlEnabled; enable.disabled = !hub.connected; enableRow.hidden = hub.sim;
      root.classList.toggle('locked', !live); root.classList.toggle('working', working);
      const reason = (k) => (!hub.connected ? 'Not connected.' : !hub.controlEnabled ? 'Tick "Enable control" first.' : k.via === 'vertical' && !gateOk ? `Needs an open gate: ${vs ? vs.gate.reason : 'no vertical state yet'}` : '');
      for (const [name, g] of keyEls) {
        const k = PANEL_KEY[name], blocked = !live || working || (k.via === 'vertical' && !gateOk);
        g.classList.toggle('off', blocked); g.setAttribute('aria-disabled', String(blocked));
        const t = g.querySelector('title'); t.textContent = `${name}: ${k.note}${reason(k) ? `\n(${reason(k)})` : ''}`;
        if (g.dataset.ch) g.classList.toggle('lit', !!(vs && vs.menuPage === 17 + +g.dataset.ch));
        if (name === 'CT-RS' && hub.status) g.classList.toggle('lit', hub.status.state === 0);
      }
      for (const kn of KNOBS) {
        const e = knobEls.get(kn.id), k = PANEL_KEY[kn.left], blocked = !live || working || (k.via === 'vertical' && !gateOk);
        e.g.classList.toggle('off', blocked);
        const ph = e.g.querySelector('.fp-press'); if (ph) ph.classList.toggle('off', blocked);
      }
      const led = ledStates(hub.status);
      for (const l of LEDS) ledEls.get(l.id).classList.toggle('on', !!led[l.id]);
      if (idle) { msg.className = 'fp-msg'; msg.textContent = (hub.connected ? (hub.controlEnabled ? 'Click a key or turn the wheel over a knob.' : 'Tick "Enable control" to use the panel. Until then nothing is sent.') : 'Not connected.'); }
    }
    for (const ev of ['status', 'vertical', 'conn', 'control']) ctx.on(ev, sync);
    const unwatch = hub.watchVertical();
    applyZoom(); sync(); syncScreen();
    return { el: root, refresh: sync, destroy: () => { feed.stop(); if (io) io.disconnect(); unwatch(); for (const w of wheelAcc.values()) clearTimeout(w.t); } };
  },
};
