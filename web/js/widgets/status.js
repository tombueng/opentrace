// Status and link log: what the scope reports (state, time base, record rate, ...) and every command this app sent, with timing.
import { el, toggle, button, downloadBlob } from '../ui.js';
import { tbLabel, formatSI, timebaseInfo } from '../frames.js';

export const statusWidget = {
  label: 'Status / Link', units: { w: 8, h: 6 }, minW: 240, minH: 160,
  create(ctx) {
    const hub = ctx.hub, S = ctx.state;
    if (typeof S.polling !== 'boolean') S.polling = false;
    if (typeof S.agentOnly !== 'boolean') S.agentOnly = false;
    const kv = el('div', { class: 'kv' }), logEl = el('div', { class: 'linklog', attrs: { role: 'log', 'aria-live': 'off' } });
    const root = el('div', { class: 'status-widget' }, kv,
      el('div', { class: 'wtools' }, el('b', { textContent: 'Link log' }), el('span', { class: 'win-spacer' }),
        toggle('Agent only', S.agentOnly, (v) => { S.agentOnly = v; ctx.changed(); paintLog(); }, { title: 'Only list what an AI agent sent through the agent port' }),
        toggle('Show polling', S.polling, (v) => { S.polling = v; ctx.changed(); paintLog(); }, { title: 'Also list the STATUS and ACQUIRE requests of the live view' }),
        button('Clear', () => hub.clearLog()), button('Save', () => downloadBlob('opentrace-link-log.txt', text(), 'text/plain'), { title: 'Save the log as a text file' })), logEl);

    const row = (k, v, cls = '') => [el('span', { class: 'k', textContent: k }), el('span', { class: `v ${cls}`, textContent: v })];
    function paintKv() {
      const st = hub.status, f = hub.frame;
      const items = [];
      items.push(...row('Connection', hub.connected ? (hub.sim ? 'simulator' : hub.deviceName || 'scope') : 'not connected', hub.connected ? (hub.sim ? 'warn' : 'ok') : 'mute'));
      if (st) {
        const tb = timebaseInfo(st.timebase);
        items.push(...row('State', `${st.state_text}${st.triggered ? ', triggered' : ''}`),
          ...row('Time base', `${tbLabel(st.timebase)} (index ${st.timebase})`), ...row('Sample rate', tb ? formatSI(1 / (st.sample_period_ns * 1e-9), 'Sa/s', 3) : '-'),
          ...row('Trigger', `${['edge', 'pulse', '', '', 'timeout'][st.trigger_type] ?? '?'} ${st.slope ? 'falling' : 'rising'}, level ${st.level} cnt, ${st.auto ? 'auto' : 'normal'}`),
          ...row('Records', `${st.records_total}, ${st.waveforms_per_s}/s`), ...row('Dead time', `${(st.dead_permille / 10).toFixed(1)} %`),
          ...row('FPGA', st.fpga_present ? 'present' : 'missing', st.fpga_present ? 'ok' : 'bad'));
        if (st.profile) {                  // device profile (docs/CONTRIBUTING-DEVICES.md): a unit that does not match its profile is never written to
          const pr = st.profile;
          items.push(...row('Device profile', pr.simulator ? 'simulator (no device to protect)' : pr.state, pr.simulator ? 'mute' : pr.state === 'supported' ? 'ok' : 'bad'));
          if (pr.locked) items.push(...row('Profile check', `${pr.text}. ${pr.reason}. Fingerprint ${pr.fingerprint}. How to get this model supported: docs/CONTRIBUTING-DEVICES.md`, 'bad'));
        }
        if (st.vert) items.push(...row('Vertical', st.vert.map((v, k) => `CH${k + 1} ${v.uv_per_count ? formatSI(v.uv_per_count * 25e-6, 'V', 3) + '/div' : '?'}`).join(', ')));
      }
      items.push(...row('Link', hub.connected ? `${hub.lastMs.toFixed(0)} ms last request, ${hub.errors} error(s)` : '-', hub.errors ? 'bad' : ''));
      if (f) items.push(...row('Record', `${f.n} samples, trigger at ${f.trig}`));
      kv.replaceChildren(...items);
    }
    const lines = () => hub.log.filter((e) => (S.polling || !e.polling || !e.ok) && (!S.agentOnly || e.origin === 'agent'));
    const text = () => lines().map((e) => `${new Date(e.time).toISOString().slice(11, 23)}  [${e.origin || 'app'}] ${e.text}${e.count > 1 ? ` x${e.count}` : ''}  ${e.ok ? `${e.ms.toFixed(0)} ms${e.bytes !== undefined ? `, ${e.bytes} B` : ''}` : `ERROR ${e.error}`}`).join('\n');
    function paintLog() {
      if (!ctx.visible()) return;
      const near = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 40;
      const rows = lines().slice(-120).map((e) => el('div', { class: `ll${e.ok ? '' : ' bad'}${e.write ? ' wr' : ''}${e.origin === 'agent' ? ' ag' : ''}` },
        el('span', { class: 't', textContent: new Date(e.time).toISOString().slice(11, 19) }),
        e.origin === 'agent' ? el('span', { class: 'ag-badge', textContent: 'agent', title: 'Sent by an AI agent through the agent port' }) : null,
        el('span', { class: 'c', textContent: `${e.text}${e.count > 1 ? ` ×${e.count}` : ''}` }),
        el('span', { class: 'm', textContent: e.ok ? `${e.ms.toFixed(0)} ms` : e.error })));
      logEl.replaceChildren(...(rows.length ? rows : [el('div', { class: 'muted', textContent: hub.connected ? 'Nothing sent yet (polling is hidden).' : 'Not connected.' })]));
      if (near) logEl.scrollTop = logEl.scrollHeight;
    }
    ctx.on('status', paintKv); ctx.on('conn', () => { paintKv(); paintLog(); }); ctx.on('log', paintLog); ctx.on('frame', paintKv);
    paintKv(); paintLog();
    return { el: root, refresh: () => { paintKv(); paintLog(); } };
  },
};
