// Web Audio glue of the Audio widget (browser only). The graph: voice (fade) -> master gain (volume, mute, fades) -> compressor used as a second limiter -> analyser -> speakers.
// Safety: the AudioContext is created only inside start(), which the widget calls from a click. The master gain starts at 0 and only ever moves with a time constant
// (setTargetAtTime), so that no step reaches the speakers: start, stop, mute and volume changes are all faded. The buffers are limited to 0.9 by audio_dsp.js.
import { volumeToGain } from './audio_dsp.js';

const FADE_TC = 0.04;       // s, time constant of a gain change downwards (about 150 ms to settle)
const RISE_TC = 0.25;       // s, time constant of a big rise (about 1 s to settle)

export class AudioPlayer {
  constructor() {
    this.ctx = null; this.master = null; this.analyser = null; this.voice = null; this.src = null;
    this.volume = 0.12; this.muted = false; this.playing = false; this.t0 = 0; this.duration = 0; this.loop = true; this.buf = null; this.timer = null;
    this._td = null;
  }
  static get supported() { return typeof window !== 'undefined' && !!(window.AudioContext || window.webkitAudioContext); }
  get state() { return this.ctx ? this.ctx.state : 'closed'; }
  get sampleRate() { return this.ctx ? this.ctx.sampleRate : 48000; }
  get target() { return this.muted ? 0 : volumeToGain(this.volume); }

  /** Creates the context (first call) and starts the output with a fade in. Resolves to the context state. */
  async start() {
    if (!AudioPlayer.supported) throw new Error('Web Audio is not available in this browser');
    if (!this.ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      this.ctx = new AC({ latencyHint: 'interactive' });
      this.master = this.ctx.createGain(); this.master.gain.value = 0;
      const comp = this.ctx.createDynamicsCompressor();
      comp.threshold.value = -6; comp.knee.value = 3; comp.ratio.value = 20; comp.attack.value = 0.002; comp.release.value = 0.1;
      this.analyser = this.ctx.createAnalyser(); this.analyser.fftSize = 2048;
      this.master.connect(comp); comp.connect(this.analyser); this.analyser.connect(this.ctx.destination);
      this._td = new Float32Array(this.analyser.fftSize);
    }
    await this.ctx.resume();
    this.playing = true;
    this._ramp();
    return this.ctx.state;
  }
  /** Moves the master gain to its target with a time constant: 40 ms down, 250 ms up when the target is more than twice the current gain (a big rise never arrives as a step). */
  _ramp() {
    if (!this.master) return;
    const t = this.playing ? this.target : 0, cur = this.master.gain.value, tc = t > 2 * cur + 0.01 ? RISE_TC : FADE_TC;
    this.master.gain.cancelScheduledValues(this.ctx.currentTime);
    this.master.gain.setValueAtTime(cur, this.ctx.currentTime);
    this.master.gain.setTargetAtTime(t, this.ctx.currentTime, tc);
  }
  setVolume(v) { this.volume = Math.max(0, Math.min(1, v)); this._ramp(); }
  setMute(m) { this.muted = !!m; this._ramp(); }
  /** Fade out, then stop the sources and suspend the context (no CPU, no sound card activity). */
  stop() {
    if (!this.ctx) return;
    this.playing = false; this._ramp();
    const old = this.src; this.src = null;
    setTimeout(() => { if (old) this._retire(old, 0.05); if (!this.playing && this.ctx) this.ctx.suspend().catch(() => {}); }, 300);
  }
  _retire(s, tc = 0.03) { try { s.g.gain.setTargetAtTime(0, this.ctx.currentTime, tc); s.node.stop(this.ctx.currentTime + 8 * tc + 0.02); } catch (_) { /* already stopped */ } }

  _make(left, right, rate, loop) {
    const n = left.length;
    if (n < 2) return null;
    const buf = this.ctx.createBuffer(2, n, rate), L = Float32Array.from(left), R = Float32Array.from(right || left);
    buf.copyToChannel(L, 0); buf.copyToChannel(R, 1);
    const node = this.ctx.createBufferSource(), g = this.ctx.createGain();
    node.buffer = buf; node.loop = loop; g.gain.value = 0; node.connect(g); g.connect(this.master);
    return { node, g, dur: n / rate };
  }
  /** Plays the buffer in a loop (rate = sample rate of the arrays, the context rate); the previous sound is crossfaded out. */
  setLoop(left, right, rate) {
    if (!this.ctx) return;
    const s = this._make(left, right, rate, true);
    if (!s) return;
    const old = this.src, now = this.ctx.currentTime;
    s.node.start(now + 0.005); s.g.gain.setTargetAtTime(1, now, 0.012);
    if (old) this._retire(old, 0.012);
    this.src = s; this.t0 = now + 0.005; this.duration = s.dur; this.loop = true;
  }
  /** Plays the buffer once (the live mode: every record is played when it arrives, the dead time between records stays silent). */
  playOnce(left, right, rate) {
    if (!this.ctx) return;
    const s = this._make(left, right, rate, false);
    if (!s) return;
    const old = this.src, now = this.ctx.currentTime;
    s.node.start(now + 0.005); s.g.gain.setTargetAtTime(1, now, 0.004);
    if (old) this._retire(old, 0.008);
    this.src = s; this.t0 = now + 0.005; this.duration = s.dur; this.loop = false;
  }
  /** Position in the playing buffer (0 .. 1) or null. */
  get position() {
    if (!this.ctx || !this.src || !this.playing || !this.duration) return null;
    const t = this.ctx.currentTime - this.t0;
    return t < 0 ? 0 : this.loop ? (t % this.duration) / this.duration : Math.min(1, t / this.duration);
  }
  /** Level of the output (after the master gain): {peak, rms} linear, or null. */
  meter() {
    if (!this.analyser || !this.playing) return null;
    this.analyser.getFloatTimeDomainData(this._td);
    let pk = 0, s = 0;
    for (let i = 0; i < this._td.length; i++) { const a = Math.abs(this._td[i]); if (a > pk) pk = a; s += a * a; }
    return { peak: pk, rms: Math.sqrt(s / this._td.length) };
  }
  destroy() { try { if (this.src) this.src.node.stop(); } catch (_) { /* */ } if (this.ctx) this.ctx.close().catch(() => {}); this.ctx = null; this.playing = false; }
}
