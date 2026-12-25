// Audio: plays records through the sound card (Web Audio, started by a click). Sources: the last record in a loop, records chained with crossfades,
// every record once as it arrives (with the dead time between records), the Demodulator output, bus data as tones. Modes: direct (chosen playback
// rate) and bat mode (time expansion or heterodyne). Not a continuous stream.
import { el, select, toggle, button, onResize, prepCanvas, themeColors } from '../ui.js';
import { formatSI, formatFreqSI } from '../frames.js';
import { parseSi } from '../analysis/histsearch.js';
import { decodeFrame } from '../bus/detect.js';
import { downloadData } from '../export.js';
import { prepareAudio, chainRecords, loopable, limiter, fadeEnds, tonesOfValues, levelStats, wavFromFloat, volumeToGain, DEFAULT_VOLUME, AUDIO_LIMIT } from '../media/audio_dsp.js';
import { AudioPlayer } from '../media/audio_player.js';
import { shotLayout } from '../media/shots.js';
import { injectMediaCss, drawPlot, urlOverrides } from '../media/mediaui.js';

const DEFAULTS = { src: 'last', mode: 'direct', rate: 0, speed: 1, expand: 8, lo: '40k', cut: '8k', mix: 'stereo', chainN: 10, vol: DEFAULT_VOLUME, muted: false };
const SOURCES = [['last', 'Last record, looped'], ['chain', 'Recorded records, chained'], ['live', 'Live: each record once'], ['demod', 'Demodulator output'], ['bus', 'Bus data as tones']];
const dbOf = (v) => (v > 1e-9 ? 20 * Math.log10(v) : -Infinity);
const dbText = (v) => (Number.isFinite(v) ? `${v.toFixed(1)} dBFS` : '-inf dBFS');

export const audioWidget = {
  label: 'Audio', units: { w: 12, h: 8 }, minW: 400, minH: 300,
  create(ctx) {
    injectMediaCss(); shotLayout(ctx);
    const hub = ctx.hub, S = ctx.state; for (const [k, v] of Object.entries(DEFAULTS)) if (S[k] === undefined) S[k] = v;
    urlOverrides(S, DEFAULTS, 'a');
    S.vol = Math.max(0, Math.min(1, +S.vol || 0)); S.muted = !!S.muted;
    const player = new AudioPlayer(); player.volume = S.vol; player.muted = S.muted;
    let out = null, info = '', msg = '', timer = null, lastBuild = 0, pending = null, seenRecord = null;
    const canvas = el('canvas', { attrs: { 'aria-label': 'Audio buffer waveform' } }), meterBar = el('i'), peakMark = el('u'), meter = el('div', { class: 'm-meter', attrs: { 'aria-label': 'Output level' } }, meterBar, peakMark);
    const meterText = el('span', { class: 'muted', textContent: '' }), infoEl = el('div', { class: 'm-row' }), msgEl = el('span', { class: 'muted', attrs: { role: 'status' } });
    const startBtn = button('Start audio', () => toggleRun(), { class: 'primary', title: 'Start or stop the sound (needs a click: the browser does not allow sound before)' });
    const muteTog = toggle('Mute', S.muted, (v) => { S.muted = v; player.setMute(v); ctx.changed(); }, { class: 'tog warn', title: 'Fade the sound out, keep playing silently' });
    const volIn = el('input', { type: 'range', class: 'rng', min: '0', max: '100', step: '1', value: String(Math.round(S.vol * 100)), attrs: { 'aria-label': 'Volume' } });
    const volText = el('span', { class: 'muted' });
    const setVolText = () => { volText.textContent = `${Math.round(S.vol * 100)} %  (${S.vol > 0 ? (40 * Math.log10(S.vol)).toFixed(0) : '-inf'} dB)`; };
    volIn.addEventListener('input', () => { S.vol = +volIn.value / 100; player.setVolume(S.vol); setVolText(); ctx.changed(); });
    setVolText();
    const loIn = el('input', { type: 'text', class: 'm-num', value: S.lo, title: 'Heterodyne: frequency of the local oscillator in Hz (a tone at f is heard at |f - LO|)', attrs: { 'aria-label': 'Local oscillator frequency' } });
    const cutIn = el('input', { type: 'text', class: 'm-num', value: S.cut, title: 'Heterodyne: low pass after mixing in Hz (the highest tone you will hear)', attrs: { 'aria-label': 'Heterodyne low pass' } });
    loIn.addEventListener('change', () => { S.lo = loIn.value; ctx.changed(); rebuild(true); }); cutIn.addEventListener('change', () => { S.cut = cutIn.value; ctx.changed(); rebuild(true); });
    const modeSel = select([['direct', 'Direct'], ['expand', 'Bat: time expansion'], ['hetero', 'Bat: heterodyne']], S.mode, (v) => { S.mode = v; ctx.changed(); showParams(); rebuild(true); }, { title: 'Direct: the samples are played at the chosen rate. Bat mode: shifts frequencies that are too high into the audible range' });
    const rateSel = select([[0, 'record rate (true pitch)'], [8000, '8 kHz'], [22050, '22.05 kHz'], [44100, '44.1 kHz'], [48000, '48 kHz']], S.rate, (v) => { S.rate = +v; ctx.changed(); rebuild(true); }, { title: 'Direct mode: the sample rate the samples are played at. "record rate" keeps every frequency as it is (audible only if the signal is in the audio range)' });
    const expSel = select([2, 4, 8, 10, 16, 32, 64].map((v) => [v, `÷${v} slower`]), S.expand, (v) => { S.expand = +v; ctx.changed(); rebuild(true); }, { title: 'Time expansion: played N times slower, the pitch drops by N (an ultrasonic tone of 40 kHz at ÷10 is heard at 4 kHz)' });
    const speedSel = select([0.25, 0.5, 1, 2, 4].map((v) => [v, `speed ${v}×`]), S.speed, (v) => { S.speed = +v; ctx.changed(); rebuild(true); }, { title: 'Playback speed (like a tape: faster is higher)' });
    const mixSel = select([['stereo', 'CH1 left, CH2 right'], ['swap', 'CH2 left, CH1 right'], ['ch1', 'CH1 on both'], ['ch2', 'CH2 on both'], ['mono', 'CH1 + CH2 mixed']], S.mix, (v) => { S.mix = v; ctx.changed(); rebuild(true); }, { title: 'Which scope channel goes to which ear' });
    const chainSel = select([5, 10, 20, 50].map((v) => [v, `${v} records`]), S.chainN, (v) => { S.chainN = +v; ctx.changed(); rebuild(true); }, { title: 'How many of the latest stored records are chained (crossfade at every seam)' });
    const srcSel = select(SOURCES, S.src, (v) => { S.src = v; ctx.changed(); showParams(); rebuild(true); }, { title: 'What is played' });
    const paramSpans = { direct: [rateSel], expand: [expSel], hetero: [el('label', {}, 'LO', loIn), el('label', {}, 'LP', cutIn)] };
    const paramBox = el('span', { class: 'bar-group', style: { display: 'inline-flex', gap: '.3rem', alignItems: 'center' } });
    function showParams() { paramBox.replaceChildren(...(paramSpans[S.mode] || []), ...(S.src === 'chain' ? [chainSel] : [])); }
    showParams();
    const note = el('details', { class: 'm-note' }, el('summary', {}, el('b', { textContent: 'Records, not a stream. ' }), 'Dead time between records: loops and chains are hidden seams; click for details.'),
      'Each record is 4064 samples (a few ms to seconds, depending on the time base) and the scope needs about 2 ms to read it out; at best 130 to 200 records a second. A loop or a chain of records is played in sequence, and every seam is hidden by a crossfade, but it is NOT the continuous signal. "Live" plays each record once as it arrives: the dead time between the records is silent, so a live AM station is chopped up and FM is not usable. Gapless audio needs a streaming acquisition (FPGA design, later). Safety: the volume starts low, every change of the volume is faded, a limiter keeps every sample below 0.9, and the sound starts only after your click.');
    const root = el('div', { class: 'media-widget audio-widget' },
      el('div', { class: 'wtools' }, startBtn, muteTog, el('label', {}, 'volume', volIn), volText, srcSel, modeSel, paramBox, speedSel, mixSel,
        button('Save WAV', () => saveWav(), { title: 'Save the buffer that is played (after normalisation and limiter, without the volume) as a 16 bit WAV file' })),
      el('div', { class: 'm-body' }, el('div', { class: 'm-stage' }, canvas), el('div', { class: 'm-row' }, meter, meterText), infoEl, el('div', { class: 'm-row' }, msgEl), note));

    const rate = () => (player.ctx ? player.sampleRate : 48000);
    const chOn = (f, k) => f.ch[k].on !== false;
    const asF64 = (c) => Float64Array.from(c);
    function loopFix(L, R, r) {
      const c = Math.max(8, Math.min(Math.round(0.02 * r), Math.floor(L.length * 0.2)));
      return { left: limiter(loopable(L, c)), right: limiter(loopable(R, c)) };
    }
    function build() {
      const r = rate(), mixOpt = S.mix, base = { mode: S.mode, playRate: S.rate, speed: S.speed, expand: S.expand, lo: parseSi(S.lo) || 40000, cut: parseSi(S.cut) || 8000, mix: mixOpt };
      let a = null, b = null, fs = 0, tag = '', loop = true, record = null;
      if (S.src === 'last' || S.src === 'live') {
        const f = hub.frame; if (!f) return null;
        a = asF64(f.ch[0].counts); b = chOn(f, 1) ? asF64(f.ch[1].counts) : null; fs = 1 / f.dt; record = { n: a.length, dt: f.dt }; tag = S.src === 'live' ? 'latest record, played once' : 'last record, looped'; loop = S.src === 'last';
      } else if (S.src === 'chain') {
        const fr = hub.history.frames().slice(-S.chainN); if (!fr.length) return null;
        const dt = fr[fr.length - 1].dt, same = fr.filter((f) => Math.abs(f.dt - dt) < dt * 1e-6), c = Math.round(0.05 * same[0].n);
        a = chainRecords(same.map((f) => asF64(f.ch[0].counts)), c); b = chainRecords(same.map((f) => (chOn(f, 1) ? asF64(f.ch[1].counts) : new Float64Array(f.n))), c);
        fs = 1 / dt; record = { n: same[0].n, dt, count: same.length }; tag = `${same.length} records chained`;
      } else if (S.src === 'demod') {
        const d = hub.demodOut; if (!d) return { empty: 'Waiting for the Demodulator widget: switch on "To Audio" there.' };
        a = d.data; b = null; fs = d.fs; base.mix = 'ch1'; tag = d.label; record = { n: d.data.length, dt: 1 / d.fs };
      } else if (S.src === 'bus') {
        const f = hub.frame; if (!f) return null;
        let vals = [];
        try { const best = decodeFrame(f).best; if (best) for (const p of best.packets) { if (p.kind === 'can') vals.push((p.id >> 3) & 255, ...p.bytes); else vals.push(...p.bytes); } } catch (_) { vals = []; }
        if (!vals.length) return { empty: 'No bus data found in the last record (the decoder needs a UART, CAN, I2C, SPI ... signal).' };
        vals = vals.slice(0, 48);
        const t = tonesOfValues(vals, { rate: r }), o = limiter(fadeEnds(t, Math.round(0.005 * r), Math.round(0.005 * r)));
        const lr = loopFix(o, o, r);
        return { left: lr.left, right: lr.right, rate: r, loop: true, tag: `${vals.length} bus bytes as tones (pitch = value)`, pitch: null, seconds: lr.left.length / r, record: null };
      }
      const p = prepareAudio({ a, b }, fs, r, { ...base, fadeMs: loop ? 0 : 5 });
      let L = p.left, R = p.right;
      if (loop) { const lr = loopFix(L, R, r); L = lr.left; R = lr.right; }
      return { left: L, right: R, rate: r, loop, tag, pitch: p.pitchFactor, seconds: L.length / r, record, fs, hetero: S.mode === 'hetero' };
    }

    function describe() {
      if (!out) { info = ''; return; }
      if (out.empty) { info = out.empty; return; }
      const parts = [out.tag, `${(out.seconds * 1000).toFixed(out.seconds < 1 ? 0 : 0)} ms of sound`];
      if (out.pitch !== null && out.pitch !== undefined) parts.push(out.pitch === 1 ? 'true pitch' : `heard at ${out.pitch >= 1 ? `${+out.pitch.toPrecision(3)}×` : `1/${+(1 / out.pitch).toPrecision(3)}`} the real frequency`);
      else if (out.hetero) parts.push(`heterodyne: a tone at f is heard at |f - ${S.lo}|`);
      if (out.record) {
        const dur = out.record.n * out.record.dt, iv = hub.live ? hub.intervalMs : null;
        parts.push(`record ${formatSI(dur, 's', 3)} at ${formatSI(1 / out.record.dt, 'Hz', 3)}`);
        if (iv) parts.push(`live: ${(Math.min(1, dur / (iv / 1000)) * 100).toFixed(dur / (iv / 1000) < 0.1 ? 1 : 0)} % of the time captured at ${iv >= 1000 ? `${iv / 1000} s` : `${iv} ms`} spacing`);
      }
      info = parts.join('  ·  ');
    }
    function paintInfo() {
      infoEl.replaceChildren(el('span', { class: 'muted', textContent: info || 'No data yet: take a record (Capture, Live or the simulator).' }));
      msgEl.textContent = msg;
      if (out && out.left) { const a = levelStats(out.left), b = levelStats(out.right); meterText.textContent = `buffer peak ${dbText(dbOf(Math.max(a.peak, b.peak)))}, RMS ${dbText(dbOf(Math.max(a.rms, b.rms)))}  ·  limit ${dbText(dbOf(AUDIO_LIMIT))}`; }
      else meterText.textContent = '';
    }
    function rebuild(now = false) {
      const t = performance.now();
      if (!now && t - lastBuild < 200) { if (!pending) pending = setTimeout(() => { pending = null; rebuild(true); }, 220); return; }
      lastBuild = t;
      try { out = build(); msg = ''; } catch (e) { out = null; msg = `Could not prepare the sound: ${e.message || e}`; }
      describe(); paintInfo(); draw();
      if (player.playing && out && out.left) { if (out.loop) player.setLoop(out.left, out.right, out.rate); else if (S.src !== 'live') player.playOnce(out.left, out.right, out.rate); }
    }

    async function toggleRun() {
      if (player.playing) { player.stop(); startBtn.textContent = 'Start audio'; startBtn.classList.add('primary'); msg = 'Stopped (faded out).'; stopMeter(); paintInfo(); return; }
      try {
        const st = await player.start();
        startBtn.textContent = 'Stop audio'; startBtn.classList.remove('primary');
        msg = st === 'running' ? `Sound card at ${formatSI(player.sampleRate, 'Hz', 4)}, fade in. Volume starts low: raise it with the slider.` : `The audio context is ${st}: click Start again or check the browser's sound permission.`;
        rebuild(true); startMeter();
      } catch (e) { msg = `Audio could not be started: ${e.message || e}`; paintInfo(); }
    }
    function startMeter() { stopMeter(); timer = setInterval(tick, 60); }
    function stopMeter() { if (timer) clearInterval(timer); timer = null; meterBar.style.width = '0'; peakMark.style.left = '0'; draw(); }
    let hold = 0, holdT = 0;
    function tick() {
      const m = player.meter();
      if (m) {
        const dbp = dbOf(m.peak), frac = Math.max(0, Math.min(1, (dbp + 60) / 60)), now = performance.now();
        if (frac >= hold || now - holdT > 900) { hold = frac; holdT = now; }
        meterBar.style.width = `${frac * 100}%`; peakMark.style.left = `${hold * 100}%`;
        meterText.textContent = `output peak ${dbText(dbp)}, RMS ${dbText(dbOf(m.rms))}  ·  buffer limit ${dbText(dbOf(AUDIO_LIMIT))}`;
      }
      draw();
    }

    function draw() {
      if (!ctx.visible()) return;
      const C = themeColors(), { g, w, h } = prepCanvas(canvas);
      if (!out || !out.left) { drawPlot(g, w, h, [], { colors: C }); g.fillStyle = C.mute; g.textAlign = 'center'; g.fillText(out && out.empty ? out.empty : 'No sound buffer yet', w / 2, h / 2 + 20); g.textAlign = 'left'; return; }
      const dt = 1 / out.rate, r = drawPlot(g, w, h, [{ y: out.left, x0: 0, dx: dt, color: C.c1, width: 1.1, alpha: 0.9 }, { y: out.right === out.left ? null : out.right, x0: 0, dx: dt, color: C.c2, width: 1.1, alpha: 0.75 }],
        { colors: C, y0: -1, y1: 1, xf: (v) => formatSI(v, 's', 3).replace(' ', ''), yf: (v) => v.toFixed(1), title: `buffer that is played: left ${out.right === out.left ? '(= right)' : '/ right'}, limit ±${AUDIO_LIMIT}`, pad: { l: 36, r: 8, t: 8, b: 18 } });
      if (r) {
        g.strokeStyle = C.bad; g.globalAlpha = 0.5; g.setLineDash([4, 4]);
        for (const s of [1, -1]) { const yy = Math.round(r.Y(s * AUDIO_LIMIT)) + 0.5; g.beginPath(); g.moveTo(r.plot.x, yy); g.lineTo(r.plot.x + r.plot.w, yy); g.stroke(); }
        g.setLineDash([]); g.globalAlpha = 1;
        const pos = player.position;
        if (pos !== null) { const xx = Math.round(r.plot.x + pos * r.plot.w) + 0.5; g.strokeStyle = C.fg; g.beginPath(); g.moveTo(xx, r.plot.y); g.lineTo(xx, r.plot.y + r.plot.h); g.stroke(); }
      }
    }
    function saveWav() {
      if (!out || !out.left) { msg = 'There is nothing to save yet.'; paintInfo(); return; }
      downloadData(`opentrace-audio-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.wav`, wavFromFloat([out.left, out.right], out.rate), 'audio/wav');
    }

    ctx.on('frame', (f) => { if (S.src === 'last' || S.src === 'bus') rebuild(); if (S.src === 'chain' && !f.shown) rebuild(); });
    ctx.on('record', (f) => {
      if (S.src === 'chain') rebuild();
      if (S.src === 'live' && f !== seenRecord) { seenRecord = f; try { const o = build(); if (o && o.left) { out = o; describe(); paintInfo(); draw(); if (player.playing) player.playOnce(o.left, o.right, o.rate); } } catch (e) { msg = String(e.message || e); } }
    });
    ctx.on('demod', () => { if (S.src === 'demod') rebuild(); });
    ctx.on('conn', (c) => { if (!c.connected) { out = null; describe(); paintInfo(); draw(); } });
    out = (() => { try { return build(); } catch (_) { return null; } })(); describe(); paintInfo();
    if (typeof location !== 'undefined' && new URLSearchParams(location.search).get('aplay') === '1') setTimeout(() => toggleRun(), 800);      // screenshots (Chrome started without the autoplay rule refuses it, which is shown)
    const stop = onResize(canvas, draw);
    draw();
    return {
      el: root, refresh: draw, destroy: () => { stop(); stopMeter(); if (pending) clearTimeout(pending); player.destroy(); },
      exportJson: () => ({ name: 'opentrace-audio-settings.json', text: `${JSON.stringify({ format: 'opentrace-widget/1', type: 'audio', state: S }, null, 1)}\n` }),
      api: { player, get out() { return out; }, rebuild, toggleRun, gain: () => volumeToGain(S.vol) },
    };
  },
};
