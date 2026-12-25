// Report format opentrace-diag/1 (docs/diag_report.md): assemble, redact, validate.

import { redactReport } from './redact.js';
import { WEB_VERSION } from './diag.js';
import { attachPanel, compareItems, compareCounts } from './variant.js';

export const SCHEMA = 'opentrace-diag/1';
export const TOP_KEYS = ['schema', 'tool', 'created', 'mode', 'host', 'usb', 'link', 'device', 'registers', 'selftest', 'privacy', 'notes', 'variant'];

const isoNoMs = (d) => d.toISOString().replace(/\.\d+Z$/, 'Z');

/** body = result of collect(); extra = { sim, connected, userNotes[], extraWords[] }. Returns the finished, redacted report. */
export function assembleReport(body, extra = {}) {
  const notes = [...body.notes];
  for (const n of extra.userNotes || []) if (n && n.trim()) notes.push(n.trim());
  const report = {
    schema: SCHEMA,
    tool: { name: 'opentrace-web', version: WEB_VERSION, kind: 'web' },
    created: isoNoMs(extra.now || new Date()),
    mode: { sim: !!extra.sim, device: !!extra.connected && !extra.sim, no_device: !extra.connected && !extra.sim },
    host: body.host,
    usb: body.usb,
    link: body.link,
    device: body.device,
    registers: body.registers,
    selftest: body.selftest,
    privacy: null,
    notes,
    variant: body.variant,
  };
  attachPanel(report.variant, extra.panel);
  const literals = { serial: [...(body.literals.serial || [])], hostname: [...(body.literals.hostname || []), ...(extra.extraWords || [])] };
  const out = redactReport(report, literals);
  const items = compareItems(out);                // after redaction, so that the list says exactly what the file says
  out.variant.compare = { reference: out.variant.compare.reference, items, counts: compareCounts(items) };
  return out;
}

/** Light structural check for a loaded file. Returns { ok, problems[] }; unknown keys are fine. */
export function validateReport(r) {
  const problems = [];
  if (!r || typeof r !== 'object') return { ok: false, problems: ['not a JSON object'] };
  if (typeof r.schema !== 'string' || !r.schema.startsWith('opentrace-diag/')) problems.push('schema is not opentrace-diag/<n>');
  else if (r.schema !== SCHEMA) problems.push(`schema ${r.schema}: newer than this viewer (${SCHEMA}); unknown parts may be missing`);
  for (const k of TOP_KEYS) if (!(k in r)) problems.push(`missing key: ${k}`);
  return { ok: problems.length === 0, problems };
}
