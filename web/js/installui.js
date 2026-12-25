// DOM glue for the "Install" tab: WebUSB installer, built on js/install/*.js (no DOM there, so it stays testable
// against the mock device - see web/tests/install_mock.js / install_tests.js). This module only renders state and
// wires buttons; every protocol decision lives in js/install/stateMachine.js, exactly like tools/install.py.
import { UsbLink, requestDevice, webUsbAvailable } from './usb.js';
import { loadFirmware } from './install/firmware.js';
import { ALL_SLOTS, FILE_BY_SLOT, BRIDGE_SLOTS, FAST_SLOTS } from './install/manifest.js';
import { StepLog } from './install/steps.js';
import * as SM from './install/stateMachine.js';
import { explainInstallError } from './install/explain.js';
import { Pairing, GatedLink } from './pairing.js';
import { mountPairingPanel } from './pairingui.js';

const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); kids.forEach((k) => e.append(k)); return e; };

const KIND_LABEL = { hantek: 'Hantek vendor program is running (slow shell only)', ownd: 'the bridge (ownd) is running', otd: 'OpenTrace (otd) is running', unknown: 'unknown - cannot tell what runs' };

export function initInstallTab({ platform = 'unknown' } = {}) {
  const S = { link: null, io: null, device: null, kind: null, kick: null, files: {}, busy: false, lastGoodState: null, ident: null, force: false };

  // S.io is the link every installer step uses: the USB link wrapped so that a refusal of the scope is answered with this browser's token.
  // While not interactive (Check, the re-check after a failure) nothing is asked at the scope; an action the user starts lets it ask.
  const pairPanel = mountPairingPanel($('instPairing'), {
    getLink: () => S.link, getGated: () => S.io, getSim: () => (S.device && S.device.pair) || null,
    why: 'An update of an installed OpenTrace (otd running) writes files and runs commands on the scope, which otd allows only for a paired browser: one press of a key at the scope, once. The first installation on the original program needs no pairing.',
  });
  const setInteractive = (v) => { if (S.io) S.io.interactive = v; };

  const pickerBox = $('instFilePickers');
  pickerBox.replaceChildren(...ALL_SLOTS.map((slot) => {
    const meta = FILE_BY_SLOT[slot];
    const input = el('input', { type: 'file' });
    input.addEventListener('change', () => { S.files[slot] = input.files[0] || null; updateActionAvailability(); });
    return el('label', { className: 'filebtn', textContent: `${meta.label} (${meta.hint})` }, input);
  }));
  $('instRunsh').addEventListener('change', () => { S.files.runsh = $('instRunsh').files[0] || null; updateActionAvailability(); });

  window.addEventListener('beforeunload', (e) => { if (S.busy) { e.preventDefault(); e.returnValue = ''; } });

  function setBusy(v) { S.busy = v; for (const id of ['instCheck', 'instInstall', 'instInstallBoot', 'instUninstall']) $(id).disabled = v || (id !== 'instCheck' && !S.kind); }
  function updateActionAvailability() {
    const connected = !!S.link;
    $('instCheck').disabled = !connected || S.busy;
    const known = connected && S.kind && S.kind !== 'unknown';
    const model = !S.ident || S.ident.allowedEffective;  // no install / boot chain for an unidentified scope
    $('instInstall').disabled = !known || S.busy || !model;
    $('instInstallBoot').disabled = !known || S.busy || !S.files.runsh || !model;
    $('instUninstall').disabled = !known || S.busy;
  }

  function clearSteps() { $('instSteps').replaceChildren(); }
  function renderStep(s) {
    const li = el('li', { className: s.ok === false ? 'error' : 'done' });
    const row1 = el('div', { className: 'row1' },
      el('span', { textContent: s.name }),
      el('span', { className: 'cmd', textContent: s.cmd }),
      el('span', { className: 'st', textContent: s.ok === false ? 'failed' : `ok (${Math.round(s.ms)} ms)` }));
    li.append(row1);
    if (s.error) li.append(el('div', { className: 'errtext', textContent: s.error }));
    $('instSteps').append(li);
    $('instSteps').scrollTop = $('instSteps').scrollHeight;
  }

  async function attach(device, label) {
    const link = new UsbLink(device, { gapMs: 100 });
    await link.open();
    S.link = link; S.device = device;
    S.io = new GatedLink(link, new Pairing({ link }), { interactive: false, ensurePaired: ({ reason }) => pairPanel.pair(reason) });
    $('instConnBadge').textContent = label; $('instConnBadge').className = 'badge on';
    $('instConnect').hidden = true; $('instDisconnect').hidden = false;
    updateActionAvailability();
    pairPanel.refresh();
  }
  async function connect() {
    try { await attach(await requestDevice(), `connected: ${S.device && S.device.productName}`); }
    catch (e) { showResult(explainInstallError(e, platform)); }
  }
  /** Verification only, never advertised in the UI: ?installsim=<state> attaches the chaos-test mock device
   * (web/tests/install_mock.js) instead of a real scope, so the Install tab can be exercised in a browser with
   * no hardware at all. <state> is one of hantek|ownd|otd (default otd). */
  async function connectMockFromUrl() {
    const state = new URLSearchParams(location.search).get('installsim');
    if (!state) return;
    try {
      const { InstallMockDevice } = await import('../tests/install_mock.js');
      // &pairing=allow|deny|timeout|manual puts the shell lock of otd on the mock (docs/host_api.md section 11); &installfiles=1 fills every file slot with small made-up files
      const q = new URLSearchParams(location.search), pm = q.get('pairing');
      const pairing = pm ? { decision: pm, decideAfterMs: +(q.get('decide') || 2000), fault: q.get('fault') || null } : false;
      // &installmodel=<name of a case of web/tests/profile_cases.js, e.g. "FPGA design 0x8108" or "other board"> plays another scope (the model check refuses it)
      const mname = q.get('installmodel');
      let model;
      if (mname) { const { PROFILE_CASES } = await import('../tests/profile_cases.js'); const c = PROFILE_CASES.cases.find((x) => x.name === mname); if (c) model = c.patch; }
      await attach(new InstallMockDevice({ state: ['hantek', 'ownd', 'otd'].includes(state) ? state : 'otd', pairing, model }), `mock device (${state}) - verification only`);
      if (q.get('installfiles')) for (const slot of [...ALL_SLOTS, 'runsh']) S.files[slot] = new File([`made-up ${slot} for the mock device\n`], slot);
      updateActionAvailability();
    } catch (e) { showResult({ title: 'Could not attach the mock device', steps: [String(e.message || e)] }); }
  }
  async function disconnect() {
    if (S.busy) { showResult({ title: 'An operation is running', steps: ['Wait for it to finish (or let it fail) before disconnecting.'] }); return; }
    try { if (S.link) await S.link.close(); } catch (_) { /* ignore */ }
    S.link = null; S.io = null; S.device = null; S.kind = null; S.kick = null; S.ident = null; S.force = false;
    pairPanel.refresh();
    $('instConnBadge').textContent = 'not connected'; $('instConnBadge').className = 'badge off';
    $('instConnect').hidden = false; $('instDisconnect').hidden = true;
    updateActionAvailability();
  }

  function showResult(ex, cls = 'bad') {
    const b = $('instResult'); b.hidden = false; b.className = `banner ${cls}`;
    b.replaceChildren(el('h4', { textContent: ex.title }));
    if (ex.steps && ex.steps.length) b.append(el('ul', {}, ...ex.steps.map((s) => el('li', { textContent: s }))));
    if (ex.forceOffer) {             // known board, unknown variant: the one case that may be released, by an explicit second click
      b.append(el('button', { type: 'button', className: 'btn', textContent: 'Install anyway (the firmware will run read-only)',
        onclick: () => { if (window.confirm('Install OpenTrace on a unit without a profile?\n\nThe board is a known one, this variant is not. The firmware compares the unit with the profile at every start and then writes nothing to the hardware (read-only). Boot chain and everything else stay as usual; the original program remains the fallback.\n\nProceed?')) { S.force = true; doInstall(); } } }));
    }
    if (ex.technicalDetail) b.append(el('p', { className: 'muted', textContent: `Technical detail: ${ex.technicalDetail}` }));
  }
  function hideResult() { $('instResult').hidden = true; }

  function renderState(state, wayBack, healthCounter) {
    const dl = $('instState');
    const rows = [['State', KIND_LABEL[state.kind] || state.kind]];
    if (S.ident) {
      rows.push(['Scope', S.ident.allowedEffective ? `${S.ident.name}${S.ident.support ? ` (${S.ident.support})` : ''}${S.ident.forced ? ' - without a profile match, forced' : ''}` : `NOT a known model (${S.ident.verdict === 'variant' ? 'known board, unknown variant' : 'unknown board'})`]);
      rows.push(['What was read', S.ident.summary.join(' | ')]);
    }
    if (healthCounter !== undefined) rows.push(['Health / boot counter', healthCounter === null ? 'not readable' : String(healthCounter)]);
    if (wayBack) {
      rows.push(['Boot chain', wayBack.chain ? '/dso/run.sh calls /own/boot.sh' : '/dso/run.sh is still the vendor script (autostart not installed)']);
      rows.push(['Fallback (run.sh.orig)', wayBack.chain ? (wayBack.runOrigOk ? 'present' : 'MISSING - see the warning below') : 'not needed yet']);
      rows.push(['Next boot', wayBack.disabled ? 'vendor program only (/own/disable present)' : 'OpenTrace (otd), after the vendor program’s 45 s start-up']);
    }
    dl.replaceChildren(...rows.flatMap(([k, v]) => [el('dt', { textContent: k }), el('dd', { textContent: v })]));
  }

  function renderFiles(rows) {
    const ol = $('instFiles'); ol.replaceChildren();
    for (const r of rows) {
      const warn = r.state === 'different';
      const li = el('li', { className: r.state === 'ok' ? 'done' : warn ? 'running' : 'error' },
        el('span', { textContent: r.remote }),
        el('span', { className: 'st', textContent: r.state === 'ok' ? 'up to date' : r.state === 'missing' ? 'missing on the device' : `DIFFERENT (device ${r.have ? r.have.slice(0, 8) : '?'}, yours ${r.want.slice(0, 8)})` }));
      ol.append(li);
    }
  }
  function renderWayBackProblems(problems) {
    const ol = $('instWayBack'); ol.replaceChildren();
    for (const p of problems) ol.append(el('li', { className: 'error' }, el('span', { textContent: p })));
  }

  async function withLog(fn) {
    clearSteps(); hideResult(); setBusy(true);
    const log = new StepLog(renderStep);
    try {
      const r = await fn(log);
      return { ok: true, result: r, log };
    } catch (e) {
      const ex = explainInstallError(e, platform);
      const cause = e && e.cause ? e.cause : e;
      if (S.io && SM.identityOf(S.io)) S.ident = SM.identityOf(S.io);
      showResult({ ...ex, forceOffer: !!(cause && cause.kind === 'unknown-model' && cause.forceOk) });
      setInteractive(false);                       // the re-check below never asks anything at the scope
      // re-check after a failure, so the user sees the last confirmed state and whether the way back is intact
      try {
        if (S.link) {
          const state = await SM.detectState(S.io, new StepLog());
          S.kind = state.kind; S.kick = state.kick;
          const wayBack = await SM.checkWayBack(S.io, state.kick, new StepLog());
          renderState(state, wayBack);
          renderWayBackProblems(wayBack.problems);
        }
      } catch (_) { /* the device may genuinely not answer right now; the banner already explains that */ }
      return { ok: false, error: e, log };
    } finally { setInteractive(false); setBusy(false); updateActionAvailability(); }
  }

  async function check() {
    setInteractive(false);
    await withLog(async (log) => {
      const state = await SM.detectState(S.io, log);
      S.kind = state.kind; S.kick = state.kick;
      if (state.locked) {              // otd with the shell lock, and this browser holds no token the scope accepts: what runs is known, the rest needs the pairing
        renderState(state, null, undefined); renderFiles([]); renderWayBackProblems([]);
        showResult({ title: 'OpenTrace (otd) is running, and its shell is locked for this browser', steps: ['Everything this page reads from the scope (files, boot chain, counters) goes through the shell, which otd allows only for a paired browser.',
          'Pair this browser in the Pairing section above (one press of the blinking MATH key on the scope), then click "Check" again. Install / Update asks for it by itself when it is needed.'] }, 'info');
        updateActionAvailability();
        return state;
      }
      S.ident = await SM.identify(S.io, state.kick, log);
      const healthCounter = await SM.readHealthCounter(S.io, state.kick, log);
      const wayBack = await SM.checkWayBack(S.io, state.kick, log);
      renderState(state, wayBack, healthCounter);
      if (!S.ident.allowedEffective) showResult({ ...explainInstallError(SM.refusal(S.ident, state.kind), platform), forceOffer: S.ident.force_ok }, 'bad');
      renderWayBackProblems(wayBack.problems);
      const { items } = await loadFirmware(S.files, ALL_SLOTS.filter((s) => S.files[s]));
      if (S.ident.allowedEffective && Object.keys(items).length) items.profile = SM.profileItem(S.ident);
      if (Object.keys(items).length) renderFiles(await SM.checkFiles(S.io, state.kick, Object.values(items), log));
      else renderFiles([]);
      updateActionAvailability();
      return state;
    });
  }

  /** Files already different on the device (not just missing) get one explicit, named confirmation before they are overwritten. */
  async function confirmDifferences(wanted) {
    const { items } = await loadFirmware(S.files, wanted);
    if (!Object.keys(items).length) return true;
    const rows = await SM.checkFiles(S.io, S.kick, Object.values(items), new StepLog());
    const diff = rows.filter((r) => r.state === 'different');
    if (!diff.length) return true;
    const text = diff.map((r) => `  ${r.remote}: device has ${r.have ? r.have.slice(0, 8) : '?'}, this upload would write ${r.want.slice(0, 8)}`).join('\n');
    return window.confirm(`These files already exist on the device with DIFFERENT content:\n${text}\n\nOverwrite them?`);
  }

  async function doInstall() {
    const force = S.force; S.force = false;
    setInteractive(true);
    try { if (!force && !(await confirmDifferences(ALL_SLOTS.filter((s) => S.files[s])))) return; } catch (e) { setInteractive(false); showResult(explainInstallError(e, platform)); return; }
    await withLog(async (log) => {
      const { items, missing } = await loadFirmware(S.files, S.kind === 'hantek' ? [...BRIDGE_SLOTS, ...FAST_SLOTS] : FAST_SLOTS);
      const required = S.kind === 'hantek' ? [...BRIDGE_SLOTS, ...FAST_SLOTS] : FAST_SLOTS;
      const reallyMissing = missing.filter((s) => required.includes(s) && s !== 'otdog');  // otdog may already be on the device from an earlier run
      if (reallyMissing.length) throw new SM.InstallError(`pick a file for: ${reallyMissing.map((s) => FILE_BY_SLOT[s].label).join(', ')} first`, 'missing');
      const r = await SM.runInstall(S.io, { kind: S.kind, kick: S.kick }, items, log, null, undefined, { force });
      S.ident = r.identity;
      S.kind = r.finalKind; S.kick = r.finalKind === 'otd' ? true : S.kick;
      showResult({ title: 'Install / update finished', steps: [
        r.steps.includes('start_otd') ? 'otd was started (the bridge is stopped).' : r.steps.includes('otd_changed') ? 'otd was updated; the new binary runs after the next power-cycle (a running otd is never killed by this page).' : 'The device already matched this package; nothing was uploaded.',
        'The way back was checked and is reported above.'] }, 'ok');
      updateActionAvailability();
    });
  }

  async function doInstallBoot() {
    if (!S.files.runsh) return;
    const sure = window.confirm(
      'Install the boot chain (autostart)?\n\n' +
      'This replaces /dso/run.sh on the scope. The current /dso/run.sh is saved first as /dso/run.sh.orig (and is never overwritten again); ' +
      'only once that copy is confirmed does this page touch /dso/run.sh itself.\n\n' +
      'From the next power-cycle on, the scope starts OpenTrace (after about 45 s of the vendor program), unless /own/disable exists. ' +
      'This is the same, separately confirmed step as "python3 tools/install.py --install-boot" on the command line.\n\nProceed?');
    if (!sure) return;
    setInteractive(true);
    await withLog(async (log) => {
      const { items } = await loadFirmware(S.files, ['runsh']);
      await SM.installBoot(S.io, S.kick, items.runsh, log, {});
      showResult({ title: 'Boot chain installed', steps: ['/dso/run.sh.orig was saved first and is kept as the fallback.', 'From the next power-cycle, the scope starts OpenTrace after the vendor program’s start-up.'] }, 'ok');
    });
  }

  async function doUninstall() {
    const purge = $('instPurge').checked;
    const sure = window.confirm(
      `Uninstall OpenTrace?\n\nThis restores /dso/run.sh from /dso/run.sh.orig, so the next power-cycle starts only the vendor program.` +
      (purge ? '\n\n--purge is checked: our files in /own (otd, otdog, boot.sh, ui/) are ALSO removed.' : '\n\nOur files stay in /own (harmless, and a later install is faster); tick "--purge" first to also remove them.') +
      '\n\nProceed?');
    if (!sure) return;
    setInteractive(true);
    await withLog(async (log) => {
      const done = await SM.uninstall(S.io, S.kick, log, { purge });
      showResult({ title: 'Uninstall finished', steps: [`Done: ${done.join(', ') || 'nothing needed to change'}.`, 'Power-cycle the scope: it starts the vendor program only.'] }, 'ok');
    });
  }

  $('instConnect').addEventListener('click', connect);
  $('instDisconnect').addEventListener('click', disconnect);
  $('instCheck').addEventListener('click', check);
  $('instInstall').addEventListener('click', doInstall);
  $('instInstallBoot').addEventListener('click', doInstallBoot);
  $('instUninstall').addEventListener('click', doUninstall);
  if (webUsbAvailable()) navigator.usb.addEventListener('disconnect', (e) => { if (S.device === e.device) { S.link = null; S.device = null; disconnect(); showResult({ title: 'The scope was disconnected', steps: ['Plug it in again and click "Connect scope (for install)".', S.busy ? 'An operation was running: check the step log above for the last confirmed state, then reconnect and Check again.' : null].filter(Boolean) }); } });
  if (!webUsbAvailable()) { $('instConnect').disabled = true; showResult({ title: 'WebUSB is not available', steps: ['Use Chrome, Edge or Opera, or use the command-line installer: python3 tools/install.py'] }, 'info'); }
  connectMockFromUrl();

  return { isBusy: () => S.busy, pairing: pairPanel };
}
