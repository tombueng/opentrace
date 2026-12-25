// Pairing with the scope for shell access: client side of PAIR (0x51) and AUTH (0x52) of otd (docs/host_api.md section 11).
// DOM free and testable in Node: everything takes a link with request(head, cmd, payload, opts).
// otd serves commands with a wide reach (0x10 read file, 0x11 shell, 0x50 write file, 0x7d RAW, 0x7e quit, PAIR list / revoke) only for a paired
// client: the client asks (PAIR_REQUEST), the scope blinks the MATH key, the user presses it, and the scope hands out a random 128 bit token.
// Afterwards those commands go inside an AUTH frame:  head ( 0x52 [token 16][inner command][inner payload] ).
//   Pairing       the protocol of 11.2 as a state machine: request, status every 500 ms, the result, list, revoke
//   TokenStore    the tokens of this browser, per scope (device id, which the scope makes up and which is not a secret): IndexedDB of this origin,
//                 or, where the browser has none, this session only (the page says so)
//   GatedLink     a link that sends the locked commands plain first (the original program and the bridge need no token), and with the token inside
//                 AUTH when the scope refuses; it asks to pair when there is no token (only when the caller allows that)
//
// The token is the only secret: it never goes into a log line, a thrown message, the DOM, a report or a ticket, and every token is registered
// with js/redact.js (registerSecret) so that a text carrying one by mistake is scrubbed. The device id and the label are not secret.

import { HEAD_NORMAL, HEAD_DEBUG } from './frame.js';
import { registerSecret, forgetSecret } from './redact.js';
import { LinkError } from './usb.js';

export const PAIR_CMD = 0x51, AUTH_CMD = 0x52;
export const CMD_READ_FILE = 0x10, CMD_SHELL = 0x11, CMD_WRITE_FILE = 0x50, CMD_RAW = 0x7d, CMD_QUIT = 0x7e;
/** Commands the firmware serves only for a paired client (11.1); PAIR list and revoke need the token too, inside AUTH. */
export const LOCKED_CMDS = new Set([CMD_READ_FILE, CMD_SHELL, CMD_WRITE_FILE, CMD_RAW, CMD_QUIT]);
export const ST = { OK: 0, PENDING: 1, DENIED: 2, TIMEOUT: 3, LOCKED: 4, BUSY: 5, FULL: 6, STORE: 7, NORAND: 8, BAD: 9, UNKNOWN: 10, NOAUTH: 11 };
export const STATUS_NAMES = ['ok', 'pending', 'denied', 'timed out', 'locked out', 'busy', 'list full', 'storage error', 'no random source', 'bad request', 'unknown request', 'not authorized'];
export const TOKEN_LEN = 16, NONCE_LEN = 16, LABEL_MAX = 24;
export const REFUSAL_TEXT = 'not authorized (pair first)';
export const KEY_NAME = 'MATH';

const enc = new TextEncoder();
const dec = new TextDecoder('latin1');
const sleepReal = (ms) => new Promise((r) => setTimeout(r, ms));

export const toHex = (u8) => Array.from(u8, (b) => b.toString(16).padStart(2, '0')).join('');
export function fromHex(h) {
  if (typeof h !== 'string' || h.length % 2 || !/^[0-9a-f]*$/i.test(h)) return null;
  return Uint8Array.from(h.match(/../g) || [], (x) => parseInt(x, 16));
}


/** kind: denied | timeout | locked | busy | full | storage | norandom | bad | unknown-request | not-authorized | revoked | no-token | old-firmware | cancelled | no-link. */
export class PairingError extends Error {
  constructor(kind, message, { status = null, retryS = 0 } = {}) {
    super(message);
    this.name = 'PairingError'; this.kind = kind; this.status = status; this.retryS = retryS; this.pairing = true;
  }
}
/** The scope refused a locked command and this browser has no (valid) token. `revoked`: it had one and the scope no longer accepts it. */
export class NotAuthorizedError extends PairingError {
  constructor(revoked = false) {
    super(revoked ? 'revoked' : 'not-authorized', revoked ? `${REFUSAL_TEXT}: the scope no longer accepts the token of this browser` : `${REFUSAL_TEXT}: this browser is not paired with the scope`);
    this.name = 'NotAuthorizedError'; this.revoked = revoked;
  }
}
export const isPairingError = (e) => !!(e && e.pairing === true);
export const isNotAuthorized = (e) => !!(e && (e.name === 'NotAuthorizedError' || e.kind === 'not-authorized' || e.kind === 'revoked'));

/** Plain words for every failure: { title, steps[] } in the shape of js/errors.js (the first step says what happened, the rest what to do). */
export function explainPairingError(e) {
  const k = e && e.kind, secs = (e && e.retryS) || 0;
  const wait = secs ? ` Wait about ${secs >= 90 ? `${Math.round(secs / 60)} minutes` : `${secs} s`} and try again.` : '';
  const press = `Click "Pair this browser" and press the blinking ${KEY_NAME} key on the scope within 30 s.`;
  switch (k) {
    case 'denied': return { title: 'The scope said no', steps: ['A key other than the blinking MATH key was pressed at the scope, so nothing was allowed.', press,
      'Three refused or unanswered questions in a row make the scope stop asking for 5 minutes.'] };
    case 'timeout': return { title: 'Nobody pressed the key at the scope in time', steps: ['The question stays on the scope for 30 s and then disappears; nothing was allowed.',
      `Walk to the scope first: look for the large question on its screen and for the blinking ${KEY_NAME} key. ${press}`,
      'If the question never appears, check that the scope runs OpenTrace (otd), not the original program.'] };
    case 'locked': return { title: 'The scope is not asking right now (locked out)', steps: ['Three questions in a row were refused or not answered, so the scope pauses new questions for 5 minutes. Browsers that are already paired are not affected.' + wait,
      'Do not press anything at the scope in the meantime.'] };
    case 'busy': return { title: 'The scope is busy with another question', steps: [(e.message || 'Another question is on the screen, or the last one was less than 10 s ago.') + wait,
      'If the question on the scope is yours, press the blinking MATH key. If you do not know whose it is, press any other key to deny it.'] };
    case 'full': return { title: 'The scope has no room for another browser', steps: ['The scope remembers at most 8 paired programs and the list is full.',
      'Free a place: in the menu of the scope open the System page and use REVOKE ALL (confirm with the blinking key), or open the pairing list in a paired browser or PC and revoke one you no longer use.', 'Then pair again.'] };
    case 'storage': return { title: 'The scope cannot save the pairing', steps: ['The scope could not write its pairing file, so it allows nothing (it fails closed on purpose).' + (e.message ? ` Reason from the scope: ${String(e.message).replace(/^.*?: /, '')}.` : ''),
      'Power-cycle the scope and try again. If it keeps happening, its flash storage may be full or read only.'] };
    case 'norandom': return { title: 'The scope has no random source', steps: ['The scope cannot make a safe token without /dev/urandom, so it refuses to pair (urandom unavailable).',
      'Power-cycle the scope and try again. If it persists, run the diagnosis (Diagnosis tab) and send the report.'] };
    case 'bad': return { title: 'The scope did not accept the request', steps: [e.message || 'The label or the request was malformed.', 'Use a label of 1 to 24 plain characters (letters, digits, spaces and punctuation) and try again.'] };
    case 'unknown-request': return { title: 'The scope forgot this request', steps: ['The answer was lost or came too late (the token is kept for a few seconds only). Nothing was saved.', press] };
    case 'not-authorized': case 'no-token': return { title: 'This browser is not paired with the scope', steps: ['The scope runs shell commands and file transfers only for a paired browser or PC.', press] };
    case 'revoked': return { title: 'The scope no longer trusts this browser', steps: ['The saved token was removed at the scope (revoked) or belongs to another scope. This browser has dropped it.', `Pair again: ${press}`] };
    case 'old-firmware': return { title: 'This scope does not know pairing', steps: ['It runs the original program or an older OpenTrace (otd) without the shell lock. Nothing needs to be paired there.'] };
    case 'cancelled': return { title: 'Pairing was cancelled', steps: ['Nothing was allowed. The question may still be on the scope: press any key other than MATH to dismiss it, or wait 30 s.'] };
    case 'no-link': return { title: 'No scope is connected', steps: ['Connect the scope (or the simulator) first, then pair.'] };
    default: return { title: 'Pairing failed', steps: [String((e && e.message) || e)] };
  }
}


export const headFor = (cmd) => (cmd === CMD_READ_FILE ? HEAD_NORMAL : HEAD_DEBUG);

/** Label of the question on the scope: 1 to 24 printable ASCII characters. Throws PairingError('bad'). */
export function checkLabel(label) {
  if (typeof label !== 'string' || label.length < 1 || label.length > LABEL_MAX || !/^[\x20-\x7e]+$/.test(label) || !label.trim()) {
    throw new PairingError('bad', `the label must be 1 to ${LABEL_MAX} printable ASCII characters`);
  }
  return label;
}

/** Payload of the AUTH frame 0x52: [token 16][inner command][inner payload]. The head is that of the inner request (S for 0x10, else C). */
export function buildAuthPayload(token, cmd, payload = new Uint8Array(0)) {
  if (!token || token.length !== TOKEN_LEN) throw new PairingError('no-token', 'a token has 16 bytes');
  const out = new Uint8Array(TOKEN_LEN + 1 + payload.length);
  out.set(token, 0); out[TOKEN_LEN] = cmd; out.set(payload, TOKEN_LEN + 1);
  return out;
}
export function pairRequestPayload(nonce, label) { return Uint8Array.from([0, ...nonce, ...enc.encode(checkLabel(label))]); }
export function pairStatusPayload(nonce) { return Uint8Array.from([1, ...nonce]); }
export const PAIR_LIST_PAYLOAD = Uint8Array.from([2]);
export const PAIR_REVOKE_PAYLOAD = Uint8Array.from([3]);
export const PAIR_INFO_PAYLOAD = Uint8Array.from([4]);

/** True if the reply is the refusal of a locked command (00 01 "not authorized (pair first)"; 03 01 ... for the file read 0x10). */
export function isRefusal(cmd, reply) {
  if (!reply || reply.length < 2 + 14) return false;
  if (reply[0] !== (cmd === CMD_READ_FILE ? 3 : 0) || reply[1] !== 1) return false;
  return dec.decode(reply.subarray(2)).startsWith('not authorized');
}

/** Reply of PAIR_REQUEST / PAIR_STATUS: [status][device id 8][seconds u16] then the token (status 0) or a text. */
export function parsePairReply(p) {
  if (!p || p.length < 11) throw new PairingError('old-firmware', 'this scope does not know pairing (empty reply)');
  const status = p[0], r = { status, name: STATUS_NAMES[status] || `status ${status}`, devid: toHex(p.subarray(1, 9)), secs: p[9] | (p[10] << 8), message: '' };
  if (status === ST.OK && p.length >= 11 + TOKEN_LEN) r.token = Uint8Array.from(p.subarray(11, 11 + TOKEN_LEN));
  else r.message = dec.decode(p.subarray(11));
  return r;
}
/** PAIR_INFO: [0][flags][paired count][device id 8]; flags 1 shell lock on, 2 question on the screen, 4 locked out, 8 device id known. */
export function parseInfo(p) {
  if (!p || p.length < 11 || p[0] !== 0) throw new PairingError('old-firmware', 'this scope does not know pairing (no PAIR_INFO reply)');
  const f = p[1];
  return { lockOn: !!(f & 1), questionUp: !!(f & 2), lockedOut: !!(f & 4), devidKnown: !!(f & 8), count: p[2], devid: toHex(p.subarray(3, 11)) };
}
/** PAIR_LIST: [0][count][device time u32] then per client [created u32][last used u32][this one u8][label length u8][label]. Times: seconds since 1970, 0 = clock not set. */
export function parseList(p) {
  if (!p || p.length < 6 || p[0] !== 0) throw new PairingError('bad', 'unexpected reply to PAIR_LIST');
  const v = new DataView(p.buffer, p.byteOffset, p.byteLength), count = p[1], rows = [];
  let o = 6;
  for (let i = 0; i < count; i++) {
    if (o + 10 > p.length) break;
    const ln = p[o + 9];
    rows.push({ created: v.getUint32(o, true) || null, lastUsed: v.getUint32(o + 4, true) || null, thisBrowser: !!p[o + 8], label: dec.decode(p.subarray(o + 10, o + 10 + ln)) });
    o += 10 + ln;
  }
  return { deviceTime: v.getUint32(2, true) || null, clients: rows };
}

/** "3 min ago" for a time the scope reports (seconds since 1970, null where its clock is not set: never guessed). */
export function formatAge(t, deviceTime) {
  if (!t || !deviceTime) return 'age unknown';
  const s = Math.max(0, deviceTime - t);
  if (s < 90) return 'just now';
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}


export class MemoryBackend {
  constructor() { this.m = new Map(); }
  async get(id) { return this.m.get(id) ?? null; }
  async put(id, v) { this.m.set(id, { ...v }); }
  async delete(id) { this.m.delete(id); }
  async all() { return [...this.m.entries()].map(([devid, v]) => ({ devid, ...v })); }
}

const IDB_NAME = 'opentrace-pairing', IDB_STORE = 'tokens';
/** IndexedDB of this origin: one record { devid, token (hex), label, created } per scope. Another origin never sees it (that is the point). */
export class IdbBackend {
  constructor(factory = (typeof indexedDB !== 'undefined' ? indexedDB : null), name = IDB_NAME) { this.factory = factory; this.name = name; this.db = null; }
  _open() {
    if (!this.factory) return Promise.reject(new Error('IndexedDB is not available'));
    if (this.db) return Promise.resolve(this.db);
    return new Promise((resolve, reject) => {
      const rq = this.factory.open(this.name, 1);
      rq.onupgradeneeded = () => { rq.result.createObjectStore(IDB_STORE, { keyPath: 'devid' }); };
      rq.onsuccess = () => { this.db = rq.result; resolve(this.db); };
      rq.onerror = () => reject(rq.error || new Error('IndexedDB open failed'));
      rq.onblocked = () => reject(new Error('IndexedDB is blocked'));
    });
  }
  async _do(mode, fn) {
    const db = await this._open();
    return new Promise((resolve, reject) => {
      let out;
      const tx = db.transaction(IDB_STORE, mode), st = tx.objectStore(IDB_STORE), rq = fn(st);
      rq.onsuccess = () => { out = rq.result; };
      tx.oncomplete = () => resolve(out);
      tx.onerror = () => reject(tx.error || rq.error || new Error('IndexedDB error'));
      tx.onabort = () => reject(tx.error || new Error('IndexedDB aborted'));
    });
  }
  async get(id) { return (await this._do('readonly', (s) => s.get(id))) ?? null; }
  async put(id, v) { await this._do('readwrite', (s) => s.put({ ...v, devid: id })); }
  async delete(id) { await this._do('readwrite', (s) => s.delete(id)); }
  async all() { return (await this._do('readonly', (s) => s.getAll())) || []; }
}

/**
 * Tokens of this browser, keyed by the device id of the scope. A backend that fails (private window, blocked storage, no IndexedDB) is replaced by
 * a copy in memory: the pairing then lasts as long as this page does, and `persistent` / `note` say so (the page shows it).
 */
export class TokenStore {
  constructor(backend = null) {
    this.backend = backend; this.mem = new MemoryBackend();
    this.persistent = !!backend; this.note = backend ? '' : 'This browser offers no storage for the token: the pairing lasts until this page is closed.';
  }
  async _run(op, ...a) {
    if (this.backend) {
      try { return await this.backend[op](...a); } catch (e) {
        this.backend = null; this.persistent = false;
        this.note = `The browser would not store the token (${String((e && e.message) || e).slice(0, 80)}): the pairing lasts until this page is closed.`;
      }
    }
    return this.mem[op](...a);
  }
  /** Uint8Array(16) or null. */
  async get(devid) {
    const e = await this._run('get', devid);
    const t = e && fromHex(e.token);
    if (!t || t.length !== TOKEN_LEN) return null;
    registerSecret(t);
    return t;
  }
  async entry(devid) { const e = await this._run('get', devid); return e ? { devid, label: e.label, created: e.created } : null; }
  async put(devid, token, label) {
    registerSecret(token);
    await this._run('put', devid, { token: toHex(token), label, created: Math.floor(Date.now() / 1000) });
  }
  async delete(devid) {
    const t = await this.get(devid);
    if (t) forgetSecret(t);
    await this._run('delete', devid);
  }
  /** What is stored, without the tokens: [{ devid, label, created }]. */
  async list() { return (await this._run('all')).map((e) => ({ devid: e.devid, label: e.label, created: e.created })); }
}

let theStore = null;
/** The one store of this page. */
export function getTokenStore() { return theStore || (theStore = new TokenStore(typeof indexedDB !== 'undefined' ? new IdbBackend() : null)); }
export function setTokenStore(s) { theStore = s; }

/** What the browser shows as the name of the program on the scope's question. */
export function defaultLabel(ua = (typeof navigator !== 'undefined' ? navigator.userAgent : '')) {
  const b = /Edg\//.test(ua) ? 'Edge' : /OPR\//.test(ua) ? 'Opera' : /Chrome\//.test(ua) ? 'Chrome' : /Firefox\//.test(ua) ? 'Firefox' : /Safari\//.test(ua) ? 'Safari' : 'browser';
  const o = /Windows/.test(ua) ? 'Windows' : /Android/.test(ua) ? 'Android' : /Mac OS/.test(ua) ? 'macOS' : /Linux|X11|CrOS/.test(ua) ? 'Linux' : '';
  const full = `OpenTrace ${b}${o ? ' ' + o : ''}`;
  return (full.length <= LABEL_MAX ? full : `OpenTrace ${b}`).slice(0, LABEL_MAX).trim();
}


const randomBytes = (n) => crypto.getRandomValues(new Uint8Array(n));

/**
 * The calls of one scope. opts: link, store (TokenStore), sleep / now (tests), random (n -> bytes), pollMs (500), waitMs (45000: the question stays 30 s on
 * the scope, so the client waits a little longer than that for the decision). `phase` and `onChange` are what a page shows.
 */
export class Pairing {
  constructor({ link, store = getTokenStore(), sleep = sleepReal, now = () => performance.now(), random = randomBytes, pollMs = 500, waitMs = 45000 } = {}) {
    this.link = link; this.store = store; this.sleep = sleep; this.now = now; this.random = random; this.pollMs = pollMs; this.waitMs = waitMs;
    this.devid = null; this.info = null;
    this.state = { phase: 'idle', secsLeft: 0, text: '', error: null, label: '' };    // idle | asking | waiting | paired | failed
    this.listeners = new Set(); this._cancel = false;
  }
  onChange(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }
  _set(patch) { this.state = { ...this.state, ...patch }; for (const f of [...this.listeners]) { try { f(this.state); } catch (e) { console.error('pairing listener:', e); } } }
  cancel() { this._cancel = true; }

  _req(payload, token = null, opts = {}) {
    const o = { timeoutMs: 3000, attempts: 2, ...opts };
    if (!this.link) return Promise.reject(new PairingError('no-link', 'no scope is connected'));
    if (token) return this.link.request(HEAD_DEBUG, AUTH_CMD, buildAuthPayload(token, PAIR_CMD, payload), { ...o, replyCmd: PAIR_CMD });
    return this.link.request(HEAD_DEBUG, PAIR_CMD, payload, o);
  }

  /** PAIR_INFO: the device id, whether the shell lock is on, how many clients are paired. Throws PairingError('old-firmware') for a scope without pairing. */
  async readInfo() {
    const r = await this._req(PAIR_INFO_PAYLOAD);
    this.info = parseInfo(r); this.devid = this.info.devid;
    return this.info;
  }
  async deviceId() { return this.devid || (await this.readInfo()).devid; }

  /**
   * Is this browser paired with this scope? { supported, devid, lockOn, paired, valid, count, persistent }.
   * paired: a token is stored; valid: the scope accepted it (PAIR_LIST), false = revoked (the token is dropped), null = not asked.
   */
  async status({ verify = true } = {}) {
    let info;
    try { info = await this.readInfo(); } catch (e) {
      // the original program does not answer PAIR at all (a link timeout), an older otd or the bridge answers with nothing: neither has a lock to pair with
      if (e.kind === 'old-firmware' || e.kind === 'timeout') return { supported: false, devid: null, lockOn: false, paired: false, valid: null, count: 0, persistent: this.store.persistent };
      throw e;
    }
    const tok = await this.store.get(info.devid);
    const out = { supported: true, devid: info.devid, lockOn: info.lockOn, paired: !!tok, valid: null, count: info.count, persistent: this.store.persistent, lockedOut: info.lockedOut, questionUp: info.questionUp };
    if (tok && verify && info.lockOn) {
      try { await this.list(); out.valid = true; } catch (e) {
        if (isNotAuthorized(e)) { out.valid = false; out.paired = false; } else throw e;
      }
    } else if (tok) out.valid = info.lockOn ? null : true;
    return out;
  }

  /**
   * Asks the scope and waits for the decision at the scope. Resolves { devid, label, persistent } after the token is stored; throws PairingError.
   * progress({ secsLeft, text }) at every look. The token is stored only after the scope handed it over.
   */
  async pair({ label = defaultLabel(), onProgress = null } = {}) {
    this._cancel = false;
    const fail = (e) => { this._set({ phase: 'failed', error: e }); return e; };
    try { checkLabel(label); } catch (e) { throw fail(e); }
    this._set({ phase: 'asking', secsLeft: 0, text: 'asking the scope ...', error: null, label });
    const nonce = this.random(NONCE_LEN);
    let r;
    try { r = parsePairReply(await this._req(pairRequestPayload(nonce, label))); } catch (e) { throw fail(e); }
    this.devid = r.devid;
    const tEnd = this.now() + this.waitMs;
    while (r.status === ST.PENDING) {
      this._set({ phase: 'waiting', secsLeft: r.secs, text: r.message });
      if (onProgress) onProgress({ secsLeft: r.secs, text: r.message });
      if (this._cancel) throw fail(new PairingError('cancelled', 'cancelled'));
      if (this.now() >= tEnd) throw fail(new PairingError('timeout', 'no answer at the scope in time', { status: ST.PENDING }));
      await this.sleep(this.pollMs);
      if (this._cancel) throw fail(new PairingError('cancelled', 'cancelled'));
      try { r = parsePairReply(await this._req(pairStatusPayload(nonce))); } catch (e) { throw fail(e); }
    }
    if (r.status !== ST.OK) throw fail(this._statusError(r));
    await this.store.put(r.devid, r.token, label);
    const res = { devid: r.devid, label, persistent: this.store.persistent };
    this._set({ phase: 'paired', secsLeft: 0, text: 'paired', error: null });
    return res;
  }
  _statusError(r) {
    const kinds = { [ST.DENIED]: 'denied', [ST.TIMEOUT]: 'timeout', [ST.LOCKED]: 'locked', [ST.BUSY]: 'busy', [ST.FULL]: 'full', [ST.STORE]: 'storage', [ST.NORAND]: 'norandom',
      [ST.BAD]: 'bad', [ST.UNKNOWN]: 'unknown-request', [ST.NOAUTH]: 'not-authorized' };
    return new PairingError(kinds[r.status] || 'bad', r.message || r.name, { status: r.status, retryS: r.secs });
  }

  async token() {
    const devid = await this.deviceId();
    const t = await this.store.get(devid);
    if (!t) throw new NotAuthorizedError(false);
    return { devid, token: t };
  }
  /** The clients the scope knows (labels and times, never tokens), asked with this browser's token. */
  async list() {
    const { devid, token } = await this.token();
    const p = await this._req(PAIR_LIST_PAYLOAD, token);
    if (p.length >= 11 && p[0] === ST.NOAUTH) { await this.store.delete(devid); throw new NotAuthorizedError(true); }
    return { devid, ...parseList(p) };
  }
  /** This browser's token revokes itself and is dropped here. Resolves { revoked: true, persistent }: persistent false = the scope could not write its file (it would return after a restart). */
  async revoke() {
    const { devid, token } = await this.token();
    const p = await this._req(PAIR_REVOKE_PAYLOAD, token);
    if (p.length >= 11 && p[0] === ST.NOAUTH) { await this.store.delete(devid); throw new NotAuthorizedError(true); }
    if (!p.length || (p[0] !== ST.OK && p[0] !== ST.STORE)) throw new PairingError('bad', 'unexpected reply to PAIR_REVOKE');
    await this.store.delete(devid);
    this._set({ phase: 'idle', secsLeft: 0, text: '', error: null });
    return { revoked: true, persistent: p[0] === ST.OK };
  }
  /** Forget the token of this browser without telling the scope (for a lost scope; the scope keeps its entry until REVOKE ALL). */
  async forget() { if (this.devid) await this.store.delete(this.devid); }
}


/**
 * A link for a scope that may lock its shell; same request() as UsbLink. A locked command goes out plain first (the original program, the bridge
 * and an otd without the lock need no token); when the scope refuses it (00 01 "not authorized (pair first)") the stored token is used and the
 * command repeats inside AUTH. A refusal of the wrapped command means the scope dropped the token (revoked): it is deleted here as well.
 * No token: `ensurePaired({ reason, devid })` is called when set and `interactive` is true; it must pair or throw. Otherwise NotAuthorizedError is
 * thrown. Concurrent requests that need the token share one pairing.
 */
export class GatedLink {
  constructor(link, pairing, { ensurePaired = null, interactive = true } = {}) {
    this.link = link; this.pairing = pairing; this.ensurePaired = ensurePaired; this.interactive = interactive;
    this.token = null; this.devid = null; this.gated = false; this._acquiring = null;
    this.stats = { plainRefused: 0, wrapped: 0, pairings: 0, revoked: 0 };
  }
  get raw() { return this.link; }
  flush() { return this.link.flush ? this.link.flush() : Promise.resolve(); }
  close() { return this.link.close ? this.link.close() : Promise.resolve(); }

  async request(head, cmd, payload = new Uint8Array(0), opts = {}) {
    if (!LOCKED_CMDS.has(cmd)) return this.link.request(head, cmd, payload, opts);
    if (this.token) {
      const r = await this._wrappedChecked(head, cmd, payload, opts);
      if (r) return r;
      await this._dropToken();
      await this._acquire('revoked');
    } else {
      if (!this.gated) {
        const r = await this.link.request(head, cmd, payload, opts);
        if (!isRefusal(cmd, r)) return r;
        this.gated = true; this.stats.plainRefused++;
      }
      await this._acquire('none');
    }
    const r = await this._wrappedChecked(head, cmd, payload, opts);
    if (!r) { await this._dropToken(); throw new NotAuthorizedError(true); }
    return r;
  }

  /**
   * The wrapped command; null when the scope really no longer knows the token. A refusal alone is not believed: a reply that comes one request late (the quirk of
   * otd without the kick frame, docs/INSTALL.md) can be the refusal of an earlier plain request, and a valid token must not be thrown away for that. PAIR_LIST inside AUTH
   * is answered with a frame of its own kind (0xD1) that cannot be confused with the reply of a shell command: it says whether the token is valid.
   */
  async _wrappedChecked(head, cmd, payload, opts) {
    let r = await this._wrapped(head, cmd, payload, opts);
    if (!isRefusal(cmd, r)) return r;
    if (!(await this._tokenValid())) return null;
    if (this.link.flush) await this.link.flush();
    r = await this._wrapped(head, cmd, payload, opts);
    if (!isRefusal(cmd, r)) return r;
    throw new LinkError('the scope answers out of step (a late reply): unplug and re-plug the cable, or power-cycle the scope', 'timeout');
  }
  async _tokenValid() {
    try {
      const p = await this.link.request(HEAD_DEBUG, AUTH_CMD, buildAuthPayload(this.token, PAIR_CMD, PAIR_LIST_PAYLOAD), { timeoutMs: 3000, attempts: 2, replyCmd: PAIR_CMD });
      return p.length >= 6 && p[0] === ST.OK;
    } catch (e) { if (e instanceof LinkError) throw e; return false; }
  }
  _wrapped(head, cmd, payload, opts) {
    this.stats.wrapped++;
    return this.link.request(head, AUTH_CMD, buildAuthPayload(this.token, cmd, payload), { ...opts, replyCmd: cmd });
  }
  async _dropToken() {
    this.token = null; this.stats.revoked++;
    if (this.devid) await this.pairing.store.delete(this.devid);
  }
  _acquire(reason) {
    if (!this._acquiring) this._acquiring = this._doAcquire(reason).finally(() => { this._acquiring = null; });
    return this._acquiring;
  }
  async _doAcquire(reason) {
    const devid = await this.pairing.deviceId();
    this.devid = devid;
    if (reason !== 'revoked') {
      const t = await this.pairing.store.get(devid);
      if (t) { this.token = t; return; }
    }
    if (!this.interactive || !this.ensurePaired) throw new NotAuthorizedError(reason === 'revoked');
    this.stats.pairings++;
    await this.ensurePaired({ reason, devid });
    const t = await this.pairing.store.get(devid);
    if (!t) throw new NotAuthorizedError(false);
    this.token = t;
  }
  /** Forget what this link knows (the connection changed or the page paired by itself): the next locked command reads the store again. */
  reset() { this.token = null; this.gated = false; }
}
