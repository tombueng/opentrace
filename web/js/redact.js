// Redaction of a finished report (docs/diag_report.md section 9). Pure functions.
// Order: secret lines dropped, serial, mac, ipv6, ipv4, hostname, home. Keys are never touched, only string values.
// The `privacy` subtree is skipped (it contains the word "passwords" on purpose). Idempotent.

export const KINDS = ['serial', 'mac', 'ipv6', 'ipv4', 'hostname', 'home'];
export const NEVER_INCLUDED = ['passwords', 'network data', 'serial numbers', '/param file contents', 'vendor binaries'];

const SECRET_LINE = /passw|passphrase|psk|secret|token|ssid|essid|wpa/i;
const SERIAL_VALUE_LINE = /(serial[^\n:=]*[:=][ \t]*)([^\s<][^\n]*)/gi;
const SERIAL_HEADER = /(^[ \t]*\[?serial(?: number)?\]?:?[ \t]*\n)([ \t]*[^\s<][^\n]*)/gim;
const MAC = /(?<![0-9a-f:-])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![0-9a-f:-])/gi;
const H = '[0-9a-f]{1,4}';
const IPV6 = new RegExp(`(?<![\\w:])(?:(?:${H}:){7}${H}|(?:${H}:){1,7}:(?:${H}(?::${H}){0,6})?|::(?:${H}(?::${H}){0,6})?)(?![\\w:])`, 'gi');
const OCT = '(?:25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)';
const IPV4 = new RegExp(`(?<![\\d.])${OCT}(?:\\.${OCT}){3}(?![\\d.])`, 'g');
const HOME = [
  [/(\/home\/)(?!<user>)([^\/\s:;'"<>]+)/g, (m, p) => `${p}<user>`],
  [/(\/Users\/)(?!<user>)([^\/\s:;'"<>]+)/g, (m, p) => `${p}<user>`],
  [/([A-Za-z]:\\Users\\)(?!<user>)([^\\\s:;'"<>]+)/g, (m, p) => `${p}<user>`],
];

const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

// Pairing tokens (js/pairing.js): every token this page holds or hands out is registered here as soon as it exists, so that no text that is ever redacted
// (report, ticket, error text, link log) can carry one. Registered as hex (any case, with or without spaces / colons between the bytes) and as base64.
// A token is also a secret line for SECRET_LINE ("token"): a whole line that mentions one is dropped before anything else.
const SECRETS = new Set();
export function registerSecret(bytesOrHex) {
  const hexs = typeof bytesOrHex === 'string' ? bytesOrHex.toLowerCase() : Array.from(bytesOrHex, (b) => b.toString(16).padStart(2, '0')).join('');
  if (/^[0-9a-f]{16,}$/.test(hexs)) SECRETS.add(hexs);
}
export function forgetSecret(bytesOrHex) {
  SECRETS.delete(typeof bytesOrHex === 'string' ? bytesOrHex.toLowerCase() : Array.from(bytesOrHex, (b) => b.toString(16).padStart(2, '0')).join(''));
}
export function secretCount() { return SECRETS.size; }
const hexForms = (h) => {
  const pairs = h.match(/../g);
  const forms = [h, pairs.join(' '), pairs.join(':'), pairs.join('-'), pairs.join(',0x'), pairs.join(', ')];
  try { forms.push(btoa(String.fromCharCode(...pairs.map((x) => parseInt(x, 16))))); } catch (_) { /* no btoa */ }
  return forms;
};
/** Replaces every registered secret in a text. Used by Redactor.text(), and by the link log of the install tab. */
export function scrubSecrets(s) {
  if (typeof s !== 'string' || !s || !SECRETS.size) return s;
  for (const h of SECRETS) for (const f of hexForms(h)) if (f && s.toLowerCase().includes(f.toLowerCase())) s = s.replace(new RegExp(escapeRe(f), 'gi'), '<redacted>');
  return s;
}

export class Redactor {
  /** literals: { serial: [..], hostname: [..] } strings learned elsewhere (USB serial, device host name, user supplied). */
  constructor(literals = {}) {
    this.serials = [...new Set((literals.serial || []).filter((s) => s && s.length >= 3))];
    this.hosts = [...new Set((literals.hostname || []).filter((s) => s && s.length >= 3 && s.toLowerCase() !== 'localhost'))];
    this.counts = Object.fromEntries(KINDS.map((k) => [k, 0]));
    this.dropped = 0;
  }

  /** Learn serial numbers / host names from texts (device files, uname) before the report is redacted. */
  learnFrom(text) {
    if (typeof text !== 'string') return;
    for (const m of text.matchAll(/serial[^\n:=]*[:=][ \t]*([^\s<]\S*)/gi)) if (m[1].length >= 3) this.serials.push(m[1]);
    for (const m of text.matchAll(/^[ \t]*\[?serial(?: number)?\]?:?[ \t]*\n[ \t]*(?:\w+[:=][ \t]*)?([^\s<]\S*)/gim)) if (m[1].length >= 3) this.serials.push(m[1]);
    const u = text.match(/^Linux\s+(\S+)\s+\d/m);
    if (u && u[1].length >= 3 && u[1].toLowerCase() !== 'localhost') this.hosts.push(u[1]);
    this.serials = [...new Set(this.serials)]; this.hosts = [...new Set(this.hosts)];
  }

  text(s) {
    if (typeof s !== 'string' || !s) return s;
    s = scrubSecrets(s);
    if (SECRET_LINE.test(s)) {
      const keep = [];
      for (const line of s.split('\n')) { if (SECRET_LINE.test(line)) this.dropped++; else keep.push(line); }
      s = keep.join('\n');
    }
    const rep = (re, to, kind) => { s = s.replace(re, (...a) => { this.counts[kind]++; return typeof to === 'function' ? to(...a) : to; }); };
    for (const lit of this.serials) rep(new RegExp(escapeRe(lit), 'gi'), '<serial>', 'serial');
    rep(SERIAL_HEADER, (m, h) => `${h}<serial>`, 'serial');
    rep(SERIAL_VALUE_LINE, (m, p) => `${p}<serial>`, 'serial');
    rep(MAC, '<mac>', 'mac');
    rep(IPV6, '<ipv6>', 'ipv6');
    s = s.replace(IPV4, (m) => { if (m === '127.0.0.1' || m === '0.0.0.0') return m; this.counts.ipv4++; return '<ipv4>'; });
    for (const h of this.hosts) rep(new RegExp(`(?<![\\w-])${escapeRe(h)}(?![\\w-])`, 'gi'), '<host>', 'hostname');
    for (const [re, to] of HOME) rep(re, to, 'home');
    return s;
  }

  deep(v, key = '') {
    if (typeof v === 'string') return this.text(v);
    if (Array.isArray(v)) return v.map((x) => this.deep(x));
    if (v && typeof v === 'object') {
      const o = {};
      for (const [k, x] of Object.entries(v)) o[k] = (key === '' && k === 'privacy') ? x : this.deep(x, k || 'k');
      return o;
    }
    return v;
  }

  privacyBlock() {
    return { applied: true, redactions: { ...this.counts }, dropped_lines: this.dropped, never_included: [...NEVER_INCLUDED] };
  }
}

/** Convenience: redact an object and return it with the privacy block filled in. */
export function redactReport(report, literals = {}) {
  const r = new Redactor(literals);
  const learnTexts = [];
  (function walk(v) { if (typeof v === 'string') learnTexts.push(v); else if (Array.isArray(v)) v.forEach(walk); else if (v && typeof v === 'object') Object.values(v).forEach(walk); })(report);
  learnTexts.forEach((t) => r.learnFrom(t));
  const out = r.deep(report);
  out.privacy = r.privacyBlock();
  return out;
}
