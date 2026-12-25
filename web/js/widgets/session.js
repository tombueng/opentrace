// Record / replay: records a session (the hub's records plus the settings) in the browser, saves and loads it as a file, and plays it back through the
// same widgets (play, pause, step, speed, loop, seek). The views do not know the difference: replayed records arrive as ordinary 'frame' events.
import { el, select, toggle, button, downloadBlob } from '../ui.js';
import { Recorder, Player, parseSession, SPEEDS, formatClock, MAX_RECORDS, sessionBytes } from '../session.js';
import { WEB_VERSION } from '../diag.js';

const mb = (b) => `${(b / 1048576).toFixed(b < 1048576 * 10 ? 1 : 0)} MB`;

export const sessionWidget = {
  label: 'Record / replay', units: { w: 10, h: 6 }, minW: 300, minH: 180,
  create(ctx) {
    const hub = ctx.hub, S = ctx.state;
    if (!SPEEDS.includes(S.speed)) S.speed = 1;
    if (typeof S.loop !== 'boolean') S.loop = false;
    if (typeof S.notes !== 'string') S.notes = '';
    let tape = { records: [], label: '', session: null }, player = null, wasLive = false;
    const rec = new Recorder(hub, { onChange: () => { if (rec.active) { tape.records = rec.records; tape.label = 'recording'; } paintRec(); paintPlay(); } });

    const msg = el('div', { class: 'ses-msg muted', attrs: { role: 'status' } });
    const bRec = button('● Record', () => toggleRec(), { class: 'ses-rec', title: 'Collect every new record of the live view' });
    const count = el('span', { class: 'ses-count muted' });
    const bSave = button('Save ...', () => save(), { title: 'Save the session as a file (.opentrace-session.json)' });
    const file = el('input', { type: 'file', accept: '.json,application/json', hidden: true });
    const bLoad = button('Load ...', () => file.click(), { title: 'Open a saved session' });
    file.addEventListener('change', async () => { const f = file.files[0]; file.value = ''; if (f) await load(f); });
    const notes = el('input', { type: 'text', class: 'ses-notes', placeholder: 'Notes (saved with the session)', maxLength: 500, value: S.notes, autocomplete: 'off', attrs: { 'aria-label': 'Session notes' } });
    notes.addEventListener('change', () => { S.notes = notes.value; ctx.changed(); });

    const bPlay = button('▶', () => (player && player.playing ? player.pause() : startPlay()), { class: 'sq ses-play', title: 'Play / pause' });
    const bBack = button('◀|', () => stepBy(-1), { class: 'sq', title: 'One record back' }), bFwd = button('|▶', () => stepBy(1), { class: 'sq', title: 'One record forward' });
    const speed = select(SPEEDS.map((v) => [v, `${v}×`]), S.speed, (v) => { S.speed = +v; if (player) player.setSpeed(S.speed); ctx.changed(); }, { title: 'Playback speed', attrs: { 'aria-label': 'Playback speed' } });
    const loop = toggle('Loop', S.loop, (v) => { S.loop = v; if (player) player.setLoop(v); ctx.changed(); }, { title: 'Start again at the end' });
    const bLive = button('Back to live', () => backToLive(), { title: 'Leave the replay and show the live records again' });
    const slider = el('input', { type: 'range', min: '0', max: '0', value: '0', step: '1', class: 'rng ses-seek', attrs: { 'aria-label': 'Position in the session' } });
    slider.addEventListener('input', () => seekTo(+slider.value));
    const pos = el('span', { class: 'ses-pos' });

    const root = el('div', { class: 'session-widget' },
      el('div', { class: 'wtools' }, bRec, count, el('span', { class: 'win-spacer' }), bSave, bLoad, file),
      el('div', { class: 'ses-body' }, notes,
        el('div', { class: 'ses-row' }, bBack, bPlay, bFwd, speed, loop, el('span', { class: 'win-spacer' }), bLive),
        slider, pos, msg));

    function ensurePlayer() {
      if (!player || player.records !== tape.records) {
        if (player) player.stop();
        player = new Player(hub, tape.records, { onChange: paintPlay });
        player.setSpeed(S.speed); player.setLoop(S.loop);
      }
      return player;
    }
    async function startPlay() {
      if (!tape.records.length) { msg.textContent = 'Nothing to play: record or load a session first.'; return; }
      if (rec.active) rec.stop();
      wasLive = wasLive || hub.live;
      await ensurePlayer().play();
    }
    async function stepBy(d) { if (!tape.records.length) return; if (rec.active) rec.stop(); wasLive = wasLive || hub.live; await ensurePlayer().step(d); }
    async function seekTo(i) { if (!tape.records.length) return; if (rec.active) rec.stop(); wasLive = wasLive || hub.live; const p = ensurePlayer(); p.pause(); await p.seek(i); }
    function backToLive() {
      if (player) player.stop();
      hub.release();
      if (hub.connected && (wasLive || !hub.live)) hub.start();
      wasLive = false; msg.textContent = hub.connected ? 'Live again.' : 'Not connected: nothing live to show.'; paintPlay();
    }
    function toggleRec() {
      if (rec.active) { rec.stop('stopped'); tape = { records: rec.records, label: 'recording', session: null }; msg.textContent = `Recorded ${rec.records.length} records.`; paintRec(); paintPlay(); return; }
      if (player) { player.stop(); hub.release(); }
      if (hub.mode === 'replay') hub.endReplay();
      if (!hub.connected) { msg.textContent = 'Connect the scope or the simulator first; the recorder collects live records.'; return; }
      if (!hub.live) hub.start();
      rec.start(); tape = { records: rec.records, label: 'recording', session: null }; msg.textContent = `Recording (at most ${MAX_RECORDS} records).`; paintRec();
    }
    function save() {
      if (!tape.records.length) { msg.textContent = 'Nothing to save yet.'; return; }
      if (rec.active) rec.stop('saved');
      const s = tape.session || rec.session({ source: hub.sim ? 'simulator' : hub.deviceName, sim: hub.sim, notes: notes.value, version: WEB_VERSION });
      if (tape.session) { s.notes = notes.value; }
      downloadBlob(`opentrace-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.opentrace-session.json`, JSON.stringify(s));
      msg.textContent = `Saved ${tape.records.length} records (${mb(sessionBytes(tape.records))}).`;
    }
    async function load(f) {
      try {
        const r = parseSession(await f.text());
        if (!r.ok) { msg.textContent = `This file is not a usable session: ${r.problems[0]}`; return; }
        if (rec.active) rec.stop();
        if (player) player.stop();
        tape = { records: r.session.records, label: f.name, session: r.session };
        if (r.session.notes) { notes.value = r.session.notes; S.notes = r.session.notes; ctx.changed(); }
        msg.textContent = `Loaded ${r.session.records.length} records${r.session.source ? ` from ${r.session.source}` : ''}${r.problems.length ? ` (${r.problems[0]})` : ''}.`;
        paintPlay(); await seekTo(0);
      } catch (e) { msg.textContent = `Loading failed: ${e.message || e}`; }
    }

    function paintRec() {
      bRec.classList.toggle('on', rec.active);
      bRec.textContent = rec.active ? '■ Stop' : '● Record';
      count.textContent = tape.records.length ? `${tape.records.length} records · ${mb(sessionBytes(tape.records))} · ${formatClock(tape.records[tape.records.length - 1].t)}${rec.active ? ' · recording' : rec.stoppedBy && rec.stoppedBy !== 'stopped' ? ` · ${rec.stoppedBy}` : ''}` : 'no session';
    }
    function paintPlay() {
      const n = tape.records.length, idx = player ? player.index : -1;
      bPlay.textContent = player && player.playing ? '⏸' : '▶';
      slider.max = String(Math.max(0, n - 1)); slider.value = String(Math.max(0, idx)); slider.disabled = n < 2;
      for (const b of [bPlay, bBack, bFwd]) b.disabled = !n;
      bLive.disabled = !(player && player.began) && hub.mode !== 'replay';
      pos.textContent = n ? `${idx >= 0 ? idx + 1 : '-'} / ${n} · ${formatClock(idx >= 0 ? tape.records[idx].t : 0)} / ${formatClock(tape.records[n - 1].t)}${tape.label && tape.label !== 'recording' ? ` · ${tape.label}` : ''}` : '';
      count.textContent = count.textContent || '';
    }
    paintRec(); paintPlay();
    const offMode = hub.on('mode', () => paintPlay());
    return { el: root, refresh: () => { paintRec(); paintPlay(); }, destroy: () => { rec.stop(); if (player) { player.stop(); hub.release(); } offMode(); },
      exportJson: () => (tape.records.length ? { name: `opentrace-session-${Date.now()}.json`, text: JSON.stringify(tape.session || rec.session({ sim: hub.sim, version: WEB_VERSION })) } : null) };
  },
};
