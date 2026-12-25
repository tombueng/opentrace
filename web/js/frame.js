// Frame format of the Hantek / otd USB link (pure functions, no browser APIs).
//   [head][len_lo][len_hi][cmd][payload ...][sum8 of everything before]
//   head 0x53 = normal, 0x43 = debug / otd link; len = 1 + payload + 1; reply cmd = cmd | 0x80.

export const HEAD_NORMAL = 0x53;
export const HEAD_DEBUG = 0x43;
export const CMD_KICK = 0x7f;

export function checksum(bytes, end = bytes.length) {
  let s = 0;
  for (let i = 0; i < end; i++) s = (s + bytes[i]) & 0xff;
  return s;
}

export function buildFrame(head, cmd, payload = new Uint8Array(0)) {
  const p = payload instanceof Uint8Array ? payload : Uint8Array.from(payload);
  const len = 1 + p.length + 1;
  if (len > 0xffff) throw new RangeError('payload too long');
  const out = new Uint8Array(len + 3);
  out[0] = head;
  out[1] = len & 0xff;
  out[2] = len >> 8;
  out[3] = cmd;
  out.set(p, 4);
  out[out.length - 1] = checksum(out, out.length - 1);
  return out;
}

/** The kick frame otd needs after every command: an unknown command 0x7f, empty. */
export function buildKick(head) {
  return buildFrame(head, CMD_KICK);
}

/** Incremental parser. push() returns the complete frames found so far. */
export class FrameParser {
  constructor() { this.buf = new Uint8Array(0); }

  reset() { this.buf = new Uint8Array(0); }

  push(chunk) {
    if (chunk && chunk.length) {
      const n = new Uint8Array(this.buf.length + chunk.length);
      n.set(this.buf, 0);
      n.set(chunk, this.buf.length);
      this.buf = n;
    }
    const frames = [];
    let pos = 0;
    const b = this.buf;
    while (b.length - pos >= 4) {
      if (b[pos] !== HEAD_NORMAL && b[pos] !== HEAD_DEBUG) { pos++; continue; }
      const len = b[pos + 1] | (b[pos + 2] << 8);
      if (len < 2) { pos++; continue; }
      const total = len + 3;
      if (b.length - pos < total) break;
      const frame = b.subarray(pos, pos + total);
      frames.push({
        head: frame[0],
        cmd: frame[3],
        payload: frame.slice(4, total - 1),
        checksumOk: frame[total - 1] === checksum(frame, total - 1),
      });
      pos += total;
    }
    this.buf = b.slice(pos);
    return frames;
  }
}
