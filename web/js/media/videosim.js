// Composite video generator for the simulator: PAL (625 lines, 50 Hz fields) and NTSC (525 lines, 59.94 Hz fields), luma only plus a colour burst.
// The signal is a function of the time u inside one frame (two interlaced fields): f1(u) is the composite signal in volts, f2(u) the sync as a 0 / 3.3 V logic level.
// Timing is built on a grid of half lines ("slots"); every sync pulse starts at the beginning of a slot:
//   normal line   a pulse at every second slot, 4.7 us wide
//   equalising    narrow pulses (2.35 us PAL / 2.3 us NTSC) in every slot, before and after the field sync
//   field sync    "broad" pulses (half line minus 4.7 us) in every slot: 5 / 5 / 5 pulses (PAL), 6 / 6 / 6 (NTSC)
// Field A starts 1 slot after the last line of field B, field B 2 slots after the last line of A (the interlace half line).
// Test picture: grey staircase, horizontal gradient and a moving block on a dark ground; the burst only gives the burst detector something to find.

export const NORMS = {
  pal: {
    key: 'pal', name: 'PAL', lines: 625, fieldHz: 50, lineHz: 15625, halfUs: 32, syncUs: 4.7, eqUs: 2.35, nPulse: 5, slots: 1250,
    A: { start: 0, first: 15, lines: 305 }, B: { start: 625, first: 641, lines: 305 },
    activeFirst: 16, activeLines: 288, activeStartUs: 10.4, activeLenUs: 52, rowOffset: { A: 0, B: 1 },
    fsc: 4433618.75, burstStartUs: 5.6, burstCycles: 10, burstAmpV: 0.15,
    syncV: -0.3, blankV: 0, blackV: 0, whiteV: 0.7, syncIre: -300 / 7, whiteIre: 100,   // PAL: percent of the 0.7 V white (sync -42.9 %)
    unit: '%',
  },
  ntsc: {
    key: 'ntsc', name: 'NTSC', lines: 525, fieldHz: 59.94, lineHz: 15734.2657, halfUs: 1e6 / (2 * 15734.2657), syncUs: 4.7, eqUs: 2.3, nPulse: 6, slots: 1050,
    A: { start: 0, first: 19, lines: 253 }, B: { start: 525, first: 543, lines: 254 },
    activeFirst: 11, activeLines: 240, activeStartUs: 9.4, activeLenUs: 52.6, rowOffset: { A: 1, B: 0 },
    fsc: 3579545.45, burstStartUs: 5.3, burstCycles: 9, burstAmpV: 0.143,
    syncV: -0.286, blankV: 0, blackV: 0.0536, whiteV: 0.714, syncIre: -40, whiteIre: 100,    // NTSC: IRE (1 IRE = 7.14 mV), black 7.5 IRE
    unit: 'IRE',
  },
};

/** Slot map of a frame: type[s] 0 none, 1 normal line, 2 equalising, 3 broad; line[s] (index in the field), field[s] 0 = A, 1 = B. */
export function slotMap(n) {
  const type = new Uint8Array(n.slots), line = new Int16Array(n.slots).fill(-1), field = new Uint8Array(n.slots);
  for (const [fi, F] of [[0, n.A], [1, n.B]]) {
    for (let j = 0; j < n.nPulse; j++) { type[F.start + j] = 2; type[F.start + n.nPulse + j] = 3; type[F.start + 2 * n.nPulse + j] = 2; }
    for (let s = F.start; s < F.start + 3 * n.nPulse; s++) field[s] = fi;
    for (let k = 0; k < F.lines; k++) { const s = F.first + 2 * k; type[s] = 1; line[s] = k; field[s] = fi; }
  }
  return { type, line, field };
}

const clamp01 = (x) => (x < 0 ? 0 : x > 1 ? 1 : x), smooth = (x) => { const t = clamp01(x); return t * t * (3 - 2 * t); };
/** 1 inside [a, b), with raised edges of width r (all in the same unit). */
const pulse = (t, a, b, r) => smooth((t - a) / r + 0.5) * (1 - smooth((t - b) / r + 0.5));
const ramp = (x, e, w) => smooth((x - e) / w + 0.5);

export const BARS = [1, 6 / 7, 5 / 7, 4 / 7, 3 / 7, 2 / 7, 1 / 7, 0];
/** Luma (0 black .. 1 white) of the test picture at row r of H rows and horizontal position x (0 .. 1). phase 0 .. 1 moves the block. */
export function patternLuma(r, x, H, phase = 0.3) {
  const y = (r + 0.5) / H, w = 0.004;                              // w: width of the edges (a fraction of the line), band limit of the picture
  if (y < 0.45) { let v = BARS[0]; for (let i = 1; i < 8; i++) v += (BARS[i] - BARS[i - 1]) * ramp(x, i / 8, w); return v; }
  if (y < 0.6) return clamp01(x);
  if (y < 0.65) return 0;
  const xc = 0.12 + 0.76 * phase, inBox = Math.abs(y - 0.83) < 0.09 ? pulse(x, xc - 0.07, xc + 0.07, w) : 0;
  return 0.12 + (0.95 - 0.12) * inBox;
}

/** Builds a video source. opts: norm 'pal' | 'ntsc', burst (true), moving (true: the block moves a little with every record), phase (start phase of the block),
 *  scan ('free' = the trigger catches any sync pulse, as an edge trigger of a real scope would; 'sweep' = a simulated line trigger that walks through all lines of the frame),
 *  seed. Returns the source object of the simulator: {period, f1, f2, edges, nextRecord(dt), lastHint, norm, nominal, ...}. */
export function buildVideoSource({ norm = 'pal', burst = true, moving = true, phase = 0.3, scan = 'free', seed = 7 } = {}) {
  const N = NORMS[norm], map = slotMap(N), h = N.halfUs * 1e-6, T = N.slots * h, us = 1e-6, rr = 0.2 * us;
  const H = 2 * N.activeLines, st = { phase, n: 0, rng: seed >>> 0, sweep: Math.floor((seed * 2654435761 >>> 0) % (N.A.lines + N.B.lines)) };
  const rnd = () => { st.rng = (Math.imul(st.rng, 1664525) + 1013904223) >>> 0; return st.rng / 4294967296; };
  const sync = (t0, w) => (N.syncV - N.blankV) * pulse(t0, 0, w, rr);

  function slotAt(u) {
    const q = ((u % T) + T) % T, s = Math.min(N.slots - 1, Math.floor(q / h));
    return { s, t: q - s * h };
  }
  function composite(u) {
    const { s, t } = slotAt(u), ty = map.type[s];
    if (ty === 3) return N.blankV + (N.syncV - N.blankV) * pulse(t / us, 0, N.halfUs - N.syncUs, 0.2);
    if (ty === 2) return N.blankV + sync(t / us, N.eqUs);
    let line = -1, tl = 0, f = 0;
    if (ty === 1) { line = map.line[s]; tl = t / us; f = map.field[s]; }
    else if (ty === 0 && s > 0 && map.type[s - 1] === 1) { line = map.line[s - 1]; tl = (t + h) / us; f = map.field[s - 1]; }
    else if (ty === 0 && s === 0 && map.type[N.slots - 1] === 1) { line = map.line[N.slots - 1]; tl = (t + h) / us; f = map.field[N.slots - 1]; }
    if (line < 0) return N.blankV;
    let v = N.blankV + sync(tl, N.syncUs);
    if (burst && tl > N.burstStartUs - 0.3 && tl < N.burstStartUs + N.burstCycles / N.fsc * 1e6 + 0.3) {
      const b0 = N.burstStartUs, b1 = b0 + N.burstCycles / N.fsc * 1e6;
      v += N.burstAmpV * pulse(tl, b0, b1, 0.1) * Math.sin(2 * Math.PI * N.fsc * (tl - b0) * us);
    }
    const row = 2 * (line - N.activeFirst) + N.rowOffset[f === 0 ? 'A' : 'B'];
    if (row >= 0 && row < H) {
      const a0 = N.activeStartUs, a1 = a0 + N.activeLenUs, win = pulse(tl, a0, a1, 0.15);
      if (win > 0) { const x = clamp01((tl - a0) / N.activeLenUs), lum = patternLuma(row, x, H, st.phase); v += win * (N.blackV + lum * (N.whiteV - N.blackV) - v); }
    }
    return v;
  }
  function syncLogic(u) {                                           // composite sync as 0 / 3.3 V (high during the pulses)
    const { s, t } = slotAt(u), ty = map.type[s];
    let w = 0;
    if (ty === 3) w = pulse(t / us, 0, N.halfUs - N.syncUs, 0.2); else if (ty === 2) w = pulse(t / us, 0, N.eqUs, 0.2); else if (ty === 1) w = pulse(t / us, 0, N.syncUs, 0.2);
    return 3.3 * w;
  }

  // pulses of the frame: [slot, startSeconds, kind (1 normal, 2 eq, 3 broad), field, line]
  const pulses = [];
  for (let s = 0; s < N.slots; s++) if (map.type[s]) pulses.push({ s, a: s * h, kind: map.type[s], field: map.field[s], line: map.line[s] });
  const normals = [...pulses.filter((p) => p.kind === 1)];
  const edgeOf = (p) => [{ a: p.a - 1e-9, b: p.a + 0.3 * us, rising: false }];

  const src = { period: T, norm: N, kind: 'video', nominal: { freq: [0, 0], shape: [0, 0] }, f1: composite, f2: syncLogic, edges: edgeOf(pulses[0]), lastHint: null, state: st, lineHz: N.lineHz, pulses,
    nextRecord(dt = 400e-9) {
      if (moving) st.phase = (st.phase + 0.004) % 1;
      st.n++;
      let p;
      if (scan === 'sweep') {
        // a simulated line trigger: the record starts on line g of the frame (field A lines, then field B lines); the step follows the record length
        const per = Math.max(1, Math.floor(0.8 * (4064 * dt / (N.halfUs * 2e-6) - 2)));
        st.sweep = (st.sweep + per) % (N.A.lines + N.B.lines);
        const g = st.sweep, fi = g < N.A.lines ? 0 : 1, k = fi ? g - N.A.lines : g;
        p = normals.find((q) => q.field === fi && q.line === k);
        src.lastHint = { field: fi === 0 ? 'A' : 'B', k, slot: p.s };
      } else { p = pulses[Math.floor(rnd() * pulses.length)]; src.lastHint = null; }
      src.edges = edgeOf(p);
    },
    params: { norm, burst, scan },
  };
  return src;
}

/** Sample the source like the scope does: n samples of dt seconds, the record starting at source time u0 (seconds); returns Float64Array of volts. For tests. */
export function sampleVideo(src, u0, dt, n = 4064, which = 1) {
  const f = which === 1 ? src.f1 : src.f2, out = new Float64Array(n);
  for (let i = 0; i < n; i++) out[i] = f(u0 + i * dt);
  return out;
}
