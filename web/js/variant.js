// Device-variant facts for the report (docs/diag_report.md section 12). Port of tools/opentrace/variant.py: pure functions, no I/O.
// Same parsers, same reference values (our own DSO5072P), same comparison list. tools/tests/test_diag_variant.py runs both on the same
// report and demands equal results.

export const PANEL_SCHEMA = 'opentrace-panel/1';
export const EEPROM_OPTIONS = ['pcb', 'lcd', 'front', 'usb', 'touch', 'net', 'iso', 'buf', 'sd', 'vei', 'dds', 'key', 'bw'];
export const FILES_HASHED = ['/dn.rbf', '/keyprotocol.inf', '/protocol.inf'];      // size and md5 only, never contents
export const MTD_TYPE_DEVICES = [0, 1, 2, 3, 4, 5, 6, 7];
export const VERDICTS = ['same', 'differs', 'unknown'];
const TOL_MEM = 0.02;
const EEPROM_REF = ['100', '0', '0', '0', '0', '0', '0', '2', '0', '0', '0', '0', 'absent'];

// [key, label, ours]; ours = reference values of a DSO5072P
export const REFERENCE = [
  ['usb_id', 'USB VID:PID', '049f:505a'],
  ['dst_type', 'Internal type name (sys.inf)', 'dst1202b'],
  ['soft_version', 'Software version (sys.inf)', '3.40.0(130717.0)'],
  ['fpga_design', 'FPGA design version (register 0x13)', '0x8103'],
  ['fpga_text', 'FPGA version text (sys.inf)', '0xffff8103'],
  ['rbf_size', 'FPGA bitstream file size', '149738'],
  ['rbf_md5', 'FPGA bitstream md5', 'd8529f881035df716a76a92a2b723c7a'],
  ['keyprotocol_md5', 'Key name list file md5', '5267feef9cbab948591fcb509294b9da'],
  ['protocol_md5', 'Settings layout file md5', '8b362d82ee0e4282e55c256a37bcaa89'],
  ...EEPROM_OPTIONS.map((k, i) => [`eeprom_${k}`, `EEPROM option [${k}]`, EEPROM_REF[i]]),
  ['cpu_processor', 'CPU', 'ARM926EJ-S rev 5 (v5l)'],
  ['cpu_hardware', 'Board name (cpuinfo Hardware)', 'SMDK2416'],
  ['kernel_release', 'Kernel release', '3.2.35'],
  ['kernel_build', 'Kernel build', '#4 PREEMPT Thu Mar 7 13:04:46 CST 2013'],
  ['cmdline', 'Kernel command line', 'noinitrd ubi.mtd=3 root=ubi0:rootfs rootfstype=ubifs init=/linuxrc console=ttySAC0 mem=64M'],
  ['mem_total_kb', 'MemTotal (kB, within 2 %)', '59152'],
  ['mtd_layout', 'Flash partitions (name:size:erase size)',
    'Bootloader:00100000:00020000,LOGO:00200000:00020000,Kernel:00400000:00020000,ROOTFS:07900000:00020000,rootfs:073a5000:0001f000'],
  ['flash_type', 'Flash type (/sys/class/mtd/*/type)', 'nand'],
  ['fb_bpp', 'Framebuffer bits per pixel', '16'],
  ['fb_width', 'Framebuffer width', '800'],
  ['panel_f_keys', 'Panel: number of F keys', '8'],
  ['panel_knobs', 'Panel: number of knobs (rotary)', '8'],
  ['panel_push_knobs', 'Panel: knobs with a push key', '5'],
  ['panel_keys', 'Panel: number of keys learned', '48'],
  ['panel_missing', 'Panel: keys of our table that this panel lacks', 'none'],
  ['panel_codes', 'Panel: key scan codes equal to ours', 'all equal'],
  ['panel_leds', 'Panel: LED bit assignment (LED lab)', '0:KNOB 2:RUN 3:STOP 4:CH1 5:MATH 6:CH2'],
];
export const REF_LEDS = { 0: 'KNOB', 2: 'RUN', 3: 'STOP', 4: 'CH1', 5: 'MATH', 6: 'CH2' };
const LED_SYNONYMS = { MULTI: 'KNOB', V0: 'KNOB', MULTIPURPOSE: 'KNOB', 'MULTI-PURPOSE': 'KNOB', 'MULTI KNOB': 'KNOB', 'KNOB LED': 'KNOB',
  STOPPED: 'STOP', RUNNING: 'RUN', M: 'MATH', 'CHANNEL 1': 'CH1', 'CHANNEL 2': 'CH2', 'CH 1': 'CH1', 'CH 2': 'CH2' };
export const REF_KEY_CODES = {
  'CT-AUTOSET': 0, 'CT-RS': 48, 'MENU-SR': 16, 'MENU-MEASURE': 22, 'MENU-ACQUIRE': 18, 'MENU-UTILITY': 36, 'MENU-CURSOR': 20, 'MENU-DISPLAY': 4,
  'VT-MATH-MENU': 84, 'VT-CH1-MENU': 50, 'VT-CH1-PSUB': 41, 'VT-CH1-PADD': 44, 'VT-CH1-PZERO': 42, 'VT-CH1-VBSUB': 92, 'VT-CH1-VBADD': 88,
  'VT-CH2-MENU': 68, 'VT-CH2-PSUB': 124, 'VT-CH2-PADD': 125, 'VT-CH2-PZERO': 121, 'VT-CH2-VBSUB': 8, 'VT-CH2-VBADD': 8,
  'HZ-PSUB': 108, 'HZ-PADD': 104, 'HZ-TBSUB': 25, 'HZ-TBADD': 24, 'TG-MENU': 96, 'TG-PSUB': 72, 'TG-PADD': 77, 'TG-PZERO': 74,
};

export const clean = (v, n = 80) => String(v).replace(/[^\x20-\x7e]/g, '').trim().slice(0, n);

export function parseSysInf(text) {
  const out = {};
  let name = null;
  for (const ln of (text || '').split('\n')) {
    const m = /^\s*\[([^\]]{1,40})\]\s*(.*)$/.exec(ln.replace(/\r$/, ''));
    if (m) {
      name = m[1].trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
      const val = m[2].trim();
      if (/serial|mac|passw|key/.test(name)) { name = null; continue; }
      if (val) { out[name] = clean(val); name = null; }
      continue;
    }
    if (name && ln.trim()) { out[name] = clean(ln); name = null; }
  }
  return out;
}

/** -> { options, unlisted, withheld } (values only for EEPROM_OPTIONS; the serial line is never kept). */
export function parseEeprom(text) {
  const options = {}, unlisted = [];
  let withheld = 0;
  for (const ln of (text || '').replace(/\x00+/g, '\n').split('\n')) {
    const m = /^\s*\[([^\]]{1,40})\]\s*(.*)$/.exec(ln.replace(/\r$/, ''));
    if (!m) continue;
    const name = m[1].trim().toLowerCase();
    if (/serial|mac|passw|ssid|key code/.test(name)) { withheld++; continue; }
    if (EEPROM_OPTIONS.includes(name)) {
      const v = clean(m[2], 16);
      if (/^[0-9A-Za-z._-]{0,16}$/.test(v)) options[name] = v;
    } else if (/^[a-z ]{1,24}$/.test(name) && !unlisted.includes(name)) unlisted.push(name);
  }
  return { options, unlisted, withheld };
}

export function parseCpuinfo(text) {
  const out = {};
  for (const ln of (text || '').split('\n')) {
    const m = /^\s*([A-Za-z][A-Za-z ]*?)\s*:\s*(.*)$/.exec(ln.replace(/\r$/, ''));
    if (!m) continue;
    const k = m[1].trim().toLowerCase(), v = clean(m[2]);
    if ((k === 'processor' || k === 'model name') && !('processor' in out)) out.processor = v;
    else if (k === 'hardware') out.hardware = v;
    else if (k === 'revision') out.revision = v;
    else if (k === 'bogomips') out.bogomips = v;
    else if (k === 'cpu architecture') out.architecture = v;
    else if (k === 'cpu part') out.part = v;
    else if (k === 'features') out.features = v;
  }
  return out;
}

export function parseProcVersion(text) {
  const m = /Linux version (\S+)/.exec(text || '');
  const first = (text || '').trim() ? (text || '').trim().split('\n')[0] : '';
  const b = /(#\d+ .*?)\s*$/.exec(first);
  return { release: m ? m[1] : null, build: b ? clean(b[1], 80) : null };
}

export function parseMeminfoTotal(text) {
  const m = /^MemTotal:\s+(\d+)\s*kB/m.exec(text || '');
  return m ? parseInt(m[1], 10) : null;
}

export function parseMtd(text) {
  const out = [];
  for (const ln of (text || '').split('\n')) {
    const m = /^(mtd\d+):\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+"([^"]{0,32})"/.exec(ln);
    if (m) out.push({ dev: m[1], size: m[2].toLowerCase(), erasesize: m[3].toLowerCase(), name: m[4] });
  }
  return out;
}

export const mtdLayout = (parts) => parts.map((p) => `${p.name}:${p.size}:${p.erasesize}`).join(',') || null;

export function parseMd5Lines(text) {
  const out = {};
  for (const ln of (text || '').split('\n')) {
    const m = /^([0-9a-f]{32})\s+\*?(\S+)\s*$/.exec(ln.trim());
    if (m) out[m[2]] = m[1];
  }
  return out;
}

export function parseFbVirtual(text) {
  const m = /^\s*(\d+)\s*,\s*(\d+)/.exec(text || '');
  return m ? [parseInt(m[1], 10), parseInt(m[2], 10)] : [null, null];
}

export function firstInt(text) {
  const t = (text || '').trim();
  const m = /^\s*(\d+)\s*$/.exec(t ? t.split('\n')[0] : '');
  return m ? parseInt(m[1], 10) : null;
}

/** `ls -l` of absolute paths -> [{name, size}] */
export function parseLsFiles(text) {
  const out = [];
  for (const ln of (text || '').split('\n')) {
    const m = /^-\S+\s+\d+\s+\S+\s+\S+\s+(\d+)\s+.*?\s(\/\S+)$/.exec(ln.trim());
    if (m) out.push({ name: m[2], size: parseInt(m[1], 10) });
  }
  return out;
}

const NAME = /^[A-Z0-9][A-Z0-9-]{0,23}$/;
const LEDTXT = /^[A-Za-z0-9 _.+/-]{0,24}$/;
const TOP = ['schema', 'created', 'tool', 'keys', 'skipped', 'f_keys', 'knobs', 'leds', 'leds_source', 'notes', 'counts'];
export const MAX_PANEL_BYTES = 40000;
const ints = (v, n) => (Array.isArray(v) ? v.slice(0, n).filter((x) => Number.isInteger(x) && x >= 0 && x <= 65535) : []);
const isObj = (o) => o !== null && typeof o === 'object' && !Array.isArray(o);

export function panelCounts(p) {
  const knobs = p.knobs || [];
  return { keys_learned: Object.keys(p.keys || {}).length, keys_skipped: (p.skipped || []).length, f_keys: (p.f_keys || []).length,
    knobs: knobs.length, push_knobs: knobs.filter((k) => k.push).length, leds: Object.keys(p.leds || {}).length };
}

/** -> { clean, error } */
export function sanitizePanel(obj) {
  if (!isObj(obj)) return { clean: null, error: 'panel file is not a JSON object' };
  if (!String(obj.schema ?? '').startsWith('opentrace-panel/')) return { clean: null, error: 'schema is not opentrace-panel/<n>' };
  if (JSON.stringify(obj).length > MAX_PANEL_BYTES) return { clean: null, error: 'panel file is larger than 40 KB' };
  const c = { schema: obj.schema === PANEL_SCHEMA ? PANEL_SCHEMA : String(obj.schema).slice(0, 24), created: clean(obj.created ?? '', 24), tool: clean(obj.tool ?? '', 40),
    keys: {}, skipped: [], f_keys: [], knobs: [], leds: {}, leds_source: null, notes: [], counts: {} };
  if (isObj(obj.keys)) for (const [k, v] of Object.entries(obj.keys)) {
    if (NAME.test(k) && isObj(v) && Number.isInteger(v.code)) c.keys[k] = { code: v.code, extra: ints(v.extra, 64) };
  }
  for (const fld of ['skipped', 'f_keys']) c[fld] = Array.isArray(obj[fld]) ? obj[fld].slice(0, 64).map(String).filter((x) => NAME.test(x)) : [];
  if (Array.isArray(obj.knobs)) for (const kb of obj.knobs.slice(0, 16)) {
    if (isObj(kb) && NAME.test(String(kb.id ?? ''))) {
      c.knobs.push({ id: kb.id, add: String(kb.add || '').slice(0, 24), sub: String(kb.sub || '').slice(0, 24), cycle: ints(kb.cycle, 8),
        push: kb.push ? String(kb.push).slice(0, 24) : null, push_code: Number.isInteger(kb.push_code) ? kb.push_code : null, effect_seen: clean(kb.effect_seen || '', 40) || null });
    }
  }
  if (isObj(obj.leds)) for (const [b, v] of Object.entries(obj.leds)) {
    if (/^[0-7]$/.test(b) && isObj(v) && LEDTXT.test(String(v.led ?? ''))) {
      c.leds[b] = { mask: `0x${(1 << parseInt(b, 10)).toString(16).padStart(2, '0')}`, led: String(v.led ?? '').trim(), note: clean(v.note ?? '', 60) };
    }
  }
  c.leds_source = clean(obj.leds_source || '', 20) || null;
  c.notes = Array.isArray(obj.notes) ? obj.notes.slice(0, 10).map((x) => clean(x, 200)) : [];
  c.counts = panelCounts(c);
  const dropped = Object.keys(obj).filter((k) => !TOP.includes(k)).sort();
  if (dropped.length) c.notes.push('unknown keys dropped: ' + dropped.slice(0, 10).map((x) => clean(x, 24)).join(', '));
  return { clean: c, error: null };
}

export const ledName = (s) => { const u = String(s ?? '').trim().toUpperCase().replace(/\s+/g, ' '); return LED_SYNONYMS[u] ?? u; };

const g = (o, ...path) => { for (const p of path) { if (!isObj(o)) return null; o = o[p]; if (o === undefined) return null; } return o; };
const itemText = (it) => (isObj(it) && it.ok ? it.text : null);
const nn = (x) => (x === null || x === undefined ? null : String(x));

export function facts(r) {
  const v = r.variant || {}, dev = r.device || {}, rg = r.registers || {}, u = r.usb || {};
  const f = Object.fromEntries(REFERENCE.map(([k]) => [k, null]));
  if (u.vid && u.pid) f.usb_id = `${u.vid}:${u.pid}`;
  const si = g(v, 'model', 'sys_inf') || parseSysInf(itemText(dev.sys_inf));
  f.dst_type = si.dst_type ?? null; f.soft_version = si.soft_version ?? null; f.fpga_text = si.fpga_version ?? null;
  let d = g(rg, 'values', '0x13');
  if (d === null && f.fpga_text) { const n = parseInt(f.fpga_text, 16); d = Number.isNaN(n) ? null : n & 0xffff; }
  f.fpga_design = d === null ? null : `0x${d.toString(16).padStart(4, '0')}`;
  const files = g(v, 'fpga', 'files') || {};
  f.rbf_size = nn(g(files, '/dn.rbf', 'size')); f.rbf_md5 = g(files, '/dn.rbf', 'md5');
  f.keyprotocol_md5 = g(files, '/keyprotocol.inf', 'md5'); f.protocol_md5 = g(files, '/protocol.inf', 'md5');
  const opts = g(v, 'model', 'eeprom_options'), ok = g(v, 'model', 'eeprom_ok');
  if (ok && isObj(opts)) for (const k of EEPROM_OPTIONS) f[`eeprom_${k}`] = k in opts ? opts[k] : 'absent';
  const sysd = v.system || {};
  f.cpu_processor = g(sysd, 'cpu', 'processor'); f.cpu_hardware = g(sysd, 'cpu', 'hardware');
  f.kernel_release = g(sysd, 'kernel_info', 'release'); f.kernel_build = g(sysd, 'kernel_info', 'build');
  const cl = itemText(sysd.cmdline);
  f.cmdline = cl && cl.trim() ? clean(cl, 300) : null;
  f.mem_total_kb = nn(sysd.mem_total_kb);
  f.mtd_layout = mtdLayout(sysd.mtd_partitions || []);
  const ft = [...new Set(sysd.flash_types || [])].sort();
  f.flash_type = ft.length ? ft.join(',') : null;
  const disp = v.display || {};
  f.fb_bpp = nn(disp.bits_per_pixel); f.fb_width = nn(disp.width);
  const panel = g(v, 'panel', 'data');
  if (isObj(panel)) {
    const c = panelCounts(panel);
    f.panel_f_keys = String(c.f_keys); f.panel_knobs = String(c.knobs); f.panel_push_knobs = String(c.push_knobs); f.panel_keys = String(c.keys_learned);
    const keys = panel.keys || {};
    const gone = Object.keys(REF_KEY_CODES).filter((n) => !(n in keys)).sort();
    f.panel_missing = gone.length ? gone.join(', ') : 'none';
    const common = Object.keys(REF_KEY_CODES).filter((n) => n in keys);
    const eq = common.filter((n) => keys[n].code === REF_KEY_CODES[n]).length;
    f.panel_codes = common.length && eq === common.length ? 'all equal' : (common.length ? `${eq} of ${common.length} equal` : null);
    const leds = panel.leds || {};
    if (Object.keys(leds).length) f.panel_leds = Object.keys(REF_LEDS).map((b) => `${b}:${b in leds ? ledName(leds[b].led) : '?'}`).join(' ');
  }
  return f;
}

function ledPairs(theirs) { return Object.fromEntries(theirs.split(' ').filter(Boolean).map((p) => { const i = p.indexOf(':'); return [p.slice(0, i), p.slice(i + 1)]; })); }

export function verdict(key, ours, theirs) {
  if (ours === null || theirs === null || ours === undefined || theirs === undefined) return 'unknown';
  if (key === 'panel_leds') {
    const t = ledPairs(theirs), bits = Object.entries(REF_LEDS);
    if (bits.some(([b, n]) => t[b] !== undefined && t[b] !== '?' && t[b] !== n)) return 'differs';
    return bits.some(([b]) => t[b] === undefined || t[b] === '?') ? 'unknown' : 'same';
  }
  if (key === 'mem_total_kb') {
    const a = parseInt(ours, 10), b = parseInt(theirs, 10);
    return Number.isNaN(b) ? 'differs' : (Math.abs(b - a) <= TOL_MEM * a ? 'same' : 'differs');
  }
  return String(ours).trim() === String(theirs).trim() ? 'same' : 'differs';
}

export function compareItems(r) {
  const f = facts(r);
  return REFERENCE.map(([key, label, ours]) => ({ key, label, ours, theirs: f[key], verdict: verdict(key, ours, f[key]) }));
}

export const compareCounts = (items) => Object.fromEntries(VERDICTS.map((k) => [k, items.filter((i) => i.verdict === k).length]));

export function emptyVariant() {
  const sk = () => ({ ok: false, text: '', error: null, truncated: false, skipped: 'not collected' });
  return {
    model: { dst_type: null, soft_version: null, fpga_version_text: null, sys_inf: {}, eeprom_options: {}, eeprom_unlisted_keys: [], eeprom_withheld: 0, eeprom_ok: null, usb_product: null, skipped: null, error: null },
    fpga: { design_version: null, design_version_hex: null, known: null, files: {}, skipped: null, error: null },
    system: { kernel: sk(), kernel_info: { release: null, build: null }, cmdline: sk(), cpuinfo: sk(), cpu: {}, meminfo: sk(), mem_total_kb: null, mtd: sk(), mtd_partitions: [],
      flash_types_item: sk(), flash_types: [], partitions: sk(), mounts: sk(), modules: sk(), skipped: null, error: null },
    timing: { acquire_ms: [], acquire_median_ms: null, record_rate_hz: null, echo_ms: null, usb_speed: null, usb_bulk_kib_s: null, device: {}, skipped: null, error: null },
    display: { bits_per_pixel: null, virtual_size: null, width: null, height: null, stride: null, name: null, modes: sk(), skipped: null, error: null },
    panel: { supplied: false, data: null, skipped: 'no panel.json given (python3 tools/learn_panel.py, then load it here)', error: null },
    led_lab: { supplied: false, source: null, bits: {} },
    compare: { reference: 'own DSO5072P, see docs/device_differences.md', items: [], counts: { same: 0, differs: 0, unknown: 0 } },
    skipped: null, error: null,
  };
}

/** Attach a loaded panel.json object to a report body's variant (before redaction). */
export function attachPanel(variant, panel) {
  if (panel === null || panel === undefined) return;
  const { clean: c, error } = sanitizePanel(panel);
  if (!c) { Object.assign(variant.panel, { supplied: false, skipped: null, error: `panel.json not used: ${error}` }); return; }
  Object.assign(variant.panel, { supplied: true, data: c, skipped: null, error: null });
  if (Object.keys(c.leds).length) {
    variant.led_lab = { supplied: true, source: c.leds_source || 'unknown', bits: Object.fromEntries(Object.entries(c.leds).sort(([a], [b]) => a.localeCompare(b)).map(([b, x]) => [b, x.led])) };
  }
}
