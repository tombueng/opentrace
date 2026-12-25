// Helper for tools/tests/test_diag_variant.py (parity of the browser app and the Python tool).
//   node dump_variant.mjs reference            -> reference values
//   node dump_variant.mjs compare REPORT.json  -> compareItems(report)
//   node dump_variant.mjs sanitize PANEL.json  -> sanitizePanel(panel)
//   node dump_variant.mjs parse TEXTFILE KIND  -> parser output (sysinf | eeprom | cpuinfo | version | mtd | md5 | ls)
//   node dump_variant.mjs report [PANEL.json]  -> a report of the built-in simulated scope (device path, not sim mode)
import { readFileSync } from 'node:fs';
import * as V from '../js/variant.js';
import { SimUsbDevice } from '../js/sim.js';
import { UsbLink } from '../js/usb.js';
import { Scope } from '../js/protocol.js';
import { collect } from '../js/diag.js';
import { assembleReport } from '../js/report.js';

const [mode, a, b] = process.argv.slice(2);
const out = (o) => process.stdout.write(JSON.stringify(o));
if (mode === 'reference') {
  out({ reference: Object.fromEntries(V.REFERENCE.map(([k, l, o]) => [k, [l, o]])), key_codes: V.REF_KEY_CODES, leds: V.REF_LEDS, options: V.EEPROM_OPTIONS, files: V.FILES_HASHED });
} else if (mode === 'compare') {
  const items = V.compareItems(JSON.parse(readFileSync(a, 'utf8')));
  out({ items, counts: V.compareCounts(items) });
} else if (mode === 'sanitize') {
  out(V.sanitizePanel(JSON.parse(readFileSync(a, 'utf8'))));
} else if (mode === 'parse') {
  const t = readFileSync(a, 'utf8');
  const k = { sysinf: V.parseSysInf, eeprom: V.parseEeprom, cpuinfo: V.parseCpuinfo, version: V.parseProcVersion, mtd: V.parseMtd, md5: V.parseMd5Lines, ls: V.parseLsFiles }[b];
  out(k(t));
} else if (mode === 'report') {
  const dev = new SimUsbDevice({ gapMs: 0, replyDelayMs: 1 });
  const link = new UsbLink(dev, { gapMs: 0, timeoutMs: 1500 });
  await link.open();
  const body = await collect({ scope: new Scope(link), link, device: dev, sim: false, env: { ua: 'Chrome/130', webusb: true, secure: true } });
  out(assembleReport(body, { connected: true, panel: a ? JSON.parse(readFileSync(a, 'utf8')) : null }));
} else { process.stderr.write('unknown mode\n'); process.exit(2); }
