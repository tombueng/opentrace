// Control panel: RUN / STOP / SINGLE, time base and trigger. Everything goes through hub.configure() = the guarded CONFIG command (protocol.js);
// there is no other write path here. The vertical stage is shown (set it in the Vertical widget). With a real scope the controls stay locked until "Enable control" is ticked.
import { el, select, toggle, button } from '../ui.js';
import { TB_MIN, TB_MAX, tbLabel, timebaseInfo, formatSI, formatTimeSI, COUNTS_PER_DIV, VB_VOLTS, PROBES } from '../frames.js';
import { SIM_SOURCES } from '../simsources.js';

const TB_OPTS = Array.from({ length: TB_MAX - TB_MIN + 1 }, (_, i) => [TB_MIN + i, tbLabel(TB_MIN + i)]);
const TRIG_TYPES = [['edge', 'Edge'], ['pulse', 'Pulse width'], ['timeout', 'Timeout']];
const WHEN = [[0, '='], [1, '≠'], [2, '>'], [3, '<']];
const UNITS = [['ns', 1], ['µs', 1e3], ['ms', 1e6], ['s', 1e9]];
const typeName = (c) => (c === 1 ? 'pulse' : c === 4 ? 'timeout' : 'edge');
const COUPLING = ['DC', 'AC', 'GND'];

export const controlWidget = {
  label: 'Control', units: { w: 7, h: 9 }, minW: 230, minH: 200,
  create(ctx) {
    const hub = ctx.hub;
    const msg = el('div', { class: 'ctl-msg', attrs: { role: 'status' } });
    const send = async (fields) => {
      msg.textContent = '';
      try { const r = await hub.configure(fields); if (!r.ok) msg.textContent = 'The scope refused this value.'; } catch (e) { msg.textContent = String(e.message || e); }
    };

    const enable = el('input', { type: 'checkbox', id: `en-${ctx.id}` });
    enable.addEventListener('change', () => hub.setControlEnabled(enable.checked));
    const enableRow = el('label', { class: 'ctl-enable', htmlFor: enable.id }, enable, el('span', { textContent: 'Enable control' }), el('small', { class: 'muted', textContent: 'sends only time base, trigger, RUN/STOP/SINGLE and what you set in the Vertical widget and the front panel' }));

    const bRun = button('RUN', () => send({ mode: 0 }), { class: 'run' }), bStop = button('STOP', () => send({ mode: 1 }), { class: 'stop' }), bSingle = button('SINGLE', () => send({ mode: 2 }), { class: 'single' });
    const runRow = el('div', { class: 'ctl-row ctl-run' }, bRun, bStop, bSingle);

    const tbSel = select(TB_OPTS, 15, (v) => send({ tb: +v }), { title: 'Time per division' });
    const tbInfo = el('div', { class: 'muted ctl-note' });
    const tbRow = el('div', { class: 'ctl-row' }, button('◀', () => step(-1), { title: 'Faster (shorter time per division)', class: 'sq' }), tbSel, button('▶', () => step(1), { title: 'Slower (longer time per division)', class: 'sq' }));
    const step = (d) => { const cur = +tbSel.value, n = Math.max(TB_MIN, Math.min(TB_MAX, cur + d)); if (n !== cur) send({ tb: n }); };

    const typeSel = select(TRIG_TYPES, 'edge', (v) => send({ trigType: v }), { title: 'Trigger type' });
    const bRise = button('↗ Rising', () => send({ slope: 0 })), bFall = button('↘ Falling', () => send({ slope: 1 }));
    const bAuto = button('Auto', () => send({ auto: 1 })), bNormal = button('Normal', () => send({ auto: 0 }));
    const levelNum = el('input', { type: 'number', min: '-127', max: '127', step: '1', class: 'num-in', title: 'Trigger level in ADC counts (25 per division)' });
    const levelRng = el('input', { type: 'range', min: '-127', max: '127', step: '1', class: 'rng', title: 'Trigger level' });
    const levelV = el('span', { class: 'muted', textContent: '' });
    let t = null;
    const sendLevelSoon = (v) => { clearTimeout(t); t = setTimeout(() => send({ level: v }), 120); };
    levelRng.addEventListener('input', () => { levelNum.value = levelRng.value; sendLevelSoon(+levelRng.value); });
    levelNum.addEventListener('change', () => { const v = Math.max(-127, Math.min(127, Math.round(+levelNum.value))); levelRng.value = String(v); send({ level: v }); });
    const bPos = button('Positive', () => send({ pulseNeg: 0 })), bNeg = button('Negative', () => send({ pulseNeg: 1 }));
    const whenSel = select(WHEN, 2, (v) => send({ pulseWhen: +v }), { title: 'Condition on the pulse width', class: 'when-sel' });
    const widthNum = el('input', { type: 'number', min: '0', step: 'any', class: 'num-in', title: 'Pulse width or timeout (20 ns to 4 s)' });
    const widthUnit = select(UNITS.map(([u, f]) => [f, u]), 1e3, () => sendWidth());
    const sendWidth = () => { const ns = Math.round(+widthNum.value * +widthUnit.value); if (Number.isFinite(ns) && ns >= 20 && ns <= 4e9) send({ pulseNs: ns }); else msg.textContent = 'Width must be 20 ns to 4 s.'; };
    widthNum.addEventListener('change', sendWidth);
    const whenLbl = el('span', { class: 'when-lbl', textContent: 'Width' });
    const pulseRow = el('div', { class: 'ctl-row pulse-pol' }, bPos, bNeg), whenRow = el('div', { class: 'ctl-row pulse-width' }, whenLbl, whenSel, widthNum, widthUnit);
    const slopeRow = el('div', { class: 'ctl-row edge-only' }, bRise, bFall);
    const levelRow = el('div', { class: 'ctl-row' }, el('span', { textContent: 'Level' }), levelNum, levelV);
    const sourceNote = el('div', { class: 'muted ctl-note', textContent: 'Source: CH1 (fixed by the firmware)' });

    const vert = el('div', { class: 'ctl-vert' });

    const simSel = select(Object.entries(SIM_SOURCES).map(([k, d]) => [k, d.label]), 'sine', (v) => hub.setSimSource(v), { title: 'Signal of the simulated scope' });
    const simHint = el('div', { class: 'muted ctl-note' });
    const simBox = el('section', { class: 'ctl-sec sim-only' }, el('h4', { textContent: 'Simulator signal' }), simSel, simHint);

    const sec = (title, ...kids) => el('section', { class: 'ctl-sec' }, el('h4', { textContent: title }), ...kids);
    const root = el('div', { class: 'control-widget', dataset: { type: 'edge' } }, enableRow, sec('Acquisition', runRow),
      sec('Horizontal', tbRow, tbInfo),
      sec('Trigger', el('div', { class: 'ctl-row' }, typeSel, bAuto, bNormal), slopeRow, pulseRow, whenRow, levelRow, levelRng, sourceNote),
      sec('Vertical', vert), simBox, msg);

    const setOn = (b, on) => { b.classList.toggle('on', !!on); b.setAttribute('aria-pressed', String(!!on)); };

    function sync() {
      const st = hub.status, locked = !hub.controlEnabled || !hub.connected;
      root.classList.toggle('locked', locked);
      enable.checked = hub.controlEnabled; enable.disabled = !hub.connected;
      enableRow.hidden = hub.sim;
      for (const c of root.querySelectorAll('button, select, input[type=number], input[type=range]')) if (!enableRow.contains(c) && !simSel.contains(c) && c !== simSel) c.disabled = locked;
      simBox.hidden = !hub.sim; simSel.disabled = false;
      if (hub.sim && hub.simScope) { simSel.value = hub.simScope.sourceName; simHint.textContent = hub.simScope.def.hint; }
      if (!st) { tbInfo.textContent = hub.connected ? 'Waiting for status ...' : 'Not connected.'; return; }
      const s = st.state; setOn(bRun, s === 0); setOn(bStop, s === 1); setOn(bSingle, s === 2 || s === 3);
      if (document.activeElement !== tbSel) tbSel.value = String(st.timebase);
      const tb = timebaseInfo(st.timebase);
      tbInfo.textContent = tb ? `${formatTimeSI(tb.span, 3)} per record, ${formatSI(tb.rate, 'Sa/s', 3)}, ${formatTimeSI(tb.dt, 3)} per sample` : '';
      const type = typeName(st.trigger_type);
      if (document.activeElement !== typeSel) typeSel.value = type;
      setOn(bRise, !st.slope); setOn(bFall, !!st.slope); setOn(bAuto, !!st.auto); setOn(bNormal, !st.auto);
      if (document.activeElement !== levelNum) levelNum.value = String(st.level);
      if (document.activeElement !== levelRng) levelRng.value = String(st.level);
      const vpc = hub.frame && hub.frame.ch[0].vpc;
      levelV.textContent = vpc ? `cnt = ${formatSI(st.level * vpc, 'V', 3)}` : 'counts';
      setOn(bPos, !st.pulse_neg); setOn(bNeg, !!st.pulse_neg);
      if (document.activeElement !== whenSel) whenSel.value = String(st.pulse_when);
      if (document.activeElement !== widthNum && document.activeElement !== widthUnit) {
        const ns = st.pulse_time_ns, u = ns >= 1e9 ? 1e9 : ns >= 1e6 ? 1e6 : ns >= 1e3 ? 1e3 : 1;
        widthUnit.value = String(u); widthNum.value = String(+(ns / u).toPrecision(6));
      }
      root.dataset.type = type; whenLbl.textContent = type === 'timeout' ? 'Timeout' : 'Width';
      vert.replaceChildren(...(st.vert ? st.vert.map((v, k) => el('div', { class: `vrow c${k + 1}` },
        el('b', { textContent: `CH${k + 1}` }), el('span', { textContent: `${v.uv_per_count ? formatSI(v.uv_per_count * 1e-6 * COUNTS_PER_DIV, 'V', 3) : formatSI(VB_VOLTS[v.range] * PROBES[v.probe], 'V', 3)}/div` }),
        el('span', { textContent: COUPLING[v.coupling] || '?' }), el('span', { textContent: `${PROBES[v.probe] ?? '?'}x` }), el('span', { textContent: v.bwlimit ? 'BW limit' : 'full BW' }), el('span', { textContent: v.on ? 'on' : 'off' }))) : [el('div', { class: 'muted', textContent: 'The scope did not report its vertical stage.' })]),
      el('div', { class: 'muted ctl-note', textContent: 'Shown here; V/div, coupling, bandwidth limit, position, probe and channel on / off are set in the Vertical widget (Add widget > Vertical).' }));
    }
    ctx.on('status', sync); ctx.on('conn', sync); ctx.on('control', sync); ctx.on('simsource', sync);
    sync();
    return { el: root, refresh: sync };
  },
};
