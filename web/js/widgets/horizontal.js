// Horizontal: trigger point position on the screen, zoom window and trigger hold-off (HORIZONTAL POSITION knob, its press, the time base page), through
// hub.horizontal* / hub.holdoff* = CURSOR ops 5 .. 7 and the hold-off field of CONFIG. Position and zoom are display settings (nothing is written to the FPGA);
// the scope view follows them. Experimental: a true trigger delay is not part of this and unconfirmed on a real scope.
import { el, select, button } from '../ui.js';
import { ZOOMS, HOLDOFF_SERIES, formatPosition, formatHoldoff } from '../horizontal.js';
import { SAMPLES, TRIG_INDEX, formatTimeSI } from '../frames.js';
import { explainUsbError } from '../errors.js';

export const horizontalWidget = {
  label: 'Horizontal', units: { w: 8, h: 9 }, minW: 250, minH: 220,
  create(ctx) {
    const hub = ctx.hub;
    const msg = el('div', { class: 'vt-msg', attrs: { role: 'status', 'aria-live': 'polite' } });
    const say = (text, kind = '') => { msg.className = `vt-msg ${kind}`; msg.textContent = text; };
    async function act(fn) {
      say('');
      try { return await fn(); } catch (e) {
        const ex = /control is not enabled/.test(String(e.message)) ? { title: 'Control is off', steps: ['Tick "Enable control" in the Control widget first.'] } : explainUsbError(e);
        say(e.message && !/^(control|not connected|The scope)/.test(e.message) ? e.message : `${ex.title}: ${ex.steps[0]}`, 'bad'); return null;
      }
    }

    const enable = el('input', { type: 'checkbox', id: `hen-${ctx.id}` });
    enable.addEventListener('change', () => hub.setControlEnabled(enable.checked));
    const enableRow = el('label', { class: 'ctl-enable', htmlFor: enable.id }, enable, el('span', { textContent: 'Enable control' }), el('small', { class: 'muted', textContent: 'the same switch as in the Control widget' }));

    const frame = el('div', { class: 'hz-frame' }), trig = el('div', { class: 'hz-trig', title: 'The trigger point of the record (sample 2022)' });
    const map = el('div', { class: 'hz-map', title: 'The record of 4064 samples; the frame is what the screen of the scope shows', attrs: { role: 'img', 'aria-label': 'Window over the record' } }, frame, trig);

    const read = el('div', { class: 'vt-read hz-read' }), sub = el('div', { class: 'muted hz-sub' });

    const slider = el('input', { type: 'range', class: 'rng hz-slider', min: '-442', max: '422', step: '1', value: '0', title: 'Position of the trigger point from the screen centre: right = the waveform moves right', attrs: { 'aria-label': 'Horizontal position' } });
    let sendT = null;
    slider.addEventListener('input', () => { clearTimeout(sendT); sendT = setTimeout(() => act(() => hub.horizontalSet({ position: +slider.value })), 100); });
    const left = button('◀', () => act(() => hub.horizontalStep(-1, 20)), { class: 'sq', title: 'The waveform moves left (the HORIZONTAL POSITION knob turned left by five detents)' });
    const right = button('▶', () => act(() => hub.horizontalStep(1, 20)), { class: 'sq', title: 'The waveform moves right (the knob turned right by five detents)' });
    const center = button('Center', () => act(() => hub.horizontalReset()), { title: 'Position 0: the trigger point in the middle of the screen (the press of the knob)' });
    const posRow = el('div', { class: 'vt-row' }, el('span', { class: 'vt-lbl', textContent: 'Position' }), left, slider, right, center);

    const zoomBtns = ZOOMS.map((z, i) => button(`x${z}`, () => act(() => hub.horizontalSet({ zoom: i })), { class: 'seg', dataset: { v: String(i) }, title: `Show ${3200 / z} samples (${3200 / z / 200} divisions of the time base) around the centre of the screen` }));
    const zoomRow = el('div', { class: 'vt-row' }, el('span', { class: 'vt-lbl', textContent: 'Zoom' }), el('span', { class: 'seg-group', attrs: { role: 'group', 'aria-label': 'Zoom' } }, ...zoomBtns));

    const holdSel = select(HOLDOFF_SERIES.map((v) => [v, formatHoldoff(v)]), 50, (v) => act(() => hub.holdoffSet(+v)), { title: 'Trigger hold-off: after a trigger the next one is accepted only after this time (100 ns .. 10 s, registers 0x0a / 0x0b)', attrs: { 'aria-label': 'Trigger hold-off' } });
    const holdLess = button('◀', () => act(() => hub.holdoffStep(-1)), { class: 'sq', title: 'Shorter hold-off (1-2-5 series)' });
    const holdMore = button('▶', () => act(() => hub.holdoffStep(1)), { class: 'sq', title: 'Longer hold-off (1-2-5 series)' });
    const holdMin = button('Min', () => act(() => hub.holdoffSet(10)), { title: 'Shortest hold-off: 100 ns' });
    const holdRow = el('div', { class: 'vt-row' }, el('span', { class: 'vt-lbl', textContent: 'Hold-off' }), holdLess, holdSel, holdMore, holdMin);

    const note = el('p', { class: 'muted vt-note', textContent: 'Experimental. Position and zoom move and narrow the window over the record that was taken; they do not change what the scope acquires. Measurements read the whole record.' });
    const root = el('div', { class: 'horizontal-widget vertical-widget' }, enableRow, read, sub, map, posRow, zoomRow, holdRow, msg, note);

    function sync() {
      const s = hub.hstate, on = hub.controlEnabled, live = !!s;
      enable.checked = on;
      root.classList.toggle('locked', hub.connected && !on);
      for (const c of [slider, left, right, center, holdSel, holdLess, holdMore, holdMin, ...zoomBtns]) c.disabled = !live || !on;
      if (!s) {
        read.textContent = hub.connected ? 'The scope reports no horizontal position (old firmware).' : 'No scope connected.';
        sub.textContent = ''; frame.style.display = trig.style.display = 'none'; return;
      }
      frame.style.display = trig.style.display = '';
      read.textContent = `Trigger point ${formatPosition(s.positionNs)} from the centre (${s.divisions >= 0 ? '+' : ''}${s.divisions.toFixed(2)} div)`;
      sub.textContent = `Window ${s.span} samples = ${formatTimeSI(s.span * s.periodNs * 1e-9, 3)}, zoom x${s.factor}; hold-off ${formatHoldoff(s.holdoff)}`;
      slider.min = String(s.min); slider.max = String(s.max); slider.value = String(s.position);
      slider.title = `Position of the trigger point from the screen centre: ${s.min} .. ${s.max} samples at x${s.factor}`;
      frame.style.left = `${s.start / SAMPLES * 100}%`; frame.style.width = `${s.span / SAMPLES * 100}%`; trig.style.left = `${TRIG_INDEX / SAMPLES * 100}%`;
      zoomBtns.forEach((b, i) => { const on1 = i === s.zoom; b.classList.toggle('on', on1); b.setAttribute('aria-pressed', String(on1)); });
      if (holdSel.value !== String(s.holdoff)) {
        if (![...holdSel.options].some((o) => o.value === String(s.holdoff))) holdSel.append(el('option', { value: String(s.holdoff), textContent: formatHoldoff(s.holdoff) }));
        holdSel.value = String(s.holdoff);
      }
    }
    ctx.on('horizontal', sync); ctx.on('status', sync); ctx.on('conn', sync); ctx.on('control', sync);
    sync();
    return { el: root, refresh: sync, destroy() { clearTimeout(sendT); } };
  },
};
