// WebUSB transport for the Hantek DSO5072P (049f:505a) running otd / ownd.
// Works with the real navigator.usb device object and with the simulated device of sim.js (same API).

import { FrameParser, buildFrame, buildKick } from './frame.js';

export const USB_FILTER = { vendorId: 0x049f, productId: 0x505a };

export class LinkError extends Error {
  constructor(message, kind, cause) { super(message); this.name = 'LinkError'; this.kind = kind; this.cause = cause; }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export class UsbLink {
  /**
   * opts: kick (default true: send a 0x7f frame after every command, needed by otd),
   *       gapMs (minimum distance between commands, 100), retries (attempts, 4), timeoutMs (reply wait, 2000),
   *       onLog(fn) for a frame trace.
   */
  constructor(device, opts = {}) {
    this.device = device;
    this.kick = opts.kick ?? true;
    this.gapMs = opts.gapMs ?? 100;
    this.attempts = opts.retries ?? 4;
    this.timeoutMs = opts.timeoutMs ?? 2000;
    this.onLog = opts.onLog ?? null;
    this.parser = new FrameParser();
    this.pending = null;       // an outstanding transferIn promise (cannot be cancelled, so it is kept)
    this.epIn = 1; this.epOut = 2; this.iface = 0;
    this.lastIo = 0;
    this.queue = Promise.resolve();
    this.stats = { requests: 0, retries: 0, skippedFrames: 0, badChecksums: 0 };
    this.interfaces = [];
  }

  log(...a) { if (this.onLog) this.onLog(a.join(' ')); }

  async open() {
    const d = this.device;
    if (!d.opened) await this._wrap(() => d.open(), 'open');
    if (d.configuration === null || d.configuration === undefined) await this._wrap(() => d.selectConfiguration(1), 'configure');
    this.interfaces = describeInterfaces(d);
    const pick = this.interfaces.find((i) => i.epIn !== null && i.epOut !== null);
    if (pick) { this.iface = pick.number; this.epIn = pick.epIn; this.epOut = pick.epOut; }
    await this._wrap(() => d.claimInterface(this.iface), 'claim');
    await this.flush();
  }

  async close() {
    try { if (this.device.opened) { await this.device.releaseInterface(this.iface); await this.device.close(); } } catch (_) { /* ignore */ }
  }

  async _wrap(fn, step) {
    try { return await fn(); } catch (e) { throw new LinkError(`${step}: ${e && e.message ? e.message : e}`, step, e); }
  }

  /** Read one chunk; null after timeoutMs. The transfer is kept for the next call if it did not finish. */
  async _readChunk(timeoutMs) {
    if (!this.pending) {
      this.pending = this.device.transferIn(this.epIn, 65536).then(
        (r) => ({ r }), (e) => ({ e }));
    }
    let timer;
    const timeout = new Promise((res) => { timer = setTimeout(() => res(null), timeoutMs); });
    const got = await Promise.race([this.pending, timeout]);
    clearTimeout(timer);
    if (got === null) return null;
    this.pending = null;
    if (got.e) throw new LinkError(`read: ${got.e.message || got.e}`, 'read', got.e);
    const r = got.r;
    if (r.status && r.status !== 'ok') {
      if (r.status === 'stall') { try { await this.device.clearHalt('in', this.epIn); } catch (_) { /* ignore */ } }
      throw new LinkError(`read: transfer status ${r.status}`, 'read');
    }
    return new Uint8Array(r.data.buffer, r.data.byteOffset, r.data.byteLength);
  }

  async flush() {
    this.parser.reset();
    for (let i = 0; i < 20; i++) {
      const c = await this._readChunk(i === 0 ? 150 : 60);
      if (c === null) break;
    }
  }

  async _write(bytes) {
    const r = await this._wrap(() => this.device.transferOut(this.epOut, bytes), 'write');
    if (r && r.status && r.status !== 'ok') throw new LinkError(`write: transfer status ${r.status}`, 'write');
  }

  async _pace() {
    const wait = this.lastIo + this.gapMs - performance.now();
    if (wait > 0) await sleep(wait + (this.gapMs ? 2 : 0));   // timers fire a little early or late: a 2 ms margin keeps the distance above the device's limit
  }

  /** Send one command and return its reply payload (Uint8Array). Serialized; retries on timeout / bad frames. */
  request(head, cmd, payload = new Uint8Array(0), opts = {}) {
    const run = () => this._request(head, cmd, payload, opts);
    const p = this.queue.then(run, run);
    this.queue = p.catch(() => {});
    return p;
  }

  async _request(head, cmd, payload, opts) {
    const timeoutMs = opts.timeoutMs ?? this.timeoutMs;
    const frame = buildFrame(head, cmd, payload);
    const want = (opts.replyCmd ?? cmd) | 0x80;      // an AUTH frame (0x52, js/pairing.js) is answered with the reply of the request inside it
    let last = null;
    this.stats.requests++;
    const attempts = opts.attempts ?? this.attempts, kick = opts.kick ?? this.kick;
    for (let attempt = 0; attempt < attempts; attempt++) {
      if (attempt) { this.stats.retries++; await this.flush(); }
      try {
        await this._pace();
        this.log(`-> head ${head.toString(16)} cmd ${cmd.toString(16)} ${payload.length} B`);
        await this._write(frame);
        if (kick) await this._write(buildKick(head));
        this.lastIo = performance.now();
        const deadline = performance.now() + timeoutMs;
        for (;;) {
          const left = deadline - performance.now();
          if (left <= 0) throw new LinkError(`no reply to 0x${cmd.toString(16)} within ${timeoutMs} ms`, 'timeout');
          const chunk = await this._readChunk(left);
          if (chunk === null) continue;
          for (const f of this.parser.push(chunk)) {
            if (!f.checksumOk) { this.stats.badChecksums++; this.stats.skippedFrames++; continue; }
            if (f.head !== head || f.cmd !== want) { this.stats.skippedFrames++; continue; }
            this.lastIo = performance.now();
            this.log(`<- cmd ${f.cmd.toString(16)} ${f.payload.length} B`);
            return f.payload;
          }
        }
      } catch (e) {
        last = e;
        if (!(e instanceof LinkError) || e.kind === 'claim') throw e;
        this.log(`!! attempt ${attempt + 1}: ${e.message}`);
      }
    }
    throw last instanceof LinkError ? last : new LinkError(String(last), 'timeout');
  }
}

/** Interfaces / alternates / endpoints of the active configuration, as plain data. */
export function describeInterfaces(device) {
  const out = [];
  const cfg = device.configuration;
  if (!cfg) return out;
  for (const itf of cfg.interfaces) {
    const alt = itf.alternates[0];
    if (!alt) continue;
    let epIn = null, epOut = null;
    const eps = [];
    for (const e of alt.endpoints) {
      eps.push({ number: e.endpointNumber, direction: e.direction, type: e.type, packetSize: e.packetSize });
      if (e.type === 'bulk' && e.direction === 'in' && epIn === null) epIn = e.endpointNumber;
      if (e.type === 'bulk' && e.direction === 'out' && epOut === null) epOut = e.endpointNumber;
    }
    out.push({ number: itf.interfaceNumber, claimed: !!itf.claimed, classCode: alt.interfaceClass, subclass: alt.interfaceSubclass, protocol: alt.interfaceProtocol, epIn, epOut, endpoints: eps });
  }
  return out;
}

/** Descriptor facts of a USBDevice (for the report). The serial number is passed through; redact.js removes it. */
export function describeDevice(device) {
  return {
    vendorId: device.vendorId, productId: device.productId,
    usbVersion: `${device.usbVersionMajor}.${device.usbVersionMinor}`,
    deviceVersion: `${device.deviceVersionMajor}.${device.deviceVersionMinor}`,
    deviceClass: device.deviceClass, manufacturerName: device.manufacturerName ?? null,
    productName: device.productName ?? null, serialNumber: device.serialNumber ?? null,
    interfaces: describeInterfaces(device),
  };
}

export const webUsbAvailable = () => typeof navigator !== 'undefined' && !!navigator.usb;

export async function requestDevice() {
  return navigator.usb.requestDevice({ filters: [USB_FILTER] });
}

export async function knownDevices() {
  return (await navigator.usb.getDevices()).filter((d) => d.vendorId === USB_FILTER.vendorId && d.productId === USB_FILTER.productId);
}
