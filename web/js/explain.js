// Plain-words explanation of the scope state (browser port of explain_state of the MCP server, tools/opentrace/mcp_server.py), written from the
// STATUS reply and the record that is shown. Pure (no DOM): the AI panel and the agent port use it. Does not acquire anything.
import { timebaseInfo, formatSI, formatTimeSI, formatFreqSI, tbLabel, COUNTS_PER_DIV, SAMPLES } from './frames.js';
import { frameMeasure, frameShape } from './dsp.js';

/** Counts the records of a session: how many, how many were forced by the auto trigger, how many timed out. */
export class SessionStats {
  constructor() { this.reset(); }
  reset() { this.records = 0; this.forced = 0; this.timeouts = 0; }
  addFrame(f) { this.records++; if (!f.triggered) this.forced++; }
  addTimeout() { this.timeouts++; }
  /** Follows a hub: every new record and every timeout. Returns the stop function. */
  attach(hub) {
    const a = hub.on('record', (f) => this.addFrame(f)), b = hub.on('norecord', () => this.addTimeout());
    return () => { a(); b(); };
  }
}

const TRIG_NAMES = { 0: 'edge', 1: 'pulse', 4: 'timeout' };
const WHEN = ['equal to', 'not equal to', 'longer than', 'shorter than'];

/** Clipping and swing of one channel in counts. */
function chanFacts(counts) {
  let mn = 127, mx = -128;
  for (let i = 0; i < counts.length; i++) { if (counts[i] < mn) mn = counts[i]; if (counts[i] > mx) mx = counts[i]; }
  return { min: mn, max: mx, swing: mx - mn, clipped: mn <= -127 || mx >= 126 };
}

/** The state in words. in: {status, frame, connected, sim, stats, mode ('live' | 'replay'), held}.
 *  Returns {summary, lines: [{text, severity: 'info' | 'warn' | 'bad' | 'ok'}], numbers, cautions: string[]}. */
export function explainState({ status = null, frame = null, connected = false, sim = false, stats = null, mode = 'live', held = false } = {}) {
  const lines = [], cautions = [], num = {};
  const add = (text, severity = 'info') => lines.push({ text, severity });
  if (!connected && !frame) {
    add('No scope is connected and no record is loaded. Connect the scope or use the simulator to get something to explain.', 'warn');
    return { summary: lines[0].text, lines, numbers: num, cautions };
  }
  if (mode === 'replay') add('A recorded session is being played back; the numbers belong to the recording, not to a live scope.', 'info');
  else add(sim ? 'The source is the built-in simulator, not a real scope.' : 'The source is the real scope.', sim ? 'warn' : 'ok');

  if (status) {
    add(`The scope is ${status.state_text}${status.triggered ? ' and the last record was triggered' : ''}.`, status.state === 0 ? 'ok' : 'info');
    const tb = timebaseInfo(status.timebase);
    if (tb) {
      num.timebase = { index: status.timebase, samplePeriodNs: tb.dt * 1e9, recordS: tb.span, timePerDivS: tb.perDiv };
      add(`Time base ${status.timebase}: ${formatTimeSI(tb.dt, 3)} per sample, ${formatTimeSI(tb.span, 3)} per record of ${SAMPLES} samples, ${tbLabel(status.timebase)}.`);
    } else add(`The time base index ${status.timebase} is outside the range the app knows.`, 'warn');

    const vdiv = status.vert && status.vert[0] && status.vert[0].uv_per_count ? status.vert[0].uv_per_count * 1e-6 * COUNTS_PER_DIV : null;
    const lvlV = vdiv ? status.level / COUNTS_PER_DIV * vdiv : null, type = TRIG_NAMES[status.trigger_type] || 'edge';
    num.trigger = { type, source: 'CH1', slope: status.slope ? 'fall' : 'rise', mode: status.auto ? 'auto' : 'normal', levelCounts: status.level, levelV: lvlV };
    let what;
    if (type === 'edge') what = `a ${status.slope ? 'falling' : 'rising'} edge on CH1 crossing ${status.level} counts${lvlV !== null ? ` (${formatSI(lvlV, 'V', 3)})` : ''}`;
    else if (type === 'pulse') what = `a ${status.pulse_neg ? 'low' : 'high'} pulse on CH1 that is ${WHEN[status.pulse_when] || '?'} ${formatTimeSI(status.pulse_time_ns * 1e-9, 3)}`;
    else what = `CH1 staying ${status.pulse_neg ? 'low' : 'high'} for longer than ${formatTimeSI(status.pulse_time_ns * 1e-9, 3)}`;
    add(`Trigger: waits for ${what}. ${status.auto ? 'Mode auto: if nothing happens for about 50 ms the scope records anyway and marks the record as not triggered.' : 'Mode normal: the scope waits for a real event and shows nothing new without one.'}`);
    if (vdiv) { num.vdiv = status.vert.map((v) => v.uv_per_count * 1e-6 * COUNTS_PER_DIV); add(`Vertical scale: ${num.vdiv.map((v, k) => `CH${k + 1} ${formatSI(v, 'V', 3)}/div`).join(', ')}. Volts follow the range the scope reports.`); }
    else add('The volts per division are not known, so values are shown in ADC counts (25 counts per division).', 'warn');
  }

  if (!frame) add('No record has been fetched yet in this session.');
  else {
    const dt = frame.dt, n = frame.n, parts = [];
    num.last = { seq: frame.seq, triggered: frame.triggered, ch: [] };
    add(`Record ${frame.seq}${held ? ' (a stored record is shown, not the newest)' : ''}: ${frame.triggered ? 'triggered by a real event' : 'forced by the auto trigger (no trigger event)'}.`, frame.triggered ? 'ok' : 'warn');
    if (!frame.triggered) cautions.push('the record was forced by the auto trigger: its timing relative to the signal means nothing');
    for (let k = 0; k < 2; k++) {
      const c = frame.ch[k], facts = chanFacts(c.counts);
      if (!c.on) { add(`CH${k + 1} is switched off.`); continue; }
      const m = frameMeasure(frame, k), shape = frameShape(frame, k), vol = c.unit === 'V';
      const vpp = vol ? formatSI(m.vpp, 'V', 3) : `${Math.round(m.vpp)} counts`;
      let t = `CH${k + 1}: ${vpp} peak to peak`;
      if (Number.isFinite(m.freq)) t += `, ${formatFreqSI(m.freq, 4)}`;
      if (shape !== 'signal' && shape !== 'flat') t += `, looks like a ${shape}`;
      if (shape === 'flat') t += ', no signal (flat line)';
      add(`${t}.`);
      num.last.ch.push({ ch: k + 1, vpp: m.vpp, freq: Number.isFinite(m.freq) ? m.freq : null, shape, min: facts.min, max: facts.max });
      if (facts.clipped) { const s = `CH${k + 1} reaches the ADC limit: the signal is clipped, so amplitude and rise time read too small. Use a larger V/div`; cautions.push(s); add(`Caution: ${s}.`, 'bad'); }
      else if (facts.swing < 8 && shape !== 'flat') { const s = `CH${k + 1} swing is only ${facts.swing} counts: noise dominates and measurements are unreliable`; cautions.push(s); add(`Caution: ${s}.`, 'warn'); }
      if (k === 0 && !Number.isFinite(m.freq) && shape !== 'flat') { const s = 'the CH1 frequency could not be determined (fewer than two regular periods in the record, or the signal is not periodic): try a slower time base'; cautions.push(s); add(`Caution: ${s}.`, 'warn'); }
      if (!vol) { const s = `CH${k + 1} values are in counts because the V/div is not known`; cautions.push(s); }
      parts.push(m);
    }
    const first = frame.ch[0].counts, edge = (a, b) => { let d = 0; for (let i = a; i < b; i++) d += Math.abs(first[i] - first[Math.min(i + 1, n - 1)]); return d; };
    if (parts[0] && Number.isFinite(parts[0].freq) && parts[0].freq * dt * n < 2.5) { const s = `the record holds only ${(parts[0].freq * dt * n).toFixed(1)} periods of CH1`; cautions.push(s); add(`Caution: ${s}, so frequency and duty are rough.`, 'warn'); }
    void edge;
  }
  if (stats && stats.records) {
    num.stats = { records: stats.records, forced: stats.forced, timeouts: stats.timeouts };
    if (stats.forced || stats.timeouts) add(`Session: ${stats.records} records, ${stats.forced} forced, ${stats.timeouts} timeouts.`, stats.timeouts ? 'warn' : 'info');
    else add(`Session: ${stats.records} records, all triggered.`, 'ok');
  }
  return { summary: lines.map((l) => l.text).join(' '), lines, numbers: num, cautions };
}
