// Link commands of otd (docs/otd.md) and decoding of the replies. A thin pass-through: it builds frames, sends them and decodes the reply.
// The safety policy lives in the firmware (hw_reg_allowed(), relay budget in analog.c), so no client-side allow list is duplicated here.
// Refused here: the AFE cold-start ops (assertAllowed) and SHELL lines outside a narrow read-only list (shellRefusal).
// The firmware serves shell, file read/write, RAW and quit only for a paired client (js/pairing.js); shellRefusal() is a client-side help,
// not a security boundary. A Scope built on a GatedLink sends the shell inside AUTH; without a token Scope.shell() throws NotAuthorizedError.

import { HEAD_NORMAL, HEAD_DEBUG } from './frame.js';
import { fetchScreen } from './screenshot.js';

export const CMD = { ECHO: 0x00, SHELL: 0x11, PAIR: 0x51, AUTH: 0x52, READ_REGS: 0x61, ACQUIRE: 0x62, CONFIG: 0x70, STATUS: 0x71, SCREEN: 0x66, UI_KEY: 0x72, HISTORY: 0x75, LOG: 0x76, CURSOR: 0x77, AFE: 0x7c };
export const SAMPLES = 4064;
// READ_REGS (0x61) only reads. The FIFO (0..3) and the key register 0x0e read back as 0 on the device itself (reading would consume data).
// READ_REGS_ALLOWED lists the registers the diagnosis report reads (docs/diag_report.md section 6): status, FPGA version, read-back table.
export const READ_REGS_ALLOWED = [0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x0f, 0x10, 0x13, 0x14, 0x15];

const enc = new TextEncoder();
const dec = new TextDecoder('utf-8', { fatal: false });

// CONFIG (0x70): time base, trigger, RUN / STOP / SINGLE
// The firmware validates every field (config.c cfg_apply_payload: time base 9..31, level +-1000 counts, ...); an out-of-range value changes nothing.
// Reply: 0 ok, 1 refused, 2 no hardware. configRefusal() is only a pure check that js/setups.js uses to warn about an imported setup file.
export const CFG_KEEP8 = 0xFF, CFG_KEEP16 = 0x7FFF, CFG_KEEP32 = 0xFFFFFFFF;
export const CONFIG_LENGTH = 19;
export const CONFIG_LENGTH_HOLDOFF = 41;  // 19 + math / filter / spectrum tail (0xFF = keep) + hold-off u32 at offset 37
export const HOLDOFF_MIN = 10, HOLDOFF_MAX = 1000000000;    // 10 ns clocks: 100 ns .. 10 s
export const TRIG_TYPES = { edge: 0, pulse: 1, timeout: 4 };
export const MODES = { run: 0, stop: 1, single: 2 };

/** Payload of CONFIG from named fields; omitted fields keep their value in the scope.
 *  Fields: tb (9..31), slope (0 rising, 1 falling), level (counts, -1000..1000), auto (1 auto, 0 normal), mode (0 run, 1 stop, 2 single),
 *  trigType (0 edge, 1 pulse, 4 timeout), pulseNeg (0/1), pulseWhen (0 =, 1 !=, 2 >, 3 <), pulseNs (20 .. 4e9),
 *  holdoff (trigger hold-off in 10 ns clocks, 10 .. 1e9 = 100 ns .. 10 s; given: a 41 byte payload with the hold-off at offset 37 and the tail fields kept). */
export function buildConfig(o = {}) {
  const withHold = o.holdoff !== undefined && o.holdoff !== null;
  const p = new Uint8Array(withHold ? CONFIG_LENGTH_HOLDOFF : CONFIG_LENGTH), v = new DataView(p.buffer);
  if (withHold) { p.fill(0xFF, CONFIG_LENGTH); v.setUint32(37, o.holdoff >>> 0, true); }
  const u8 = (x) => (x === undefined || x === null ? CFG_KEEP8 : x);
  p[0] = u8(o.tb); p[1] = u8(o.slope);
  v.setInt16(2, o.level === undefined || o.level === null ? CFG_KEEP16 : o.level, true);
  v.setUint16(4, 0xFFFF, true);
  p[6] = u8(o.auto); p[7] = u8(o.mode);
  v.setUint32(8, CFG_KEEP32, true);
  p[12] = u8(o.trigType); p[13] = u8(o.pulseNeg); p[14] = u8(o.pulseWhen);
  v.setUint32(15, o.pulseNs === undefined || o.pulseNs === null ? CFG_KEEP32 : o.pulseNs >>> 0, true);
  return p;
}

/** Null if the CONFIG payload looks like one the UI would build, else the reason. Used by js/setups.js to flag an imported setup. */
export function configRefusal(p) {
  if (p.length !== CONFIG_LENGTH && p.length !== CONFIG_LENGTH_HOLDOFF) return `CONFIG payload must be ${CONFIG_LENGTH} bytes (${CONFIG_LENGTH_HOLDOFF} with a hold-off; the tail with math, filter and spectrum is not used)`;
  const v = new DataView(p.buffer, p.byteOffset, p.byteLength);
  const keepOr = (x, keep, ok) => x === keep || ok(x);
  if (v.getUint16(4, true) !== 0xFFFF) return 'CONFIG: trigger sensitivity is not set by the app';
  if (v.getUint32(8, true) !== CFG_KEEP32) return 'CONFIG: sleep time is not set by the app';
  if (!keepOr(p[0], CFG_KEEP8, (x) => x >= 9 && x <= 31)) return 'CONFIG: time base outside 9..31';
  if (!keepOr(p[1], CFG_KEEP8, (x) => x <= 1)) return 'CONFIG: slope must be 0 or 1';
  if (!keepOr(v.getInt16(2, true), CFG_KEEP16, (x) => x >= -1000 && x <= 1000)) return 'CONFIG: level outside +-1000 counts';
  if (!keepOr(p[6], CFG_KEEP8, (x) => x <= 1)) return 'CONFIG: auto must be 0 or 1';
  if (!keepOr(p[7], CFG_KEEP8, (x) => x <= 2)) return 'CONFIG: mode must be 0 (run), 1 (stop) or 2 (single)';
  if (!keepOr(p[12], CFG_KEEP8, (x) => x === 0 || x === 1 || x === 4)) return 'CONFIG: trigger type must be edge, pulse or timeout';
  if (!keepOr(p[13], CFG_KEEP8, (x) => x <= 1)) return 'CONFIG: pulse polarity must be 0 or 1';
  if (!keepOr(p[14], CFG_KEEP8, (x) => x <= 3)) return 'CONFIG: pulse condition must be 0..3';
  if (!keepOr(v.getUint32(15, true), CFG_KEEP32, (x) => x >= 20 && x <= 4000000000)) return 'CONFIG: pulse time outside 20 ns .. 4 s';
  if (p.length === CONFIG_LENGTH_HOLDOFF && !keepOr(v.getUint32(37, true), CFG_KEEP32, (x) => x >= HOLDOFF_MIN && x <= HOLDOFF_MAX)) return 'CONFIG: hold-off outside 100 ns .. 10 s';
  return null;
}

// AFE (0x7c): the analog front end. target/otd/analog.c guards every op for every caller: the analog stage is written only on a scope started with -K (cold start),
// relay order, minimum delays between relay bits / range changes, a relay-change budget, position clamp, latched faults. Ops are sent
// unchanged; the reply (0 done, else a reason, see vertical.js REASONS) decides.
//   op 0 [0]                    read the gate state (3 bytes of the reply: gate file present, front end initialised by the cold start, fault)
//   op 1 [1, ch, code u16]      position DAC of ch, absolute code
//   op 2 [2, ch, delta i16]     position DAC of ch, cold-start code plus a delta
//   op 5 [5, ch, range, allow]  V/div: range 0 .. 10 of channel 0 / 1; allow 1 for the three most sensitive ranges (below 20 mV/div at the input)
//   op 6 [6, ch, mode]          coupling 0 DC, 1 AC, 2 GND (the firmware steps through AC)
//   op 7 [7, ch, on]            bandwidth limit 0 / 1
//   op 8 [8, ch, i16]           position in counts, 25 per division (the firmware also applies the limit of the range)
// Refused here (AFE_COLD_START_OPS): ops 9, 10, 11, the cold start of the analog stage (analog.c). Opening analog.enable is not a link command.
export const AFE_POSITION_LIMIT = 100;
export const AFE_OPS = { STATUS: 0, RANGE: 5, COUPLING: 6, BW: 7, POSITION: 8 };
// Ops 1..4 are gate steps (position DAC writes, unused ops); 9..11 are the cold start. The vertical features use only ops 5..8 and the STATUS block.
const AFE_COLD_START_OPS = new Set([1, 2, 3, 4, 9, 10, 11]);

/** Null for every AFE payload except the cold-start ops (see the comment above); else the reason. */
export function afeRefusal(p) {
  if (!p.length) return 'AFE: empty payload';
  return AFE_COLD_START_OPS.has(p[0]) ? `AFE op ${p[0]}: gate steps (raw position DAC) and the cold start of the analog stage are not sent from this app (open decision of the owner, not a firmware limit)` : null;
}

// UI_KEY (0x72): every key of the panel. The firmware decides what a key does from its state; js/frontpanel.js maps keys to numbers.
export const UI_KEYS = { CH1_MENU: 24, CH2_MENU: 30, FN_PROBE: 2, FN_INVERT: 3, FN_CHANNEL: 4 };
export const CHANNEL_PAGES = [18, 19];                // menu_page of STATUS while the page of CH1 / CH2 is open (-1 = no menu)


const SHELL_ALLOWED = new Set(['cat', 'ls', 'ps', 'uptime', 'dmesg', 'df', 'free', 'uname', 'head', 'tail', 'wc', 'grep',
  'md5sum', 'mount', 'lsmod', 'ifconfig', 'hostname', 'id', 'whoami', 'pwd', 'date']);
const SHELL_NOARGS = new Set(['dmesg', 'mount', 'lsmod', 'ifconfig', 'hostname', 'id', 'whoami', 'pwd', 'date', 'uptime']);
const SHELL_ARG = /^[A-Za-z0-9_.\-\/:=+,@%]+$/;

/** Returns null if the shell command line is read-only and allowed, else the reason (string). */
export function shellRefusal(line) {
  if (typeof line !== 'string' || !line.trim()) return 'empty command';
  if (line.length > 300) return 'command too long';
  if (/[`$;&<>()\\'"\n\r*?{}!]/.test(line)) return 'shell metacharacter';
  const segments = line.split('|');
  if (segments.length > 3) return 'too many pipes';
  for (const seg of segments) {
    const t = seg.trim().split(/\s+/).filter(Boolean);
    if (!t.length) return 'empty pipe segment';
    if (!SHELL_ALLOWED.has(t[0])) return `command not allowed: ${t[0]}`;
    if (SHELL_NOARGS.has(t[0]) && t.length > 1) return `${t[0]} takes no arguments here`;
    for (const a of t.slice(1)) {
      if (!SHELL_ARG.test(a)) return `argument not allowed: ${a}`;
      if (a.startsWith('/dev') || a.includes('..')) return `path not allowed: ${a}`;
    }
  }
  return null;
}

/** Throws for an unknown head or command, an AFE cold-start op, or a SHELL line outside the read-only list. Everything else is sent unchanged. */
export function assertAllowed(head, cmd, payload = new Uint8Array(0)) {
  const bad = (why) => { throw new Error(`refused: head 0x${head.toString(16)} cmd 0x${cmd.toString(16)}: ${why}`); };
  if (head === HEAD_NORMAL && cmd === CMD.ECHO) return;
  if (head !== HEAD_DEBUG) bad('only debug-head link commands are allowed');
  switch (cmd) {
    case CMD.CONFIG: return;
    case CMD.STATUS: if (payload.length) bad('STATUS has no payload'); return;
    case CMD.READ_REGS: return;
    case CMD.ACQUIRE: if (payload.length !== 6) bad('ACQUIRE payload must be 6 bytes'); return;
    case CMD.LOG:
      if (payload.length < 1 || (payload[0] !== 0 && payload[0] !== 4)) bad('LOG: only op 0 (info) and 4 (read)');
      return;
    case CMD.CURSOR:  // horizontal position / zoom window (ops 5, 6, 7): display setting only
      if (!payload.length || payload[0] < 5 || payload[0] > 7) bad('CURSOR: only op 5 (horizontal get), 6 (set) and 7 (position 0)');
      if (payload[0] === 6 && payload.length !== 4) bad('CURSOR op 6 needs [6, position i16, zoom u8]');
      return;
    case CMD.HISTORY: return;
    case CMD.AFE: { const r = afeRefusal(payload); if (r) bad(r); return; }
    case CMD.SCREEN: if (payload.length !== 7) bad(`SCREEN needs [offset u32, count u16, flags u8] (7 bytes), got ${payload.length}`); return;
    case CMD.UI_KEY: if (payload.length !== 2) bad(`UI_KEY needs exactly 2 bytes (key u16), got ${payload.length}`); return;
    case CMD.SHELL: { const r = shellRefusal(dec.decode(payload)); if (r) bad(r); return; }
    default: bad('command not in the allow list');
  }
}

// decoding

class Reader {
  constructor(u8) { this.u8 = u8; this.dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength); }
  get length() { return this.u8.length; }
  has(off, n) { return off + n <= this.u8.length; }
  u8at(o) { return this.dv.getUint8(o); }
  i8(o) { return this.dv.getInt8(o); }
  u16(o) { return this.dv.getUint16(o, true); }
  i16(o) { return this.dv.getInt16(o, true); }
  u32(o) { return this.dv.getUint32(o, true); }
  u64(o) { return this.dv.getUint32(o, true) + this.dv.getUint32(o + 4, true) * 4294967296; }
  i64(o) { return Number(this.dv.getBigInt64(o, true)); }
}

const TYPES = { u8: [1, 'u8at'], i8: [1, 'i8'], u16: [2, 'u16'], i16: [2, 'i16'], u32: [4, 'u32'], u64: [8, 'u64'] };

// [offset, type, name]; names are the keys of docs/diag_report.md section 5. Offsets: docs/otd.md section 3 (STATUS), 11.4, 14.5, 17.2 and
// the order of cfg_status_payload() in target/otd/config.c. A field beyond the reply length is simply missing (older otd).
const STATUS_FIELDS = [
  [0, 'u8', 'state'], [1, 'u8', 'flags'], [2, 'u8', 'timebase'], [3, 'u8', 'slope'], [4, 'i16', 'level'], [6, 'u16', 'sensitivity'],
  [8, 'u8', 'auto'], [9, 'u8', 'mode'], [10, 'u32', 'sleep_after_s'], [14, 'u32', 'idle_s'], [18, 'u8', 'backlight'],
  [19, 'u32', 'waveforms_per_s'], [23, 'u32', 'records_total'], [27, 'u32', 'sample_period_ns'], [31, 'u16', 'last_status_reg'], [33, 'u16', 'trigger_dac'],
  [81, 'i8', 'menu_page'], [82, 'u8', 'popups'], [83, 'u8', 'cards'], [84, 'u8', 'persistence'], [85, 'u8', 'averaging'],
  [86, 'u8', 'autoset_running'], [87, 'u8', 'brightness'], [88, 'u8', 'remote_active'],
  [99, 'u8', 'trigger_type'], [100, 'u8', 'pulse_neg'], [101, 'u8', 'pulse_when'], [102, 'u32', 'pulse_time_ns'],
  [106, 'u8', 'detect_state'], [107, 'u8', 'detect_step'], [108, 'u8', 'detect_timebase'], [109, 'u8', 'detect_hint'],
  [110, 'u16', 'history_count'], [112, 'u16', 'history_capacity'], [114, 'u16', 'history_pos'], [116, 'u32', 'history_stored'], [120, 'u32', 'history_seq'],
  [124, 'u8', 'history_flags'], [125, 'u8', 'history_stride'], [126, 'u8', 'search_type'], [127, 'u8', 'search_state'], [128, 'u16', 'search_hits'],
  [130, 'u32', 'copy_us'], [134, 'u32', 'read_us'], [138, 'u32', 'clear_us'], [142, 'u32', 'interval_us'], [146, 'u32', 'pre_us'], [150, 'u32', 'blind_us'],
  [154, 'u32', 'rate_x100'], [158, 'u16', 'dead_permille'], [160, 'u32', 'last_read_us'], [164, 'u32', 'min_read_us'], [168, 'u32', 'max_read_us'],
  [172, 'u8', 'swtrig_mode'], [173, 'u8', 'swtrig_state'], [174, 'u8', 'swtrig_every'], [175, 'u8', 'swtrig_list'],
  [176, 'u32', 'swtrig_tested'], [180, 'u32', 'swtrig_matches'], [184, 'u32', 'swtrig_rate_x100'],
  [188, 'u32', 'settings_writes'], [192, 'u8', 'cursors_on'], [193, 'u8', 'cursor_sel'],
  [194, 'i16', 'cursor_t1'], [196, 'i16', 'cursor_t2'], [198, 'i16', 'cursor_v1'], [200, 'i16', 'cursor_v2'],
  [208, 'u8', 'log_running'], [209, 'u32', 'log_rows'], [213, 'u32', 'log_size'],
  [217, 'u8', 'mask_state'], [218, 'u32', 'mask_pass'], [222, 'u32', 'mask_fail'], [226, 'u8', 'refs_stored'], [227, 'u8', 'refs_shown'],
  [228, 'u8', 'mask_max_out'], [229, 'u16', 'mask_violations'],
  [301, 'i16', 'horizontal_position'], [303, 'u8', 'horizontal_zoom'], [304, 'u16', 'horizontal_span'], [306, 'u16', 'horizontal_start'], [308, 'u32', 'holdoff_clocks'],
  [312, 'u8', 'profile_state'], [313, 'u8', 'profile_reason'], [314, 'u32', 'profile_fingerprint'],
  [231, 'u8', 'math_on'], [232, 'u8', 'math_op'], [233, 'u8', 'math_scale'], [234, 'i8', 'math_shift'], [235, 'u8', 'math_cards'], [236, 'u8', 'math_detect'],
];
const STATE_TEXT = ['run', 'stopped', 'single armed', 'single done'];
// device profile (experimental, target/otd/profile.h): does the unit match the profile the firmware was installed with? STATUS offset 312.
export const PROFILE_STATES = ['supported', 'readonly', 'unknown', 'unchecked'];
export const PROFILE_REASONS = ['all checked values match the profile', 'simulator: there is no device to protect', 'no profile file on the scope (run the installer again)',
  'the profile file on the scope is not usable', 'the profile says: no support for this model', 'the board is not the one of the profile', 'this variant differs from the profile',
  'the FPGA design differs from the profile (or was not read)'];
export const PROFILE_TEXT = { supported: 'matches its profile: normal operation (experimental)', readonly: 'known board, this unit differs from its profile: read only, nothing is written to the hardware',
  unknown: 'not a device OpenTrace knows: the hardware is not touched', unchecked: 'the firmware reports no profile state (older firmware)' };
const SHAPE_TEXT = ['signal', 'sine', 'square'];

export function decodeStatus(payload) {
  const r = new Reader(payload);
  const out = { length: payload.length };
  for (const [off, type, name] of STATUS_FIELDS) {
    const [size, fn] = TYPES[type];
    if (r.has(off, size)) out[name] = r[fn](off);
  }
  const f = out.flags ?? 0;
  out.state_text = STATE_TEXT[out.state] ?? `unknown(${out.state})`;
  out.triggered = !!(f & 1); out.asleep = !!(f & 2); out.simulated_hw = !!(f & 4); out.fpga_present = !!(f & 8);
  for (let k = 0; k < 2; k++) {
    const a = 35 + 13 * k, b = 61 + 10 * k;
    const ch = {};
    if (r.has(a, 13)) {
      ch.freq_mhz = r.u64(a);               // milli-hertz
      ch.pkpk_counts = r.i16(a + 8);
      ch.rms_x100 = r.u16(a + 10);
      ch.shape = r.u8at(a + 12);
      ch.shape_text = SHAPE_TEXT[ch.shape] ?? `unknown(${ch.shape})`;
    }
    if (r.has(b, 10)) {
      ch.freq_spread_ppm = r.u32(b); ch.pk_spread_mv = r.u16(b + 4); ch.window = r.u8at(b + 6);
      ch.flags = r.u8at(b + 7); ch.freq_usable = !!(ch.flags & 4); ch.changes = r.u16(b + 8);
    }
    out[`ch${k + 1}`] = ch;
  }
  // vertical stage as the firmware reports it (display only, offsets 272..): per channel range code, coupling, bandwidth limit, probe, invert, on, position, uV per count
  if (r.has(272, 24)) {
    out.vert = [0, 1].map((k) => { const a = 272 + 12 * k; return { range: r.u8at(a), coupling: r.u8at(a + 1), bwlimit: r.u8at(a + 2), probe: r.u8at(a + 3), invert: r.u8at(a + 4), on: r.u8at(a + 5), position: r.i16(a + 6), uv_per_count: r.u32(a + 8) }; });
  }
  if (r.has(312, 6)) {
    const state = PROFILE_STATES[out.profile_state] ?? `unknown(${out.profile_state})`;
    out.profile = { state, reason_code: out.profile_reason, reason: PROFILE_REASONS[out.profile_reason] ?? `reason ${out.profile_reason}`, fingerprint: out.profile_fingerprint.toString(16).padStart(8, '0'),
      text: PROFILE_TEXT[state] ?? '', locked: state !== 'supported', simulator: out.profile_reason === 1 };
  }
  if (r.has(301, 11)) out.horizontal = { position: out.horizontal_position, zoom: out.horizontal_zoom, span: out.horizontal_span, start: out.horizontal_start, holdoff: out.holdoff_clocks };
  if (r.has(296, 5)) out.frontend = { live: r.u8at(296), armed: r.u8at(297), relay_changes: r.u8at(298), wait_s: r.u16(299) };
  if (r.has(89, 10)) { out.hist_kind = [r.u8at(89), r.u8at(90)]; out.spectrum_peak_hz = [r.u32(91), r.u32(95)]; }
  if (r.has(202, 6)) out.card_meas = Array.from(payload.subarray(202, 208));
  return out;
}

/** The reply of the horizontal ops of CURSOR (0x77 ops 5, 6, 7; layout in target/otd/link.c do_cursor): position in samples (the trigger point right of the screen centre), zoom index 0 .. 5
 *  (x1 .. x32), the window in samples, the first visible sample, the limits of the position at this zoom, the sample period and the position in ns, the hold-off in 10 ns clocks.
 *  { ok: false, result } when the scope refused (1 value out of range, 3 old firmware). */
export function decodeHorizontal(payload) {
  const r = new Reader(payload);
  if (!r.length || r.u8at(0) !== 0 || payload.length < 28) return { ok: false, result: r.length ? r.u8at(0) : -1 };
  return { ok: true, position: r.i16(1), zoom: r.u8at(3), span: r.u16(4), start: r.u16(6), min: r.i16(8), max: r.i16(10), periodNs: r.u32(12), positionNs: r.i64(16), holdoff: r.u32(24) };
}

export function decodeAcquire(payload) {
  const r = new Reader(payload);
  if (!r.length) throw new Error('empty ACQUIRE reply');
  const status = r.u8at(0);
  if (status !== 0) {
    return { ok: false, status, reason: status === 1 ? 'timeout' : status === 3 ? 'no FPGA' : `status ${status}`, statusReg: r.has(1, 2) ? r.u16(1) : null };
  }
  if (payload.length < 12 + 2 * SAMPLES) throw new Error(`ACQUIRE reply too short: ${payload.length} bytes`);
  const i8 = (from) => new Int8Array(payload.buffer.slice(payload.byteOffset + from, payload.byteOffset + from + SAMPLES));
  return {
    ok: true, status, statusReg: r.u16(1), count: r.u16(3), void: r.u16(5), tdc: r.u8at(7), cnt: r.u32(8),
    ch1: i8(12), ch2: i8(12 + SAMPLES),
  };
}

const u32 = (r, o) => r.u32(o);
export function decodeHistoryInfo(payload) {
  const r = new Reader(payload);
  if (!r.length || r.u8at(0) !== 0 || payload.length < 29) return { ok: false, result: r.length ? r.u8at(0) : -1 };
  return { ok: true, count: r.u16(1), capacity: r.u16(3), newestSeq: u32(r, 5), storedTotal: u32(r, 9), view: r.u16(13), storing: !!(r.u8at(15) & 1), browsing: !!(r.u8at(15) & 2), stride: r.u8at(16),
    searchState: r.u8at(17), searchType: r.u8at(18), hits: r.u16(19), skipped: u32(r, 21), copyUs: u32(r, 25) };
}
const HIST_HEAD = [['pos', 'u16'], ['idx', 'u32'], ['recSeq', 'u32'], ['tMs', 'u32'], ['ageMs', 'u32'], ['status', 'u16'], ['count', 'u16'], ['void', 'u16'], ['tdc', 'u8at'], ['cnt', 'u32'], ['tb', 'u8at'],
  ['slope', 'u8at'], ['level', 'i16'], ['sens', 'u16'], ['autotrig', 'u8at'], ['trigType', 'u8at'], ['pulseNeg', 'u8at'], ['pulseWhen', 'u8at'], ['pulseTimeNs', 'u32'], ['periodNs', 'u32'], ['readUs', 'u32'], ['blindUs', 'u32'], ['hit', 'u8at'], ['score', 'u32']];
const HIST_SIZE = { u8at: 1, u16: 2, i16: 2, u32: 4 };
export function decodeHistoryHeader(payload) {
  const r = new Reader(payload);
  if (!r.length || r.u8at(0) !== 0 || payload.length < 61) return { ok: false, result: r.length ? r.u8at(0) : -1 };
  const out = { ok: true }; let o = 1;
  for (const [name, fn] of HIST_HEAD) { out[name] = r[fn](o); o += HIST_SIZE[fn]; }
  return out;
}

export function decodeLogInfo(payload) {
  const r = new Reader(payload);
  if (r.u8at(0) !== 0 || payload.length < 44) return { ok: false, result: payload.length ? r.u8at(0) : -1 };
  return {
    ok: true, running: r.u8at(1), intervalMs: r.u32(2), flushMs: r.u32(6), maxBytes: r.u32(10), size: r.u32(14), oldSize: r.u32(18),
    rows: r.u32(22), fileWrites: r.u32(26), rotations: r.u32(30), rowsDropped: r.u32(34), pendingBytes: r.u16(38), deviceMs: r.u32(40),
  };
}

export function decodeAfeStatus(payload) {
  const r = new Reader(payload);
  if (payload.length < 22) return { ok: false, length: payload.length };
  const out = { ok: true, enabled: !!r.u8at(0), initialised: !!r.u8at(1), fault: !!r.u8at(2) };
  out.writes = r.u16(3); out.refused = r.u16(5); out.lastReason = r.u8at(7);
  out.coldPos = [r.u16(8), r.u16(10)]; out.lastCode = [r.u16(12), r.u16(14)];
  return out;
}

/** Kept for the tests and older callers: same guard. */
export const assertReadOnly = assertAllowed;

export function hex(u8) { return Array.from(u8, (b) => b.toString(16).padStart(2, '0')).join(''); }
export function text(u8) { return dec.decode(u8); }

// Scope: typed commands on top of any link with request(head, cmd, payload)

export class Scope {
  constructor(link) { this.link = link; }

  async _req(head, cmd, payload, opts) {
    const p = payload instanceof Uint8Array ? payload : Uint8Array.from(payload);
    assertAllowed(head, cmd, p);
    return this.link.request(head, cmd, p, opts);
  }

  async echo(data = 'sync') {
    const sent = Uint8Array.from([0, ...enc.encode(data)]);
    const t0 = performance.now();
    const r = await this._req(HEAD_NORMAL, CMD.ECHO, sent);
    const ms = performance.now() - t0;
    const same = r.length === sent.length && r.every((b, i) => b === sent[i]);
    return { ok: same, ms };
  }
  async status() { return decodeStatus(await this._req(HEAD_DEBUG, CMD.STATUS, [])); }
  async statusRaw() { return this._req(HEAD_DEBUG, CMD.STATUS, []); }
  async acquire({ delayUs = 0, timeoutMs = 1000 } = {}) {
    const p = new Uint8Array(6);
    new DataView(p.buffer).setUint32(0, delayUs, true);
    new DataView(p.buffer).setUint16(4, timeoutMs, true);
    return decodeAcquire(await this._req(HEAD_DEBUG, CMD.ACQUIRE, p, { timeoutMs: timeoutMs + 3000 }));
  }
  /** Time base, trigger and RUN / STOP / SINGLE through CONFIG (see buildConfig). Resolves to the firmware's answer: 0 ok, 1 value refused, 2 no hardware. */
  async config(fields) {
    const r = await this._req(HEAD_DEBUG, CMD.CONFIG, buildConfig(fields));
    return r.length ? r[0] : -1;
  }
  /** Horizontal position and zoom window of the display (CURSOR ops 5, 6, 7): read, set ({position} in samples and / or {zoom} index 0 .. 5), position 0. Each resolves to decodeHorizontal(). */
  async horizontal() { return decodeHorizontal(await this._req(HEAD_DEBUG, CMD.CURSOR, [5])); }
  async horizontalSet({ position, zoom } = {}) {
    const p = new Uint8Array(4), v = new DataView(p.buffer);
    p[0] = 6; v.setInt16(1, position === undefined || position === null ? 0x7fff : position, true); p[3] = zoom === undefined || zoom === null ? 0xff : zoom;
    return decodeHorizontal(await this._req(HEAD_DEBUG, CMD.CURSOR, p));
  }
  async horizontalReset() { return decodeHorizontal(await this._req(HEAD_DEBUG, CMD.CURSOR, [7])); }
  async readReg(reg) {
    const r = await this._req(HEAD_DEBUG, CMD.READ_REGS, [reg, 1]);
    if (r.length < 2) throw new Error('short register reply');
    return r[0] | (r[1] << 8);
  }
  /** The record history of the device service (read only): info, the header of the record at position pos (1 = oldest .. count) and a chunk of samples. */
  async historyInfo() { return decodeHistoryInfo(await this._req(HEAD_DEBUG, CMD.HISTORY, [0])); }
  async historyHeader(pos) { return decodeHistoryHeader(await this._req(HEAD_DEBUG, CMD.HISTORY, [2, pos & 255, pos >> 8])); }
  async historySamples(pos, ch, offset, n) {
    const r = await this._req(HEAD_DEBUG, CMD.HISTORY, [3, pos & 255, pos >> 8, ch, offset & 255, offset >> 8, n & 255, n >> 8]);
    if (!r.length || r[0] !== 0 || r.length < 8 + n) throw new Error(`history samples failed (result ${r.length ? r[0] : 'none'})`);
    return r.subarray(8, 8 + n);
  }
  /** One stored record as acquire() would deliver it ({ok, ch1, ch2, statusReg, ...}) plus its header. Four to five link requests. */
  async historyRecord(pos, chunk = 2032) {
    const head = await this.historyHeader(pos);
    if (!head.ok) return { ok: false, status: head.result, reason: `history position ${pos} (result ${head.result})` };
    const chans = [];
    for (let ch = 0; ch < 2; ch++) {
      const buf = new Int8Array(SAMPLES);
      for (let off = 0; off < SAMPLES; off += chunk) { const n = Math.min(chunk, SAMPLES - off), d = await this.historySamples(head.pos, ch, off, n); buf.set(new Int8Array(d.buffer.slice(d.byteOffset, d.byteOffset + n)), off); }
      chans.push(buf);
    }
    return { ok: true, status: 0, statusReg: head.status, count: head.count, void: head.void, tdc: head.tdc, cnt: head.cnt, ch1: chans[0], ch2: chans[1], header: head };
  }
  async logInfo() { return decodeLogInfo(await this._req(HEAD_DEBUG, CMD.LOG, [0])); }
  async afeStatus() { return decodeAfeStatus(await this._req(HEAD_DEBUG, CMD.AFE, [0])); }
  /** The gate as the writer reports it (AFE op 0, first three bytes): {gateFile, initialised, fault}, or null when the scope does not answer like that. */
  async afeGate() {
    const r = await this._req(HEAD_DEBUG, CMD.AFE, [AFE_OPS.STATUS]);
    return r.length >= 3 ? { gateFile: !!r[0], initialised: !!r[1], fault: !!r[2] } : null;
  }
  // The four gated writes of the front end (ch 0 / 1). Each resolves to the firmware's reason code: 0 done, else see REASONS in vertical.js; -1 = no answer.
  async _afeWrite(payload) { const r = await this._req(HEAD_DEBUG, CMD.AFE, payload); return r.length ? r[0] : -1; }
  afeSetRange(ch, range, allowSensitive = false) { return this._afeWrite([AFE_OPS.RANGE, ch, range, allowSensitive ? 1 : 0]); }
  afeSetCoupling(ch, mode) { return this._afeWrite([AFE_OPS.COUPLING, ch, mode]); }
  afeSetBandwidth(ch, on) { return this._afeWrite([AFE_OPS.BW, ch, on ? 1 : 0]); }
  afeSetPosition(ch, counts) { return this._afeWrite([AFE_OPS.POSITION, ch, counts & 255, (counts >> 8) & 255]); }
  /** Presses any key of the panel (index in hantek.KEYS, js/frontpanel.js KEYS); the firmware decides what it does. Callers check
   *  preconditions (e.g. vertical.js: FN-2 .. FN-4 only mean "probe / invert / channel" inside a channel page). */
  async uiKey(key) {
    const r = await this._req(HEAD_DEBUG, CMD.UI_KEY, [key & 255, key >> 8]);
    return r.length ? r[0] : -1;
  }
  /** The picture of the scope's screen (Experimental, js/screenshot.js): { rgb565: Uint16Array(800 x 480), info }. Throws ScreenUnavailable on a firmware without the command. */
  screen(opts = {}) { return fetchScreen((p) => this._req(HEAD_DEBUG, CMD.SCREEN, p, { timeoutMs: 6000 }), opts); }
  async shell(line) { return text(await this._req(HEAD_DEBUG, CMD.SHELL, enc.encode(line), { timeoutMs: 8000 })); }
}
