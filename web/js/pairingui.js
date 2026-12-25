// The "Pairing" section of the page (Install tab, Diagnosis tab, the Pairing widget): whether this browser may use the shell lock of otd, the button that
// asks the scope, the large "press the blinking MATH key" box with its countdown, the list of paired programs and "Revoke this browser".
// The logic is js/pairing.js (DOM free); this file only draws it. The token is never shown here, nor put in any text of the page.
import { el } from './ui.js';
import { Pairing, GatedLink, defaultLabel, explainPairingError, formatAge, isPairingError, PairingError, LABEL_MAX, KEY_NAME } from './pairing.js';

/**
 * root: the element to fill. opts:
 *   getLink()    the link of the scope this section is about (a UsbLink), or null when none is connected
 *   getGated()   optional: the GatedLink around it; reset after a change of the pairing
 *   getSim()     optional: the SimPairing of the simulated scope (adds the buttons of "the key at the scope")
 *   why          one line under the title: what pairing is needed for here
 *   onChange()   called after a pairing was made or revoked
 * Returns { refresh(), pair(reason), pairing(), destroy() }.
 */
export function mountPairingPanel(root, opts) {
  const S = { pairing: null, link: null, busy: false, flight: null, status: null, last: null };
  const label = el('input', { type: 'text', maxLength: LABEL_MAX, value: defaultLabel(), autocomplete: 'off', class: 'pr-label', attrs: { 'aria-label': 'Name shown on the scope', spellcheck: 'false' } });
  const badge = el('span', { class: 'badge off pr-badge', textContent: 'no scope' });
  const intro = el('p', { class: 'muted pr-why', textContent: opts.why || '' });
  const info = el('p', { class: 'pr-info' });
  const bPair = el('button', { type: 'button', class: 'primary pr-pair', textContent: 'Pair this browser', on: { click: () => { flightPair('click').catch(() => {}); } } });
  const bRevoke = el('button', { type: 'button', class: 'pr-revoke', textContent: 'Revoke this browser', on: { click: () => revoke() } });
  const bRefresh = el('button', { type: 'button', textContent: 'Check', title: 'Ask the scope again', on: { click: () => refresh() } });
  const bCancel = el('button', { type: 'button', textContent: 'Cancel', on: { click: () => { if (S.pairing) S.pairing.cancel(); } } });
  const askTitle = el('div', { class: 'pr-ask-title' });
  const keyBox = el('span', { class: 'pr-key', textContent: KEY_NAME });
  const askSub = el('div', { class: 'pr-ask-sub' });
  const bar = el('div', { class: 'pr-bar', attrs: { role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': '30', 'aria-label': 'Time left to press the key' } }, el('i'));
  const secs = el('span', { class: 'pr-secs' });
  const ask = el('div', { class: 'pr-ask', hidden: true, attrs: { role: 'alert' } }, askTitle, el('div', { class: 'pr-ask-row' }, keyBox, askSub), el('div', { class: 'pr-ask-row' }, bar, secs, bCancel));
  const result = el('div', { class: 'pr-result', hidden: true, attrs: { role: 'status', 'aria-live': 'polite' } });
  const clients = el('ul', { class: 'pr-clients' });
  const clientsHead = el('h5', { textContent: 'Programs the scope trusts', hidden: true });
  const storeNote = el('p', { class: 'muted pr-store', hidden: true });
  const simBox = el('div', { class: 'pr-sim', hidden: true });

  root.classList.add('pairing');
  root.replaceChildren(
    el('div', { class: 'pr-head' }, el('h3', { textContent: 'Pairing' }), badge, el('span', { class: 'win-spacer' }), bRefresh), intro, info,
    el('div', { class: 'pr-actions' }, el('label', { class: 'pr-lab' }, el('span', { class: 'muted', textContent: 'Name shown on the scope' }), label), bPair, bRevoke),
    ask, result, clientsHead, clients, storeNote, simBox);

  function pairingOf() {
    const link = opts.getLink();
    if (!link) { S.pairing = null; S.link = null; return null; }
    if (link !== S.link || !S.pairing) { S.link = link; S.pairing = new Pairing({ link }); S.pairing.onChange(paint); }
    return S.pairing;
  }

  function setBadge(text, cls) { badge.textContent = text; badge.className = `badge ${cls} pr-badge`; }
  function showResult(kind, title, steps = []) {
    result.hidden = false; result.className = `pr-result ${kind}`;
    result.replaceChildren(el('b', { textContent: title }), steps.length ? el('ul', {}, ...steps.map((s) => el('li', { textContent: s }))) : null);
  }
  function showError(e) {
    const ex = explainPairingError(isPairingError(e) ? e : new PairingError('bad', String((e && e.message) || e)));
    showResult('bad', ex.title, ex.steps);
  }

  function paint(st) {
    const asking = st.phase === 'asking' || st.phase === 'waiting';
    ask.hidden = !asking;
    if (asking) {
      askTitle.textContent = `Press the blinking ${KEY_NAME} key on the scope`;
      askSub.textContent = st.phase === 'asking' ? 'Asking the scope ...' : `A large question with the name "${st.label}" is on its screen. Press ${KEY_NAME} to allow; any other key denies.`;
      const left = Math.max(0, st.secsLeft || 0);
      bar.firstChild.style.width = `${Math.min(100, (left / 30) * 100)}%`;
      bar.setAttribute('aria-valuenow', String(left));
      secs.textContent = st.phase === 'waiting' ? `${left} s left` : '';
    }
    bPair.disabled = asking || !S.link;
    label.disabled = asking;
  }

  async function paintStatus() {
    const p = pairingOf();
    paintSim();
    storeNote.hidden = true; clients.replaceChildren(); clientsHead.hidden = true; bRevoke.hidden = true;
    if (!p) { setBadge('no scope', 'off'); info.textContent = 'Connect the scope (or the simulator) first.'; bPair.disabled = true; bRefresh.disabled = true; return; }
    bRefresh.disabled = false; bPair.disabled = false;
    setBadge('checking ...', 'off');
    let st;
    try { st = await p.status({ verify: true }); } catch (e) {
      S.status = null; setBadge('no answer', 'err'); info.textContent = 'The scope did not answer the pairing question. Check the connection and press "Check".'; return;
    }
    S.status = st;
    if (!st.supported) {
      setBadge('not needed', 'off'); bPair.disabled = true;
      info.textContent = 'This scope runs the original program or an OpenTrace without the shell lock: shell commands and file transfers need no pairing.';
    } else if (!st.lockOn) {
      setBadge('lock off', 'sim'); bPair.disabled = true;
      info.textContent = 'The shell lock of this scope is switched off (a test build): nothing needs pairing.';
    } else if (st.paired && st.valid !== false) {
      setBadge('paired', 'on'); bPair.textContent = 'Pair again';
      info.textContent = 'This browser may run shell commands and write files on the scope (used by the installer and the full diagnosis). Other pages cannot use this: the token stays in this browser, for this address only.';
      bRevoke.hidden = false;
      try { const l = await p.list(); paintList(l); } catch (e) { if (!isPairingError(e)) throw e; await paintStatus(); return; }
    } else {
      setBadge('not paired', 'sim'); bPair.textContent = 'Pair this browser';
      info.textContent = st.valid === false
        ? 'The scope no longer accepts the token of this browser (revoked at the scope, or another scope). It was removed here.'
        : `This browser is not paired. The installer (for an update of an installed OpenTrace) and the full diagnosis need it once: click "Pair this browser", then press the blinking ${KEY_NAME} key on the scope.`;
      if (st.lockedOut) info.textContent += ' The scope is locked out right now (three unanswered questions): wait up to 5 minutes.';
    }
    if (!p.store.persistent && p.store.note) { storeNote.hidden = false; storeNote.textContent = p.store.note; }
    else if (st.supported && st.lockOn) { storeNote.hidden = false; storeNote.textContent = 'The token is kept in this browser (IndexedDB of this page), never sent anywhere but to the scope, and never put in a report or a log.'; }
  }

  function paintList(l) {
    clientsHead.hidden = !l.clients.length;
    clients.replaceChildren(...l.clients.map((c) => el('li', { class: c.thisBrowser ? 'me' : '' },
      el('span', { class: 'pr-c-label', textContent: c.label }),
      el('span', { class: 'muted', textContent: `${formatAge(c.created, l.deviceTime) === 'age unknown' ? 'age unknown' : `paired ${formatAge(c.created, l.deviceTime)}`}, last used ${formatAge(c.lastUsed, l.deviceTime)}` }),
      c.thisBrowser ? el('span', { class: 'badge on', textContent: 'this browser' }) : null)));
  }

  function paintSim() {
    const sim = opts.getSim && opts.getSim();
    simBox.hidden = !sim;
    if (!sim) return;
    const mode = el('select', { class: 'pr-sim-mode', attrs: { 'aria-label': 'What the simulated user does' } },
      ...[['manual', 'wait for my key press'], ['allow', 'press MATH after 2 s'], ['deny', 'press another key after 2 s'], ['timeout', 'press nothing']].map(([v, t]) => el('option', { value: v, textContent: t })));
    mode.value = sim.decision; mode.addEventListener('change', () => { sim.decision = mode.value; sim.decideAfterMs = 2000; });
    const fault = el('select', { class: 'pr-sim-fault', attrs: { 'aria-label': 'Simulated fault' } },
      ...[['', 'no fault'], ['locked', 'locked out'], ['full', 'list full'], ['storage', 'file not writable'], ['norandom', 'no random source'], ['busy', 'busy']].map(([v, t]) => el('option', { value: v, textContent: t })));
    fault.value = sim.fault || ''; fault.addEventListener('change', () => { sim.fault = fault.value || null; });
    simBox.replaceChildren(el('b', { textContent: 'Simulator: the key at the scope' }),
      el('div', { class: 'pr-sim-row' },
        el('button', { type: 'button', class: 'pr-sim-allow', textContent: `Press ${KEY_NAME} (allow)`, on: { click: () => { sim.press(true); } } }),
        el('button', { type: 'button', class: 'pr-sim-deny', textContent: 'Press another key (deny)', on: { click: () => { sim.press(false); } } }),
        el('button', { type: 'button', textContent: 'Revoke all (System page)', on: { click: () => { sim.revokeAll(); refresh(); } } }),
        mode, fault));
  }

  /** One pairing at a time: a second call (the installer asks while the user already clicked) waits for the one in flight. */
  function flightPair(reason) {
    if (S.flight) return S.flight;
    const p = pairingOf();
    if (!p) { showError(new PairingError('no-link', 'no scope is connected')); return Promise.reject(new PairingError('no-link', 'no scope is connected')); }
    result.hidden = true;
    if (reason === 'revoked') showResult('bad', 'The scope no longer trusts this browser', ['Pair again to continue: press the blinking MATH key on the scope.']);
    else if (reason && reason !== 'click') showResult('info', 'The scope needs your OK', [`Press the blinking ${KEY_NAME} key on the scope to let this page continue.`]);
    try { root.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (_) { /* old browser */ }
    S.flight = p.pair({ label: label.value.trim() || defaultLabel() }).then(async (r) => {
      showResult('ok', `Paired: the scope allows this browser`, [r.persistent ? 'The token is saved in this browser. You will not be asked again for this scope.' : 'The token is kept for this page only (the browser offers no storage here): after a reload you pair again.']);
      if (opts.getGated && opts.getGated()) opts.getGated().reset();
      if (opts.onChange) opts.onChange('paired');
      await paintStatus();
      return r;
    }, (e) => { showError(e); paint({ phase: 'idle' }); if (isPairingError(e)) paintStatus(); throw e; }).finally(() => { S.flight = null; });
    return S.flight;
  }
  async function revoke() {
    const p = pairingOf(); if (!p) return;
    if (!window.confirm('Revoke this browser?\n\nThe scope forgets this browser and the shell and file commands are locked again for it. You can pair again at any time.')) return;
    try {
      const r = await p.revoke();
      showResult('ok', 'This browser was revoked', [r.persistent ? 'The scope forgot this browser and its token was deleted here.' : 'The scope forgot this browser for now, but could not write its pairing file: it may come back after a restart of the scope. Use REVOKE ALL on its System page to be sure.']);
      if (opts.getGated && opts.getGated()) opts.getGated().reset();
      if (opts.onChange) opts.onChange('revoked');
    } catch (e) { showError(e); }
    await paintStatus();
  }
  async function refresh() { await paintStatus(); }

  paint({ phase: 'idle' });
  paintStatus();
  return { refresh, pair: (reason) => flightPair(reason || 'click'), pairing: () => pairingOf(), paintSim, destroy() { root.replaceChildren(); } };
}

/** The ensurePaired hook of a GatedLink for a page: shows the question in the given panel and resolves when the user paired. */
export function ensurePairedVia(panel) {
  return async ({ reason }) => { await panel.pair(reason); };
}

export { GatedLink };
