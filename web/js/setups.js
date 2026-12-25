// Named setups of the scope (time base and trigger), kept in the browser: only fields of the CONFIG command (protocol.js buildConfig); applying one
// goes through hub.configure(). validateSetup() checks an imported setup file against the same ranges so the UI can say what is wrong with it; it is
// not a gate on the link. Nothing about the vertical stage, registers or RUN / STOP is stored. Pure parts (no DOM).
import { buildConfig, configRefusal } from './protocol.js';

export const SETUPS_FORMAT = 'opentrace-setups/1';
export const SETUPS_KEY = 'opentrace.setups';
export const MAX_SETUPS = 100;
const FIELDS = ['tb', 'slope', 'level', 'auto', 'trigType', 'pulseNeg', 'pulseWhen', 'pulseNs'];
const REQUIRED = ['tb', 'slope', 'level', 'auto'];

const cleanName = (s) => (typeof s === 'string' ? s.replace(/\s+/g, ' ').trim().slice(0, 60) : '');

/** Setup fields from a STATUS object (the names of decodeStatus). Fields the reply does not have are left out. */
export function setupFromStatus(st) {
  if (!st) return null;
  const o = { tb: st.timebase, slope: st.slope, level: st.level, auto: st.auto, trigType: st.trigger_type, pulseNeg: st.pulse_neg, pulseWhen: st.pulse_when, pulseNs: st.pulse_time_ns };
  const out = {};
  for (const k of FIELDS) if (Number.isInteger(o[k])) out[k] = o[k];
  return REQUIRED.every((k) => k in out) ? out : null;
}

/** Checks one setup (fields only). Returns {ok, setup, problems}; the ranges are those of the firmware, taken from configRefusal(). */
export function validateSetup(obj) {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return { ok: false, setup: null, problems: ['not an object'] };
  const setup = {}, problems = [];
  for (const k of FIELDS) {
    if (obj[k] === undefined || obj[k] === null) { if (REQUIRED.includes(k)) problems.push(`${k} is missing`); continue; }
    if (!Number.isInteger(obj[k])) { problems.push(`${k} is not an integer`); continue; }
    setup[k] = obj[k];
  }
  if (!problems.length && setup.pulseNs !== undefined && (setup.pulseNs < 0 || setup.pulseNs > 0xfffffffe)) problems.push('pulseNs outside 20 ns .. 4 s');   // buildConfig wraps to 32 bits: check before
  if (!problems.length) { const why = configRefusal(buildConfig(setup)); if (why) problems.push(why); }
  return problems.length ? { ok: false, setup: null, problems } : { ok: true, setup, problems: [] };
}

/** Fields for hub.configure(): the setup without the creation time. Optional fields stay out, so the scope keeps its value. */
export const configFields = (setup) => Object.fromEntries(FIELDS.filter((k) => setup[k] !== undefined).map((k) => [k, setup[k]]));

/** Applies a setup through the hub (the guarded CONFIG command). Resolves to {ok, code}. */
export async function applySetup(hub, setup) {
  const v = validateSetup(setup);
  if (!v.ok) throw new Error(`setup is not valid: ${v.problems[0]}`);
  return hub.configure(configFields(v.setup));
}

export function describeSetup(s) {
  const trig = s.trigType === 1 ? 'pulse' : s.trigType === 4 ? 'timeout' : 'edge';
  return `tb ${s.tb}, ${trig} ${s.slope ? 'falling' : 'rising'}, level ${s.level}, ${s.auto ? 'auto' : 'normal'}${s.trigType ? `, width ${s.pulseNs} ns` : ''}`;
}

/** Named setups on top of a storage object with getItem / setItem (localStorage or a test double). */
export class SetupStore {
  constructor(storage, key = SETUPS_KEY) { this.storage = storage; this.key = key; }
  load() {
    try { const o = JSON.parse(this.storage.getItem(this.key) || '{}'); return o && typeof o === 'object' && !Array.isArray(o) ? o : {}; } catch (_) { return {}; }
  }
  _save(all) { try { this.storage.setItem(this.key, JSON.stringify(all)); return true; } catch (_) { return false; } }
  names() { return Object.keys(this.load()).sort((a, b) => a.localeCompare(b)); }
  get(name) { return this.load()[name] || null; }
  save(name, setup) {
    name = cleanName(name);
    if (!name) return { ok: false, error: 'Enter a name for the setup.' };
    const v = validateSetup(setup);
    if (!v.ok) return { ok: false, error: v.problems[0] };
    const all = this.load();
    if (!(name in all) && Object.keys(all).length >= MAX_SETUPS) return { ok: false, error: `At most ${MAX_SETUPS} setups.` };
    all[name] = { ...v.setup, created: new Date().toISOString() };
    return this._save(all) ? { ok: true, name } : { ok: false, error: 'The browser did not allow saving (storage blocked). Use Export.' };
  }
  remove(name) { const all = this.load(); const had = name in all; delete all[name]; this._save(all); return had; }
  rename(from, to) {
    to = cleanName(to); const all = this.load();
    if (!(from in all)) return { ok: false, error: 'No such setup.' };
    if (!to) return { ok: false, error: 'Enter a name.' };
    if (to !== from && to in all) return { ok: false, error: `"${to}" exists already.` };
    const v = all[from]; delete all[from]; all[to] = v;
    return this._save(all) ? { ok: true, name: to } : { ok: false, error: 'Storage blocked.' };
  }
  exportJson() { return { format: SETUPS_FORMAT, setups: this.load() }; }
  /** Imports a file (text or object); invalid entries are skipped and listed. Existing names are overwritten. */
  importJson(input) {
    let o = input;
    if (typeof input === 'string') { try { o = JSON.parse(input); } catch (e) { return { ok: false, imported: 0, problems: [`not valid JSON: ${e.message}`] }; } }
    if (!o || typeof o !== 'object' || typeof o.format !== 'string' || !o.format.startsWith('opentrace-setups/')) return { ok: false, imported: 0, problems: ['not an OpenTrace setups file (format field missing)'] };
    if (!o.setups || typeof o.setups !== 'object' || Array.isArray(o.setups)) return { ok: false, imported: 0, problems: ['no setups list'] };
    const problems = [];
    if (o.format !== SETUPS_FORMAT) problems.push(`format ${o.format} is newer than ${SETUPS_FORMAT}; read as far as possible`);
    let n = 0;
    for (const [name, s] of Object.entries(o.setups)) {
      const r = this.save(name, s);
      if (r.ok) n++; else problems.push(`"${String(name).slice(0, 30)}": ${r.error}`);
    }
    return { ok: n > 0, imported: n, problems };
  }
}
