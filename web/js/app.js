// OpenTrace Web: UI glue. No network access; everything stays in the page.
import { UsbLink, requestDevice, webUsbAvailable } from './usb.js';
import { Scope } from './protocol.js';
import { SimUsbDevice } from './sim.js';
import { SIM_SOURCES } from './simsources.js';
import { GATE_MODES } from './simfront.js';
import { Hub } from './hub.js';
import { initWorkbench } from './workbench.js';
import { PRESETS, presetLayout, serializeLayout, PRESET_COLS, PRESET_ROWS } from './layout.js';
import { unitsToRect } from './geom.js';
import { installAgent } from './agent.js';
import { collect, WEB_VERSION } from './diag.js';
import { assembleReport, validateReport } from './report.js';
import { renderMarkdown, issueUrl, downloadText, fileStem } from './ticket.js';
import { sanitizePanel } from './variant.js';
import { explainUsbError, browserSupport, detectPlatform } from './errors.js';
import { initInstallTab } from './installui.js';
import { Pairing, GatedLink } from './pairing.js';
import { mountPairingPanel } from './pairingui.js';

const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); kids.forEach((k) => e.append(k)); return e; };

// S: what the diagnosis needs (a plain Scope without the link log); the live widgets use the hub
const S = { link: null, gated: null, scope: null, shellLocked: false, device: null, sim: false, connectError: null, connectKind: null, report: null, panel: null, preview: 'md', lastError: null };
const hub = new Hub();
let bench = null;
let pairDiag = { refresh() {}, pair() { return Promise.resolve(); } };     // the Pairing section of the Diagnosis tab (set in init())
const ua = navigator.userAgent, platform = detectPlatform(ua, navigator.platform || '');
const params = new URLSearchParams(location.search);

function showBanner(title, steps, kind = '') {
  const b = $('banner'); b.className = `banner ${kind}`; b.hidden = false; b.replaceChildren(el('h4', { textContent: title }));
  if (steps && steps.length) b.append(el('ul', {}, ...steps.map((s) => el('li', { textContent: s }))));
}
const hideBanner = () => { $('banner').hidden = true; };
function setBadge(text, cls) { const b = $('connBadge'); b.textContent = text; b.className = `badge ${cls}`; }
function selectTab(name) {
  document.querySelectorAll('#tabs button').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
  document.querySelectorAll('main > section').forEach((s) => { s.hidden = s.id !== `tab-${name}`; });
  if (name === 'ws' && bench) requestAnimationFrame(() => bench.ws.fitToBounds());
}
let toastTimer = null;
function toast(text, kind = '') {
  const t = $('toast'); t.textContent = text; t.className = `toast ${kind}`; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, kind === 'bad' ? 6000 : 3000);
}

async function attach(device, sim) {
  const link = new UsbLink(device, { gapMs: 100 });
  await link.open();
  // the shell of an otd with the pairing lock needs this browser's token (sent inside AUTH); the Scope never asks at the scope by itself
  S.link = link; S.gated = new GatedLink(link, new Pairing({ link }), { interactive: false }); S.scope = new Scope(S.gated); S.device = device; S.sim = sim; S.connectError = null; S.connectKind = null;
  setBadge(sim ? 'simulator' : `connected: ${device.productName || 'DSO'}`, sim ? 'sim' : 'on');
  $('btnConnect').hidden = true; $('btnSim').hidden = true; $('btnDisconnect').hidden = false;
  $('simSourceBox').hidden = !sim;
  hideBanner();
  hub.attach(link, { sim, simScope: sim ? device.scope : null, name: device.productName || 'scope' });
  if (sim) $('simSource').value = device.scope.sourceName;
  hub.start();
  pairDiag.refresh();
}

async function connectReal() {
  hideBanner();
  let device = null;
  try {
    device = await requestDevice();
    S.device = device;
    await attach(device, false);
  } catch (e) {
    const ex = explainUsbError(e, platform);
    S.lastError = String(e.message || e); S.connectError = S.lastError; S.connectKind = ex.kind; S.device = device;
    if (ex.kind === 'cancelled') { showBanner(ex.title, ex.steps, 'info'); return; }
    setBadge('connection failed', 'err');
    showBanner(ex.title, [...ex.steps, `Technical detail: ${S.lastError}`]);
    if (device) { try { await device.close(); } catch (_) { /* ignore */ } }
  }
}

async function connectSim() {
  // the simulated scope locks its shell like otd does (docs/host_api.md section 11); ?simpair=0 switches that off, =allow|deny|timeout|manual picks what the simulated user does
  const sp = params.get('simpair');
  const pairing = sp === '0' ? false : { decision: ['allow', 'deny', 'timeout', 'manual'].includes(sp) ? sp : 'manual', decideAfterMs: +(params.get('simdecide') || 2000), fault: params.get('simfault') || null };
  try { await attach(new SimUsbDevice({ drift: params.has('drift') ? +params.get('drift') : 0.12, pairing }), true); } catch (e) { showBanner('Simulator failed', [String(e.message || e)]); }
}

async function disconnect() {
  await hub.detach();
  if (S.link) await S.link.close();
  S.link = S.gated = S.scope = S.device = null; S.sim = false;
  setBadge('not connected', 'off'); pairDiag.refresh();
  $('btnConnect').hidden = false; $('btnSim').hidden = false; $('btnDisconnect').hidden = true; $('simSourceBox').hidden = true;
  hideBanner();
}

hub.on('error', (e) => {
  const ex = explainUsbError(e, platform);
  showBanner(`Live view stopped: ${ex.title}`, [...ex.steps, `Technical detail: ${e.message || e}`]);
  setBadge('link error', 'err');
});
hub.on('toast', (t) => toast(t.text, t.kind));
// device profile (experimental): a unit that does not match its profile is read only; say so once per connection, at the top (details: Status widget, `opentrace profile`)
let profileShown = null;
hub.on('status', (st) => {
  const pr = st && st.profile;
  if (!pr || !pr.locked || profileShown === pr.fingerprint + pr.state) return;
  profileShown = pr.fingerprint + pr.state;
  showBanner(`Device profile: ${pr.state}`, [pr.text + '.', pr.reason + '.', `Fingerprint ${pr.fingerprint}. The scope is not written to; the original program is the way to use it. To get this model supported: docs/CONTRIBUTING-DEVICES.md (the command \`opentrace dump-system\` only reads).`]);
});
hub.on('conn', () => { profileShown = null; });
// a fault of the page itself (a JavaScript error that nothing caught) is shown as such, never as a USB problem
function showProgramFault(e) {
  const ex = explainUsbError(e && typeof e === 'object' ? e : new Error(String(e)), platform);
  if (ex.kind !== 'program' && ex.kind !== 'refused') return;
  showBanner(ex.title, ex.steps); setBadge('program error', 'err');
}
window.addEventListener('error', (ev) => { if (ev.error) showProgramFault(ev.error); else if (ev.message) showProgramFault(Object.assign(new Error(ev.message), { stack: `at ${ev.filename}:${ev.lineno}:${ev.colno}` })); });
window.addEventListener('unhandledrejection', (ev) => showProgramFault(ev.reason));

const STAGE_LABEL = { host: 'Host and browser', usb: 'USB descriptors', link: 'Link test', device: 'Device reads', registers: 'Registers', selftest: 'Self-test', variant: 'Device variant' };

async function runDiagnosis() {
  const btn = $('btnDiag'); btn.disabled = true;
  const wasLive = hub.live;
  await hub.pause();
  const list = $('stages'); list.replaceChildren();
  const rows = {};
  for (const k of Object.keys(STAGE_LABEL)) { rows[k] = el('li', {}, el('span', { textContent: STAGE_LABEL[k] }), el('span', { className: 'st', textContent: 'waiting' })); list.append(rows[k]); }
  const onProgress = (stage, state, detail) => {
    const r = rows[stage]; if (!r) return;
    r.className = state; r.lastChild.textContent = state === 'error' ? `error: ${detail || ''}` : state;
  };
  const nav = navigator;
  let granted = 0;
  try { if (webUsbAvailable()) granted = (await nav.usb.getDevices()).length; } catch (_) { /* ignore */ }
  const arch = nav.userAgentData && nav.userAgentData.getHighEntropyValues ? await nav.userAgentData.getHighEntropyValues(['architecture', 'platform']).catch(() => ({})) : {};
  const env = { ua, platformName: arch.platform || (nav.userAgentData && nav.userAgentData.platform) || nav.platform || '', arch: arch.architecture || 'unknown',
    webusb: webUsbAvailable(), secure: window.isSecureContext, grantedDevices: granted, lastError: S.lastError };
  try {
    if (S.gated) S.gated.interactive = false;  // the diagnosis never asks at the scope: it uses the token this browser holds or leaves the shell fields out
    const body = await collect({ scope: S.scope, link: S.link, device: S.device, sim: S.sim, env, connectError: S.connectError, connectKind: S.connectKind, onProgress });
    const words = $('extraWords').value.split(',').map((s) => s.trim()).filter(Boolean);
    S.shellLocked = !!body.shellLocked;
    S.report = assembleReport(body, { sim: S.sim, connected: !!S.scope, userNotes: [$('userNote').value], extraWords: words, panel: S.panel });
    showReport();
    selectTab('report');
  } catch (e) {
    showBanner('Diagnosis failed unexpectedly', [String(e.message || e)]);
  } finally { btn.disabled = false; if (wasLive && S.scope) hub.start(); }
}

function showReport() {
  const r = S.report;
  if (!r) return;
  $('reportPairBox').hidden = !S.shellLocked;
  const v = validateReport(r);
  $('reportStatus').textContent = `${r.schema}, created ${r.created}, ${r.tool && r.tool.name} ${r.tool && r.tool.version}${r.mode && r.mode.sim ? ' (simulator data)' : ''}${v.ok ? '' : ' - notes: ' + v.problems.join('; ')}`;
  const p = r.privacy;
  const box = $('privacyBox');
  if (p) {
    box.hidden = false;
    box.textContent = `Privacy: redaction applied (${Object.entries(p.redactions || {}).map(([k, n]) => `${k} ${n}`).join(', ')}), ${p.dropped_lines} secret-looking lines dropped. Never included: ${(p.never_included || []).join(', ')}. Read the preview before sharing.`;
  } else box.hidden = true;
  $('pvMd').classList.toggle('active', S.preview === 'md'); $('pvJson').classList.toggle('active', S.preview === 'json');
  $('preview').textContent = S.preview === 'md' ? renderMarkdown(r) : JSON.stringify(r, null, 2);
}

function needReport() { if (!S.report) { $('reportStatus').textContent = 'No report yet. Run a diagnosis or load a .json file.'; return false; } return true; }

async function loadReportFile(file) {
  try {
    const obj = JSON.parse(await file.text());
    const v = validateReport(obj);
    if (!obj || typeof obj.schema !== 'string' || !obj.schema.startsWith('opentrace-diag/')) throw new Error(v.problems[0] || 'not an OpenTrace report');
    S.report = obj; showReport(); selectTab('report');
  } catch (e) { showBanner('This file cannot be shown', [String(e.message || e), 'Expected a .json written by "Run diagnosis" or by `python3 -m opentrace diag`.']); }
}

function init() {
  $('ver').textContent = WEB_VERSION;
  document.querySelectorAll('#tabs button').forEach((b) => b.addEventListener('click', () => selectTab(b.dataset.tab)));
  $('btnConnect').addEventListener('click', connectReal);
  $('btnSim').addEventListener('click', connectSim);
  $('btnDisconnect').addEventListener('click', disconnect);
  $('simSource').replaceChildren(...Object.entries(SIM_SOURCES).map(([k, d]) => el('option', { value: k, textContent: d.label })));
  $('simSource').addEventListener('change', () => hub.setSimSource($('simSource').value));
  hub.on('simsource', (n) => { $('simSource').value = n; });
  bench = initWorkbench({ hub, root: $('ws'), bar: $('wsbar'), toast });
  const preset = params.get('preset');
  if (preset && PRESETS[preset]) bench.applyPreset(preset, true);
  for (const name of (params.get('add') || '').split(',').filter(Boolean)) bench.ws.add(name);   // ?add=ai,trend places more widgets
  if (params.get('busview')) { const w = bench.ws.wins.find((x) => x.type === 'busdec'); if (w && w.inst.api) w.inst.api.setView(params.get('busview')); }   // ?busview=packets selects a tab of the bus decoder (screenshots)
  if (params.get('wide') === 'busdec') {                 // screenshots: the bus decoder across the whole width under the scope view
    const l = presetLayout('bus', bench.ws.bounds, bench.ws.grid), bw = l.widgets.find((w) => w.type === 'busdec'), sc = l.widgets.find((w) => w.type === 'scope');
    bw.w = sc.w; l.widgets = l.widgets.filter((w) => w.type === 'scope' || w.type === 'busdec'); bench.ws.load(l);
    if (params.get('busview')) { const w = bench.ws.wins.find((x) => x.type === 'busdec'); if (w && w.inst.api) w.inst.api.setView(params.get('busview')); }
  }
  if (params.get('wide') === 'frontpanel' || params.get('wide') === 'vertical') {     // screenshots: scope strip on top, the front panel and the Vertical widget below
    const b = bench.ws.bounds, g = bench.ws.grid, fpFirst = params.get('wide') === 'frontpanel';
    const items = [{ type: 'scope', x: 0, y: 0, w: 24, h: 4 }, { type: 'frontpanel', x: 0, y: 4, w: fpFirst ? 15 : 12, h: 10 }, { type: 'vertical', x: fpFirst ? 15 : 12, y: 4, w: fpFirst ? 9 : 12, h: 10 }];
    bench.ws.load(serializeLayout({ name: 'Panel', grid: g, widgets: items.map((it, i) => ({ id: `${it.type}-1`, type: it.type, ...unitsToRect(it, PRESET_COLS, PRESET_ROWS, b, g), mode: 'normal', state: {} })) }));
  }
  if (params.get('interval')) hub.setInterval(Math.max(30, +params.get('interval') || 500));   // ?interval=100 for fast screenshots
  if (params.get('cursors') === '1') hub.setCursors({ t: { on: true, a: -300, b: 300 }, v: { on: true, a: -50, b: 50 } });
  $('btnTheme').addEventListener('click', () => bench.toggleTheme());
  $('btnScaleUp').addEventListener('click', () => bench.stepScale(1));
  $('btnScaleDn').addEventListener('click', () => bench.stepScale(-1));
  $('btnDiag').addEventListener('click', runDiagnosis);
  pairDiag = mountPairingPanel($('diagPairing'), { getLink: () => S.link, getGated: () => S.gated, getSim: () => (S.sim && S.device && S.device.scope.pair) || null,
    why: 'The full diagnosis reads system files through the shell of the scope, which otd allows only for a paired browser. Without pairing the report is still made, and says which fields it left out.' });
  $('btnReportPair').addEventListener('click', async () => {
    if (S.gated) S.gated.interactive = false;
    selectTab('diag');
    try { await pairDiag.pair('diagnosis'); await runDiagnosis(); } catch (_) { /* the Pairing section shows why it failed */ }
  });
  $('btnDlJson').addEventListener('click', () => { if (needReport()) downloadText(`${fileStem(S.report)}.json`, JSON.stringify(S.report, null, 2) + '\n', 'application/json'); });
  $('btnDlMd').addEventListener('click', () => { if (needReport()) downloadText(`${fileStem(S.report)}.md`, renderMarkdown(S.report) + '\n', 'text/markdown'); });
  $('btnCopy').addEventListener('click', async () => {
    if (!needReport()) return;
    try { await navigator.clipboard.writeText(renderMarkdown(S.report)); $('reportStatus').textContent = 'Ticket text copied to the clipboard.'; } catch (e) { $('reportStatus').textContent = `Copy failed (${e.message}); use the download instead.`; }
  });
  $('btnIssue').addEventListener('click', () => {
    if (!needReport()) return;
    const url = issueUrl(S.report, $('repoKind').value, $('repoUrl').value);
    if (!url) { $('reportStatus').textContent = 'Enter the https:// address of the issue tracker (for example https://github.com/owner/repo).'; return; }
    window.open(url, '_blank', 'noopener');
  });
  $('panelLoad').addEventListener('change', async (e) => {
    const f = e.target.files[0]; e.target.value = '';
    if (!f) return;
    try {
      const obj = JSON.parse(await f.text());
      const chk = sanitizePanel(obj);
      if (!chk.clean) throw new Error(chk.error);
      S.panel = obj;
      $('panelStatus').textContent = `panel.json attached: ${Object.entries(chk.clean.counts).map(([k, n]) => `${k} ${n}`).join(', ')}. It is added to the next report.`;
    } catch (err) { S.panel = null; $('panelStatus').textContent = `panel.json not used: ${err.message || err}`; }
  });
  $('fileLoad').addEventListener('change', (e) => { if (e.target.files[0]) loadReportFile(e.target.files[0]); e.target.value = ''; });
  $('pvMd').addEventListener('click', () => { S.preview = 'md'; showReport(); });
  $('pvJson').addEventListener('click', () => { S.preview = 'json'; showReport(); });
  $('repoUrl').value = localStorage.getItem('opentrace.repoUrl') || '';
  $('repoUrl').addEventListener('change', () => localStorage.setItem('opentrace.repoUrl', $('repoUrl').value));

  const sup = browserSupport(ua, webUsbAvailable(), window.isSecureContext);
  if (!sup.ok) { $('btnConnect').disabled = true; showBanner(sup.title, [sup.text]); }
  if (webUsbAvailable()) navigator.usb.addEventListener('disconnect', (e) => { if (S.device === e.device) { disconnect().then(() => showBanner('The scope was disconnected', ['Plug it in again and click "Connect scope".'])); } });
  if (params.get('sim') === '1') {
    connectSim().then(async () => {
      const s = params.get('source'); if (s && SIM_SOURCES[s]) hub.setSimSource(s);
      // simulator only, for tests and screenshots: ?gate=closed|open|locked, ?relays=N (quota already used), ?vdemo=1 (three vertical changes)
      const gate = params.get('gate'), relays = params.get('relays');
      if ((gate && GATE_MODES.includes(gate)) || relays) await hub.setSimGate(GATE_MODES.includes(gate) ? gate : undefined, relays ? Math.max(0, Math.min(40, +relays || 0)) : undefined);
      if (params.get('vdemo') === '1') { await hub.cycle(); for (const [ch, c] of [[1, { vdiv: 2 }], [1, { coupling: 'ac' }], [2, { bwLimit: true }], [2, { position: 1 }]]) { try { await hub.verticalSet(ch, c); } catch (e) { console.warn(e.message); } } }
    });
  }
  installAgent(hub);                       // window.opentraceAgent: reads always, changes only when the user allows them in the AI panel
  initInstallTab({ platform });
  document.querySelectorAll('[data-help-usb]').forEach((a) => a.addEventListener('click', (e) => { e.preventDefault(); selectTab('help'); }));
  window.__opentrace = { S, hub, bench };
}
init();
