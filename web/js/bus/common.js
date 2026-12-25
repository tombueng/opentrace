// Shared types of the bus decoders. A decoder returns a Result:
//   {protocol, variant, confidence, reasons[], notes[], partial, source ('ch1' | 'ch2' | 'pair'), params{}, packets[], bits[], text}
// Packet: {kind, s, e, summary, fields[], bytes[], ok, errors[], addr?, id?, dir?} with times in samples (float, from the record start).
// Field:  {kind, name, s, e, value, text, err?, warn?} - one cell of the timeline.
// Bit:    {s, e, v, kind} - one bit cell (kind: 'start' 'data' 'stop' 'parity' 'stuff' 'ack' 'nack' 'sync' ...).

export const hex2 = (v) => v.toString(16).toUpperCase().padStart(2, '0');
export const hexN = (v, n) => v.toString(16).toUpperCase().padStart(n, '0');
export const asc = (b) => (b >= 32 && b < 127 ? String.fromCharCode(b) : '.');
export const popcount = (v) => { let c = 0; for (; v; v >>>= 1) c += v & 1; return c; };

export function field(kind, name, s, e, value, text, extra = {}) { return { kind, name, s, e, value, text: text ?? String(value), ...extra }; }
export function bit(s, e, v, kind = 'data') { return { s, e, v, kind }; }

export function makeResult(protocol, confidence, reasons = [], extra = {}) {
  return { protocol, variant: '', confidence, reasons, notes: [], partial: false, source: 'ch1', params: {}, packets: [], bits: [], text: '', ...extra };
}

/** Packet with the errors collected from its fields. */
export function makePacket(kind, fields, extra = {}) {
  const errors = [...(extra.errors || [])];
  for (const f of fields) if (f.err) errors.push(f.err);
  const s = extra.s ?? fields[0].s, e = extra.e ?? fields[fields.length - 1].e;
  return { kind, s, e, summary: '', bytes: [], ok: errors.length === 0, ...extra, fields, errors };
}

export function packetText(p) {
  return `${p.summary} ${p.fields.map((f) => `${f.name} ${f.text}`).join(' ')} ${p.errors.join(' ')}`.toLowerCase();
}
