// Tests of the pairing with the shell lock of otd (docs/host_api.md section 11): frames against the examples of the document, the token store, the
// redaction of tokens, the state machine and its failure cases, the GatedLink against the simulated scope, the installer against the gated mock device, the
// diagnosis without a token. The scope's side is js/simpair.js (the same class the simulator and the install mock use).
import { buildFrame, HEAD_DEBUG, HEAD_NORMAL } from '../js/frame.js';
import { UsbLink } from '../js/usb.js';
import { SimUsbDevice } from '../js/sim.js';
import { SimPairing, REFUSAL_TEXT } from '../js/simpair.js';
import * as P from '../js/pairing.js';
import { Redactor, redactReport, registerSecret, forgetSecret, secretCount, scrubSecrets } from '../js/redact.js';
import { Scope } from '../js/protocol.js';
import { collect } from '../js/diag.js';
import { assembleReport } from '../js/report.js';
import { renderMarkdown } from '../js/ticket.js';
import { md5hex } from '../js/install/md5.js';
import { FILE_BY_SLOT, FAST_SLOTS } from '../js/install/manifest.js';
import { StepLog } from '../js/install/steps.js';
import * as SM from '../js/install/stateMachine.js';
import { explainInstallError } from '../js/install/explain.js';
import { detectKind } from '../js/install/link.js';
import { InstallMockDevice } from './install_mock.js';

const enc = new TextEncoder();
const FAST_TIMING = { handoverWaitMs: 5, watchdogWaitMs: 5, pollIntervalMs: 5, pollAttempts: 4, startOtdWaitMs: 5 };
const TOKEN = Uint8Array.from({ length: 16 }, (_, i) => 0xa0 + i);
const hexOf = P.toHex;

/** A link that talks to a SimPairing directly (no USB, no timers): replies are checked against the command number the real link waits for. */
function directLink(pair, inner = () => new Uint8Array(0)) {
  return {
    sent: [],
    async request(head, cmd, payload, opts = {}) {
      this.sent.push({ head, cmd, payload: Uint8Array.from(payload) });
      const { cmd: rc, out } = pair.handleFrame(head, cmd, payload, inner);
      if (rc !== (opts.replyCmd ?? cmd)) throw new Error(`reply 0x${rc.toString(16)} is not the one the caller waits for (0x${(opts.replyCmd ?? cmd).toString(16)})`);
      return out;
    },
    async flush() {},
  };
}
function fakeClock() {
  const c = { t: 0 };
  c.now = () => c.t; c.sleep = async (ms) => { c.t += ms; };
  return c;
}
function fixture(pairOpts = {}, pairingOpts = {}) {
  const clock = fakeClock();
  const pair = new SimPairing({ now: clock.now, gapMs: 0, decideAfterMs: 1200, ...pairOpts });
  const link = directLink(pair, (h, c, p) => (c === 0x11 ? enc.encode(`ran: ${new TextDecoder().decode(p)}\n`) : new Uint8Array(0)));
  const store = new P.TokenStore(null);
  const pairing = new P.Pairing({ link, store, sleep: clock.sleep, now: clock.now, pollMs: 500, waitMs: 45000, random: (() => { let k = 0; return (n) => { k++; return Uint8Array.from({ length: n }, (_, i) => (i + k) & 255); }; })(), ...pairingOpts });
  return { clock, pair, link, store, pairing };
}
const fakeIdb = () => {         // just enough of IndexedDB for IdbBackend: open / upgrade, one object store with keyPath, get / put / delete / getAll in transactions
  const data = new Map(); let created = false;
  const req = (fn) => { const r = {}; queueMicrotask(() => { r.result = fn(); r.onsuccess && r.onsuccess(); }); return r; };
  const db = { createObjectStore() { created = true; }, transaction() { const tx = {}; const st = {
    get: (k) => req(() => data.get(k)), put: (v) => req(() => { data.set(v.devid, JSON.parse(JSON.stringify(v))); }), delete: (k) => req(() => { data.delete(k); }), getAll: () => req(() => [...data.values()]) };
    tx.objectStore = () => st; setTimeout(() => tx.oncomplete && tx.oncomplete(), 0); return tx; } };
  return { data, open() { const r = { result: db }; setTimeout(() => { if (!created && r.onupgradeneeded) r.onupgradeneeded(); r.onsuccess && r.onsuccess(); }, 0); return r; } };
};

export function registerPairing({ test, eq, ok, throws, rejects, bytes }) {
  // ---------- frames: the examples of host_api.md 11.1 and 11.5 ----------
  test('pairing frames: AUTH around a shell command = C 0x52 [token][0x11]"ls /own" (11.5), checksum and length', () => {
    const f = buildFrame(HEAD_DEBUG, P.AUTH_CMD, P.buildAuthPayload(TOKEN, 0x11, enc.encode('ls /own')));
    eq(f[0], 0x43); eq(f[3], 0x52); eq(f[1] | (f[2] << 8), 1 + 16 + 1 + 7 + 1); eq(f.length, 3 + 1 + 16 + 1 + 7 + 1);
    eq(Array.from(f.slice(4, 20)), Array.from(TOKEN)); eq(f[20], 0x11); eq(new TextDecoder().decode(f.slice(21, 28)), 'ls /own');
    eq(f[f.length - 1], f.slice(0, -1).reduce((a, b) => (a + b) & 255, 0));
  });
  test('pairing frames: the file read 0x10 goes with head S, everything else with head C (11.1)', () => {
    eq(P.headFor(0x10), HEAD_NORMAL); for (const c of [0x11, 0x50, 0x7d, 0x7e, 0x51, 0x52]) eq(P.headFor(c), HEAD_DEBUG);
    const f = buildFrame(P.headFor(0x10), P.AUTH_CMD, P.buildAuthPayload(TOKEN, 0x10, enc.encode('/own/count')));
    eq(f[0], 0x53); eq(f[3], 0x52); eq(f[20], 0x10);
  });
  test('pairing frames: PAIR_REQUEST = 00 <nonce 16> "my program", STATUS = 01 <nonce>, INFO = 04, LIST = 02, REVOKE = 03 (11.2, 11.5)', () => {
    const nonce = Uint8Array.from({ length: 16 }, (_, i) => i);
    const r = P.pairRequestPayload(nonce, 'my program');
    eq(r[0], 0); eq(Array.from(r.slice(1, 17)), Array.from(nonce)); eq(new TextDecoder().decode(r.slice(17)), 'my program');
    eq(Array.from(P.pairStatusPayload(nonce)), [1, ...nonce]); eq(Array.from(P.PAIR_INFO_PAYLOAD), [4]); eq(Array.from(P.PAIR_LIST_PAYLOAD), [2]); eq(Array.from(P.PAIR_REVOKE_PAYLOAD), [3]);
  });
  test('pairing frames: label rules (1 to 24 printable ASCII), a wrong token length, the loop of the locked set', () => {
    P.checkLabel('a'); P.checkLabel('x'.repeat(24));
    for (const bad of ['', 'x'.repeat(25), 'tab\there', 'umlaut ä', '   ', null]) throws(() => P.checkLabel(bad), /label/);
    throws(() => P.buildAuthPayload(new Uint8Array(15), 0x11), /16 bytes/);
    eq([...P.LOCKED_CMDS].sort((a, b) => a - b), [0x10, 0x11, 0x50, 0x7d, 0x7e]);
  });
  test('pairing frames: replies of the document (waiting, allowed with token, INFO, LIST)', () => {
    const devid = [1, 2, 3, 4, 5, 6, 7, 8];
    const w = P.parsePairReply(Uint8Array.from([1, ...devid, 0x1e, 0, ...enc.encode('waiting for the key at the scope')]));
    eq(w.status, P.ST.PENDING); eq(w.devid, '0102030405060708'); eq(w.secs, 30); eq(w.message, 'waiting for the key at the scope');
    const a = P.parsePairReply(Uint8Array.from([0, ...devid, 0, 0, ...TOKEN]));
    eq(a.status, 0); eq(hexOf(a.token), hexOf(TOKEN)); ok(!('message' in a && a.message));
    const info = P.parseInfo(Uint8Array.from([0, 1 | 8, 3, ...devid]));
    eq(info, { lockOn: true, questionUp: false, lockedOut: false, devidKnown: true, count: 3, devid: '0102030405060708' });
    eq(P.parseInfo(Uint8Array.from([0, 1 | 2 | 4, 0, ...devid])).questionUp, true);
    throws(() => P.parsePairReply(new Uint8Array(0)), /does not know pairing/); throws(() => P.parseInfo(new Uint8Array(0)), /does not know pairing/);
    const list = P.parseList(Uint8Array.from([0, 2, 100, 0, 0, 0, 10, 0, 0, 0, 20, 0, 0, 0, 1, 3, ...enc.encode('abc'), 5, 0, 0, 0, 0, 0, 0, 0, 0, 2, ...enc.encode('xy')]));
    eq(list.deviceTime, 100); eq(list.clients, [{ created: 10, lastUsed: 20, thisBrowser: true, label: 'abc' }, { created: 5, lastUsed: null, thisBrowser: false, label: 'xy' }]);
    eq(P.formatAge(10, 100), '2 min ago'); eq(P.formatAge(95, 100), 'just now'); eq(P.formatAge(0, 100), 'age unknown'); eq(P.formatAge(10, 0), 'age unknown');
  });
  test('pairing frames: the refusal of every locked command is recognised, other replies are not', () => {
    const r = Uint8Array.from([0, 1, ...enc.encode(REFUSAL_TEXT)]), f = Uint8Array.from([3, 1, ...enc.encode(REFUSAL_TEXT)]);
    for (const c of [0x11, 0x50, 0x7d, 0x7e]) ok(P.isRefusal(c, r), `0x${c.toString(16)}`);
    ok(P.isRefusal(0x10, f)); ok(!P.isRefusal(0x10, r)); ok(!P.isRefusal(0x11, f));
    ok(!P.isRefusal(0x11, enc.encode('uid=0(root)\n'))); ok(!P.isRefusal(0x50, new Uint8Array(0))); ok(!P.isRefusal(0x50, Uint8Array.from([1]))); ok(!P.isRefusal(0x11, Uint8Array.from([0, 1])));
  });

  // ---------- token store ----------
  test('token store: memory only (no IndexedDB): put, get, delete, the session note', async () => {
    const s = new P.TokenStore(null);
    eq(s.persistent, false); ok(/page is closed/.test(s.note));
    await s.put('0102030405060708', TOKEN, 'lab'); eq(hexOf(await s.get('0102030405060708')), hexOf(TOKEN)); eq(await s.get('ffffffffffffffff'), null);
    eq(await s.list(), [{ devid: '0102030405060708', label: 'lab', created: (await s.list())[0].created }]);
    await s.delete('0102030405060708'); eq(await s.get('0102030405060708'), null);
  });
  test('token store: IndexedDB backend keeps one record per device id, never mixes scopes', async () => {
    const idb = fakeIdb(), s = new P.TokenStore(new P.IdbBackend(idb, 'x'));
    eq(s.persistent, true);
    await s.put('aa', TOKEN, 'one'); await s.put('bb', Uint8Array.from({ length: 16 }, (_, i) => i), 'two');
    eq(hexOf(await s.get('aa')), hexOf(TOKEN)); ok(hexOf(await s.get('bb')) !== hexOf(TOKEN)); eq([...idb.data.keys()].sort(), ['aa', 'bb']);
    const s2 = new P.TokenStore(new P.IdbBackend(idb, 'x'));                  // a new page load: the token is still there
    eq(hexOf(await s2.get('aa')), hexOf(TOKEN)); await s2.delete('aa'); eq(await s2.get('aa'), null); eq((await s2.list()).length, 1);
    ok(s.persistent && s2.persistent);
  });
  test('token store: a backend that fails (private window, blocked) falls back to this session and says so; the token just paired is not lost', async () => {
    const bad = { get: async () => { throw new Error('QuotaExceededError'); }, put: async () => { throw new Error('QuotaExceededError'); }, delete: async () => { throw new Error('x'); }, all: async () => { throw new Error('x'); } };
    const s = new P.TokenStore(bad);
    await s.put('aa', TOKEN, 'lab');
    eq(s.persistent, false); ok(/lasts until this page is closed/.test(s.note)); eq(hexOf(await s.get('aa')), hexOf(TOKEN));
    const noIdb = new P.TokenStore(new P.IdbBackend(null));
    await noIdb.put('aa', TOKEN, 'lab'); eq(noIdb.persistent, false); eq(hexOf(await noIdb.get('aa')), hexOf(TOKEN));
  });

  // ---------- redaction ----------
  test('redact: a registered token is scrubbed from every text, in every spelling, and lines that name a token are dropped', () => {
    const t = Uint8Array.from({ length: 16 }, (_, i) => 0x30 + i * 7), h = hexOf(t);
    registerSecret(t);
    try {
      const red = new Redactor();
      for (const form of [h, h.toUpperCase(), h.match(/../g).join(' '), h.match(/../g).join(':'), btoa(String.fromCharCode(...t))]) {
        const out = red.text(`frame dump ${form} end`);
        ok(!out.toLowerCase().includes(form.toLowerCase()) && out.includes('<redacted>'), `leaked in form ${form}`);
      }
      eq(red.text('keep\nshell token: abcdef\nkeep too'), 'keep\nkeep too');
      const rep = redactReport({ a: { b: [`x ${h} y`] }, note: h }, {});
      ok(!JSON.stringify(rep).includes(h)); eq(scrubSecrets(`z${h}z`), 'z<redacted>z');
      eq(red.text('md5 d41d8cd98f00b204e9800998ecf8427e stays'), 'md5 d41d8cd98f00b204e9800998ecf8427e stays');      // an md5 is not a token
    } finally { forgetSecret(t); }
    ok(scrubSecrets(h) === h, 'forgotten');
  });
  test('redact: a token that is stored or paired is registered at once, and removed again when it is deleted', async () => {
    const s = new P.TokenStore(null), before = secretCount(), tk = Uint8Array.from({ length: 16 }, (_, i) => 0x77 ^ (i * 5));
    await s.put('aa', tk, 'lab'); eq(secretCount(), before + 1); ok(scrubSecrets(`t=${hexOf(tk)}`).includes('<redacted>'));
    await s.delete('aa'); eq(secretCount(), before); eq(scrubSecrets(hexOf(tk)), hexOf(tk));
  });

  // ---------- state machine ----------
  test('pairing: allowed at the scope: request, status every 500 ms, token stored per device id, progress shown (11.2, 11.5)', async () => {
    const { pair, pairing, store, clock } = fixture({ decision: 'allow' });
    const seen = [], phases = [];
    pairing.onChange((s) => phases.push(s.phase));
    const r = await pairing.pair({ label: 'my program', onProgress: (p) => seen.push(p.secsLeft) });
    eq(r.devid, hexOf(pair.devid)); eq(r.label, 'my program'); eq(r.persistent, false);
    ok(seen.length >= 2 && seen[0] === 30 && seen[seen.length - 1] < seen[0], JSON.stringify(seen));
    eq(phases[0], 'asking'); ok(phases.includes('waiting')); eq(phases[phases.length - 1], 'paired');
    eq(hexOf(await store.get(r.devid)).length, 32); eq(pair.clients.length, 1); eq(pair.clients[0].label, 'my program');
    ok(clock.t >= 1200 && clock.t < 3000, `polls took ${clock.t} ms`);
  });
  test('pairing: the nonce is one random value of 16 bytes, sent once; a repeated frame does not start a second question (idempotent)', async () => {
    const { pair, link, pairing } = fixture({ decision: 'allow' });
    await pairing.pair({ label: 'x' });
    const reqs = link.sent.filter((s) => s.cmd === 0x51 && s.payload[0] === 0);
    eq(reqs.length, 1); eq(reqs[0].payload.length, 1 + 16 + 1);
    const again = P.parsePairReply(pair._op(reqs[0].payload.subarray(0), null));      // the same request frame again after a lost reply
    eq(again.status, P.ST.OK); eq(pair.clients.length, 1);
  });
  test('pairing: denied at the scope (another key) -> kind denied, nothing stored, message names the key', async () => {
    const { pairing, store, pair } = fixture({ decision: 'deny' });
    const e = await pairing.pair({ label: 'x' }).then(() => null, (x) => x);
    ok(e instanceof P.PairingError); eq(e.kind, 'denied'); eq(e.status, 2); eq((await store.list()).length, 0); eq(pair.clients.length, 0);
    const ex = P.explainPairingError(e); ok(/MATH/.test(ex.steps.join(' '))); eq(pairing.state.phase, 'failed');
  });
  test('pairing: the question times out at the scope after 30 s -> kind timeout', async () => {
    const { pairing } = fixture({ decision: 'timeout' }, { waitMs: 60000 });
    const e = await pairing.pair({ label: 'x' }).then(() => null, (x) => x);
    eq(e.kind, 'timeout'); eq(e.status, 3); ok(/30 s/.test(P.explainPairingError(e).steps.join(' ')));
  });
  test('pairing: the client gives up after its own limit when the scope keeps answering "pending"', async () => {
    const { pairing } = fixture({ decision: 'manual', askMs: 600000 }, { waitMs: 5000 });
    const e = await pairing.pair({ label: 'x' }).then(() => null, (x) => x);
    eq(e.kind, 'timeout'); eq(e.status, 1);
  });
  test('pairing: three unanswered questions lock the scope for 5 minutes -> locked out with the seconds; paired clients are not affected', async () => {
    const { pairing, pair, clock } = fixture({ decision: 'timeout', askMs: 2000 }, { waitMs: 10000 });
    pair.clients.push({ token: hexOf(TOKEN), label: 'old', created: 1, last: 1 });
    for (let i = 0; i < 3; i++) eq((await pairing.pair({ label: 'x' }).catch((e) => e)).kind, 'timeout');
    const e = await pairing.pair({ label: 'x' }).catch((x) => x);
    eq(e.kind, 'locked'); eq(e.status, 4); ok(e.retryS > 200 && e.retryS <= 300, `retry ${e.retryS}`);
    ok(/5 minutes/.test(P.explainPairingError(e).steps.join(' ')) || /minutes/.test(P.explainPairingError(e).steps.join(' ')));
    ok(pair.valid(TOKEN), 'an existing token still works while new questions are locked');
    clock.t += 301000; ok(!pair.lockedOut);
  });
  test('pairing: list full, file not writable, no random source, busy: each is its own kind, its own advice (11.2 status 5 to 8)', async () => {
    const cases = [['full', 'full', 6, /revoke one|REVOKE ALL/i], ['storage', 'storage', 7, /Power-cycle/], ['norandom', 'norandom', 8, /urandom|random/], ['busy', 'busy', 5, /busy|too soon|Wait/i]];
    for (const [fault, kind, status, re] of cases) {
      const { pairing, store } = fixture({ decision: 'allow', fault });
      const e = await pairing.pair({ label: 'x' }).catch((x) => x);
      eq(e.kind, kind, fault); eq(e.status, status); eq((await store.list()).length, 0);
      ok(re.test(P.explainPairingError(e).steps.join(' ')), `${fault}: ${P.explainPairingError(e).steps.join(' ')}`);
    }
    const f = fixture({ decision: 'allow' }); for (let i = 0; i < 8; i++) f.pair.clients.push({ token: `${i}`.repeat(32), label: `c${i}`, created: 1, last: 1 });
    eq((await f.pairing.pair({ label: 'x' }).catch((e) => e)).kind, 'full');
  });
  test('pairing: a second question while one is on the screen is busy; the one on the screen is not disturbed', async () => {
    const { pair, pairing } = fixture({ decision: 'manual' }, { sleep: async () => { await new Promise((r) => setTimeout(r, 2)); } });
    const first = pairing.pair({ label: 'first' }); first.catch(() => {});
    await new Promise((r) => setTimeout(r, 0));
    const other = new P.Pairing({ link: pairing.link, store: new P.TokenStore(null), sleep: async () => {}, random: (n) => new Uint8Array(n).fill(9) });
    const e = await other.pair({ label: 'second' }).catch((x) => x); eq(e.kind, 'busy'); ok(pair.asking && pair.askingLabel === 'first');
    pair.press(true); eq((await first).label, 'first');
  });
  test('pairing: cancel stops waiting (the question stays on the scope until it times out)', async () => {
    const { pairing, pair } = fixture({ decision: 'manual' }, { sleep: async () => { await new Promise((r) => setTimeout(r, 1)); } });
    const run = pairing.pair({ label: 'x' }); setTimeout(() => pairing.cancel(), 20);
    eq((await run.catch((e) => e)).kind, 'cancelled'); ok(pair.asking);
  });
  test('pairing: a label that the scope would refuse never goes out; an old scope without PAIR is reported as such', async () => {
    const { pairing, link } = fixture({ decision: 'allow' });
    eq((await pairing.pair({ label: 'ä' }).catch((e) => e)).kind, 'bad'); eq(link.sent.length, 0);
    const dead = new P.Pairing({ link: { async request() { return new Uint8Array(0); } }, store: new P.TokenStore(null) });
    eq((await dead.pair({ label: 'x' }).catch((e) => e)).kind, 'old-firmware');
    const st = await dead.status(); eq(st.supported, false);
  });
  test('pairing: status = paired + valid; a token the scope revoked is dropped; list shows labels without tokens; revoke removes this browser only', async () => {
    const { pair, pairing, store } = fixture({ decision: 'allow' });
    let st = await pairing.status(); eq(st.supported, true); eq(st.paired, false); eq(st.lockOn, true);
    const { devid } = await pairing.pair({ label: 'browser A' });
    pair.clients.push({ token: 'cd'.repeat(16), label: 'other pc', created: 5, last: 6 });
    st = await pairing.status(); eq(st.paired, true); eq(st.valid, true);
    const l = await pairing.list(); eq(l.clients.map((c) => c.label), ['browser A', 'other pc']); eq(l.clients.map((c) => c.thisBrowser), [true, false]);
    ok(!JSON.stringify(l).includes(hexOf(await store.get(devid))), 'no token in the list');
    const r = await pairing.revoke(); eq(r, { revoked: true, persistent: true }); eq(pair.clients.map((c) => c.label), ['other pc']); eq(await store.get(devid), null);
    await store.put(devid, TOKEN, 'ghost');                                    // a token the scope does not know (revoked at the scope)
    st = await pairing.status(); eq(st.valid, false); eq(st.paired, false); eq(await store.get(devid), null);
    eq((await pairing.list().catch((e) => e)).kind, 'not-authorized');
  });
  test('pairing: revoke when the scope cannot write its file says so (status 7: it may come back after a restart)', async () => {
    const { pair, pairing } = fixture({ decision: 'allow' }); await pairing.pair({ label: 'x' }); pair.fault = 'storage';
    eq(await pairing.revoke(), { revoked: true, persistent: false });
  });
  test('pairing: every error kind has an explanation with a title and at least one step; none contains a token', () => {
    for (const kind of ['denied', 'timeout', 'locked', 'busy', 'full', 'storage', 'norandom', 'bad', 'unknown-request', 'not-authorized', 'revoked', 'no-token', 'old-firmware', 'cancelled', 'no-link', 'x']) {
      const ex = P.explainPairingError(new P.PairingError(kind, 'm', { retryS: 120 }));
      ok(ex.title && ex.steps.length >= 1, kind); ok(!/[0-9a-f]{32}/.test(JSON.stringify(ex)));
    }
    ok(/2 minutes/.test(P.explainPairingError(new P.PairingError('locked', 'm', { retryS: 120 })).steps[0]));
  });

  // ---------- GatedLink against the simulated scope over the real UsbLink ----------
  async function simGate(pairing = { decision: 'allow', decideAfterMs: 15, gapMs: 0 }, gated = {}, linkOpts = {}) {
    const dev = new SimUsbDevice({ gapMs: 0, replyDelayMs: 1, pairing });
    const logs = [];
    const link = new UsbLink(dev, { gapMs: 0, timeoutMs: 600, onLog: (l) => logs.push(l), ...linkOpts });
    await link.open();
    const store = new P.TokenStore(null);
    const pairingObj = new P.Pairing({ link, store, pollMs: 10, waitMs: 3000 });
    const g = new P.GatedLink(link, pairingObj, { interactive: true, ensurePaired: async () => { await pairingObj.pair({ label: 'test' }); }, ...gated });
    return { dev, link, g, store, pairing: pairingObj, scope: new Scope(g), logs };
  }
  test('gate: the simulated scope refuses every locked command without a token (00 01 "not authorized (pair first)"; 03 01 for the file read) and serves the open ones', async () => {
    const { link } = await simGate();
    for (const c of [0x11, 0x50, 0x7d, 0x7e]) { const r = await link.request(HEAD_DEBUG, c, enc.encode('x')); ok(P.isRefusal(c, r), `0x${c.toString(16)}`); }
    ok(P.isRefusal(0x10, await link.request(HEAD_NORMAL, 0x10, enc.encode('/own/count'))));
    ok((await link.request(HEAD_DEBUG, 0x71, new Uint8Array(0))).length > 100, 'STATUS stays open');
    eq((await link.request(HEAD_DEBUG, 0x76, bytes(0))).length, 44, 'LOG info stays open');
    eq(P.parseInfo(await link.request(HEAD_DEBUG, 0x51, bytes(4))).lockOn, true);
    eq(P.parsePairReply(await link.request(HEAD_DEBUG, 0x51, bytes(2))).status, P.ST.NOAUTH);       // list without a token
    const broken = await link.request(HEAD_DEBUG, 0x52, bytes(1, 2, 3), { replyCmd: 0x52 }); eq(broken[0], 2);     // AUTH too short: 0xD2 [2][text]
  });
  test('gate: the shell without a token and without permission to ask throws NotAuthorizedError and asks nothing at the scope', async () => {
    const { g, dev, scope } = await simGate(undefined, { interactive: false });
    const e = await scope.shell('uptime').catch((x) => x);
    ok(e instanceof P.NotAuthorizedError, String(e)); eq(e.kind, 'not-authorized'); eq(e.revoked, false); ok(P.isNotAuthorized(e));
    ok(!dev.scope.pair.log.includes(0), 'no PAIR_REQUEST was sent'); eq(g.token, null);
  });
  test('gate: interactive: the first refusal pairs (the scope asks, the key is pressed), the command repeats inside AUTH and the token is kept for the connection', async () => {
    const { g, dev, scope, store } = await simGate();
    const out = await scope.shell('uptime'); ok(out.includes('load average'));
    eq(g.stats.pairings, 1); eq(g.stats.wrapped, 1); ok(g.token); eq(dev.scope.pair.clients.length, 1);
    await scope.shell('df'); eq(g.stats.pairings, 1); eq(g.stats.wrapped, 2);
    eq(g.stats.plainRefused, 1, 'only the first command went out plain');
    ok((await store.get(g.devid)) !== null);
  });
  test('gate: a stored token (an earlier session) is used without any question at the scope', async () => {
    const a = await simGate(); await a.scope.shell('uptime');
    const token = await a.store.get(a.g.devid);
    const b = await simGate({ decision: 'deny', gapMs: 0 }, { interactive: false });
    b.dev.scope.pair.clients.push({ token: hexOf(token), label: 'prev', created: 1, last: 1 }); b.dev.scope.pair.devid = Uint8Array.from(P.fromHex(a.g.devid));
    await b.store.put(a.g.devid, token, 'prev');
    ok((await b.scope.shell('uptime')).includes('load average'));
    ok(!b.dev.scope.pair.log.includes(0), 'nothing asked'); eq(b.g.stats.pairings, 0);
  });
  test('gate: the original program / bridge (no lock): the plain command works, no PAIR operation, no token needed', async () => {
    const { g, dev, scope } = await simGate(false);
    ok((await scope.shell('uptime')).includes('load average')); eq(g.stats.wrapped, 0); eq(g.token, null); eq(dev.scope.pair, null);
  });
  test('gate: denied at the scope -> the command fails with PairingError denied, nothing runs; asking again after a press works', async () => {
    const { scope, dev, g } = await simGate({ decision: 'deny', decideAfterMs: 15, gapMs: 0 });
    const e = await scope.shell('uptime').catch((x) => x); eq(e.kind, 'denied'); eq(g.token, null); eq(dev.scope.pair.clients.length, 0);
    dev.scope.pair.decision = 'allow'; ok((await scope.shell('uptime')).includes('load average'));
  });
  test('gate: the token is revoked at the scope while the page runs: the next command notices, drops the token and pairs again', async () => {
    const { scope, dev, g, store } = await simGate();
    await scope.shell('uptime'); const old = hexOf(g.token);
    dev.scope.pair.revokeAll();
    ok((await scope.shell('df')).includes('Filesystem'));
    eq(g.stats.revoked, 1); eq(g.stats.pairings, 2); ok(hexOf(g.token) !== old); eq(hexOf(await store.get(g.devid)), hexOf(g.token));
  });
  test('gate: revoked while the page runs and the user does not allow it again -> NotAuthorizedError(revoked), stored token gone', async () => {
    const { scope, dev, g, store } = await simGate(undefined, { ensurePaired: async () => { throw new P.PairingError('denied', 'no'); } });
    dev.scope.pair.decision = 'allow';
    g.token = null; const p = new P.Pairing({ link: g.link, store, pollMs: 10 }); await p.pair({ label: 'x' }); g.reset();
    await scope.shell('uptime'); dev.scope.pair.revokeAll();
    const e = await scope.shell('df').catch((x) => x); eq(e.kind, 'denied'); eq(g.token, null); eq(await store.get(g.devid), null);
  });
  test('gate: two commands at the same time share one pairing (one question at the scope)', async () => {
    const { scope, dev, g } = await simGate();
    const [a, b] = await Promise.all([scope.shell('uptime'), scope.shell('df')]);
    ok(a.includes('load') && b.includes('Filesystem')); eq(g.stats.pairings, 1); eq(dev.scope.pair.clients.length, 1);
  });
  test('gate: the token never appears in the frame log, in a thrown message, in the step log or in a redacted report', async () => {
    const { scope, dev, g, store, logs } = await simGate();
    await scope.shell('uptime'); const h = hexOf(await store.get(g.devid));
    ok(!logs.join('\n').toLowerCase().includes(h), 'link log'); ok(logs.some((l) => /cmd 52/.test(l)) || logs.length > 0);
    const e = await simGate({ decision: 'deny', decideAfterMs: 15, gapMs: 0 }).then((x) => x.scope.shell('x')).catch((x) => x);
    ok(!/[0-9a-f]{32}/.test(`${e.message} ${JSON.stringify(P.explainPairingError(e))}`));
    const body = await collect({ scope, link: g.link, device: dev, sim: true, env: {} });
    const rep = assembleReport(body, { sim: true, connected: true });
    ok(!JSON.stringify(rep).includes(h) && !renderMarkdown(rep).includes(h), 'report and ticket');
    ok(!/[0-9a-f]{32}/.test(JSON.stringify(rep.link)) || !JSON.stringify(rep.link).includes(h));
  });

  // ---------- the simulator and the diagnosis ----------
  test('sim: AUTH is answered with the reply of the inner command (cmd | 0x80 of the inner one), for C and for S heads', async () => {
    const { dev, link } = await simGate();
    const p = new P.Pairing({ link, store: new P.TokenStore(null), pollMs: 10 }); await p.pair({ label: 'x' }); const { token } = await p.token();
    const r1 = await link.request(HEAD_DEBUG, 0x52, P.buildAuthPayload(token, 0x11, enc.encode('uptime')), { replyCmd: 0x11 }); ok(new TextDecoder().decode(r1).includes('load average'), 'r1');
    const r2 = await link.request(HEAD_DEBUG, 0x52, P.buildAuthPayload(token, 0x71, new Uint8Array(0)), { replyCmd: 0x71 }); ok(r2.length > 100, 'r2');
    const r3 = await link.request(HEAD_DEBUG, 0x52, P.buildAuthPayload(new Uint8Array(16), 0x11, enc.encode('uptime')), { replyCmd: 0x11 }); ok(P.isRefusal(0x11, r3), 'r3');
    const r4 = await link.request(HEAD_DEBUG, 0x52, P.buildAuthPayload(new Uint8Array(16), 0x71, new Uint8Array(0)), { replyCmd: 0x71 }); ok(r4.length > 100, 'an unlocked command works with any token bytes');
    eq((await link.request(HEAD_DEBUG, 0x52, P.buildAuthPayload(token, 0x52, new Uint8Array(0)), { replyCmd: 0x52 }))[0], 2);      // AUTH inside AUTH
    ok(dev.scope.pair.refused >= 1, `refused ${dev.scope.pair.refused}`);
  });
  test('diag: without a token the shell fields are left out with "pair for the full report", the rest of the report is complete, the self test says not applicable', async () => {
    const { scope, link, dev } = await simGate(undefined, { interactive: false });
    const body = await collect({ scope, link: link, device: dev, sim: true, env: { ua: 'Chrome/130' } });
    eq(body.shellLocked, true);
    const r = assembleReport(body, { sim: true, connected: true });
    eq(r.device.processes.skipped, 'shell is locked: pair for the full report'); eq(r.device.kernel_log.skipped, 'shell is locked: pair for the full report');
    eq(r.device.settings_cfg.skipped, 'shell is locked: pair for the full report'); eq(r.device.uname.skipped, 'shell is locked: pair for the full report');
    const rf = r.selftest.find((s) => s.name === 'read_file'); eq(rf.ok, null); ok(/pair for the full report/.test(rf.error));
    eq(r.selftest.filter((s) => s.ok === true).map((s) => s.name), ['echo', 'status', 'register_read', 'acquire']);
    eq(r.device.status.ok, true); eq(r.registers.ok, true); eq(r.device.log.info.ok, true);
    ok(r.notes.some((n) => /pair for the full report/.test(n))); ok(r.variant.system.kernel.skipped);
    eq(r.link.commands.filter((c) => c.cmd === '0x11').length, 1, 'one refused shell request, then none');
    ok(renderMarkdown(r).includes('pair for the full report'));
  });
  test('diag: with a token the report is the full one again', async () => {
    const { scope, link, dev, g, pairing } = await simGate(undefined, { interactive: false });
    await pairing.pair({ label: 'x' }); g.reset();
    const body = await collect({ scope, link, device: dev, sim: true, env: {} });
    eq(body.shellLocked, false); const r = assembleReport(body, { sim: true, connected: true });
    ok(r.selftest.every((s) => s.ok === true), JSON.stringify(r.selftest)); ok(r.device.processes.ok && r.device.kernel_log.ok);
  });

  // ---------- the installer against the gated mock device ----------
  const bytesOf = (t) => enc.encode(t);
  const item = (slot, data) => ({ ...FILE_BY_SLOT[slot], data, size: data.length, md5: md5hex(data) });
  const files = () => Object.fromEntries(['otd', 'otdog', 'ownd', 'bootsh', 'bgraw', 'fontbin'].map((s) => [s, item(s, bytesOf(`new ${s}`))]));
  async function gatedMock(mock = {}, gated = {}) {
    const dev = new InstallMockDevice({ state: 'otd', files: { '/own/otd': { data: bytesOf('old otd') } }, pairing: { decision: 'allow', decideAfterMs: 15 }, ...mock });
    const link = new UsbLink(dev, { gapMs: 0, timeoutMs: 800 });
    await link.open();
    const store = new P.TokenStore(null), pairing = new P.Pairing({ link, store, pollMs: 10, waitMs: 3000 });
    const asked = [];
    const io = new P.GatedLink(link, pairing, { interactive: true, ensurePaired: async ({ reason }) => { asked.push(reason); await pairing.pair({ label: 'installer' }); }, ...gated });
    return { dev, link, io, store, pairing, asked, log: new StepLog() };
  }
  test('installer + gate: detection on a locked otd without a token (and without permission to ask) reports otd, locked, and asks nothing', async () => {
    const { io, dev, asked } = await gatedMock({}, { interactive: false });
    const st = await SM.detectState(io, new StepLog());
    eq(st.kind, 'otd'); eq(st.locked, true); eq(asked, []); ok(!dev.pair.log.includes(0));
    const e = await SM.checkWayBack(io, true, new StepLog()).catch((x) => x); ok(P.isNotAuthorized(e)); ok(explainInstallError(e).needsPairing); ok(/not paired/.test(explainInstallError(e).title));
  });
  test('installer + gate: update of a running otd: the refusal starts the pairing once, the run goes on, the new files are on the device (pairing in the middle of an update)', async () => {
    const { io, dev, asked, log } = await gatedMock();
    const items = files();
    const st = await SM.detectState(io, log); eq(st.kind, 'otd');
    const r = await SM.runInstall(io, st, items, log, null, FAST_TIMING);
    eq(asked, ['none']); eq(r.finalKind, 'otd'); ok(r.steps.includes('otd_changed')); eq(dev.md5Of('/own/otd'), items.otd.md5);
    ok(FAST_SLOTS.every((s) => dev.md5Of(FILE_BY_SLOT[s].remote) === items[s].md5)); ok(log.steps.every((s) => s.ok !== false));
    ok(dev.pair.refused >= 1 && dev.pair.clients.length === 1);
  });
  test('installer + gate: the first installation on the original program is untouched: no PAIR, no AUTH until otd runs; the new otd then asks once', async () => {
    const { io, dev, asked, log } = await gatedMock({ state: 'hantek', files: {} });
    const items = files();
    const st = await SM.detectState(io, log); eq(st.kind, 'hantek'); eq(dev.pair.log.length, 0);
    const r = await SM.runInstall(io, st, items, log, null, FAST_TIMING);
    eq(r.finalKind, 'otd'); eq(dev.state, 'otd'); eq(asked.length, 1, 'the question comes with the first shell command of the new otd');
    eq(dev.md5Of('/own/otd'), items.otd.md5); eq(dev.pair.log.filter((o) => o === 0).length, 1);
  });
  test('installer + gate: denied at the scope -> the run stops with the pairing explanation, no file was touched', async () => {
    const { io, dev, log } = await gatedMock({ pairing: { decision: 'deny', decideAfterMs: 10 } });
    const items = files();
    const e = await SM.runInstall(io, { kind: 'otd', kick: true }, items, log, null, FAST_TIMING).catch((x) => x);
    eq(e.cause.kind, 'denied'); const ex = explainInstallError(e); eq(ex.kind, 'pairing-denied'); ok(/MATH/.test(ex.steps.join(' ')));
    eq(dev.md5Of('/own/otd'), md5hex(bytesOf('old otd'))); eq(dev.writeCount, 0);
  });
  test('installer + gate: nobody presses the key -> time out, the run stops, nothing was written', async () => {
    const { io, dev, log } = await gatedMock({ pairing: { decision: 'timeout', askMs: 100 } });
    const e = await SM.runInstall(io, { kind: 'otd', kick: true }, files(), log, null, FAST_TIMING).catch((x) => x);
    eq(e.cause.kind, 'timeout'); ok(explainInstallError(e).needsPairing); eq(dev.writeCount, 0);
  });
  test('installer + gate: the pairing was done before (token stored): the run needs no question at all', async () => {
    const { io, dev, asked, pairing, log } = await gatedMock();
    await pairing.pair({ label: 'before' });
    const r = await SM.runInstall(io, { kind: 'otd', kick: true }, files(), log, null, FAST_TIMING);
    eq(asked, []); ok(r.steps.includes('otd_changed')); eq(dev.pair.clients.length, 1);
  });
  test('installer + gate: revoked during the run -> the next step notices, the scope is asked again, the run goes on and finishes (no half-written file)', async () => {
    const { io, dev, asked, pairing, log } = await gatedMock();
    await pairing.pair({ label: 'before' });
    let n = 0; const orig = dev._writeFile.bind(dev);
    dev._writeFile = (p) => { if (++n === 2) dev.pair.revokeAll(); return orig(p); };          // the user revokes at the scope in the middle of the first upload
    const items = files();
    const r = await SM.runInstall(io, { kind: 'otd', kick: true }, items, log, null, FAST_TIMING);
    eq(asked, ['revoked']); eq(dev.md5Of('/own/otd'), items.otd.md5); ok(!dev.hasTmpFile('/own/otd'));
    ok(FAST_SLOTS.every((s) => dev.md5Of(FILE_BY_SLOT[s].remote) === items[s].md5)); ok(r.steps.includes('otd_changed'));
  });
  test('installer + gate: revoked during the run and the user says no -> the run stops with "revoked"/denied, the final file name was never touched', async () => {
    const { io, dev, pairing, log } = await gatedMock({}, { ensurePaired: async () => { throw new P.PairingError('denied', 'no'); } });
    await pairing.pair({ label: 'before' });
    let n = 0; const orig = dev._writeFile.bind(dev);
    dev._writeFile = (p) => { if (++n === 3) dev.pair.revokeAll(); return orig(p); };
    const e = await SM.runInstall(io, { kind: 'otd', kick: true }, files(), log, null, FAST_TIMING).catch((x) => x);
    ok(P.isPairingError(e.cause)); eq(dev.md5Of('/own/otd'), md5hex(bytesOf('old otd')), 'the old otd is still the final file');
  });
  test('installer + gate: the token is lost (cleared storage) in the middle of a run -> the scope is asked again and the run finishes', async () => {
    const { io, dev, store, asked, pairing, log } = await gatedMock();
    await pairing.pair({ label: 'before' }); io.reset();
    await store.delete(await pairing.deviceId());                                    // the browser forgot the token; the scope still has its entry
    const r = await SM.runInstall(io, { kind: 'otd', kick: true }, files(), log, null, FAST_TIMING);
    eq(asked, ['none']); ok(r.steps.includes('otd_changed')); eq(dev.pair.clients.length, 2);
  });
  test('installer + gate: a failure after pairing (lost connection) is still an ordinary install error, not a pairing error', async () => {
    const { io, log } = await gatedMock({ failWriteAfter: 3 });
    const e = await SM.runInstall(io, { kind: 'otd', kick: true }, files(), log, null, FAST_TIMING).catch((x) => x);
    ok(e && !P.isPairingError(e.cause), String(e && e.message));
  });
  test('installer + gate: bridge ownd and the vendor program are never gated (the mock only locks while otd runs)', async () => {
    for (const state of ['ownd', 'hantek']) {
      const { io, dev } = await gatedMock({ state, files: {} });
      const st = await SM.detectState(io, new StepLog()); eq(st.kind, state); ok(!st.locked); eq(dev.pair.log.length, 0);
    }
  });
  test('installer + gate: detectKind on a locked otd with a stored token sees the real state (otd), not "locked"', async () => {
    const { io, pairing } = await gatedMock();
    await pairing.pair({ label: 'before' });
    const k = await detectKind(io); eq(k.kind, 'otd'); ok(!k.locked);
  });
}
