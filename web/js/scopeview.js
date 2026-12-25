// Canvas drawing of one record (2 channels, int8 samples). 25.6 counts per vertical division, 200 samples per horizontal division.

const COUNTS_PER_DIV = 25.6, SAMPLES_PER_DIV = 200;

export function formatTime(seconds) {
  const a = Math.abs(seconds);
  if (a >= 1) return `${+seconds.toPrecision(3)} s`;
  if (a >= 1e-3) return `${+(seconds * 1e3).toPrecision(3)} ms`;
  if (a >= 1e-6) return `${+(seconds * 1e6).toPrecision(3)} us`;
  return `${+(seconds * 1e9).toPrecision(3)} ns`;
}

export function formatFreq(hz) {
  if (!hz) return '-';
  if (hz >= 1e6) return `${+(hz / 1e6).toPrecision(4)} MHz`;
  if (hz >= 1e3) return `${+(hz / 1e3).toPrecision(4)} kHz`;
  return `${+hz.toPrecision(4)} Hz`;
}

export function drawScope(canvas, rec, opts = {}) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (canvas.width !== Math.round(w * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
  const g = canvas.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.fillStyle = '#0b0e12'; g.fillRect(0, 0, w, h);
  const n = rec ? rec.ch1.length : 4064;
  const x = (i) => (i / (n - 1)) * w;
  const y = (v) => h / 2 - (v / (COUNTS_PER_DIV * 10)) * h;
  g.lineWidth = 1; g.strokeStyle = '#212832';
  for (let d = -5; d <= 5; d++) { g.beginPath(); g.moveTo(0, y(d * COUNTS_PER_DIV)); g.lineTo(w, y(d * COUNTS_PER_DIV)); g.stroke(); }
  for (let s = 0; s < n; s += SAMPLES_PER_DIV) { g.beginPath(); g.moveTo(x(s), 0); g.lineTo(x(s), h); g.stroke(); }
  g.strokeStyle = '#3a4452';
  g.beginPath(); g.moveTo(0, h / 2); g.lineTo(w, h / 2); g.stroke();
  if (rec) { g.beginPath(); g.moveTo(x(2022), 0); g.lineTo(x(2022), h); g.setLineDash([4, 4]); g.stroke(); g.setLineDash([]); }   // trigger point
  if (!rec) { g.fillStyle = '#6b7686'; g.font = '14px system-ui'; g.fillText('no record', 12, 22); return; }
  const trace = (data, color) => {
    g.strokeStyle = color; g.lineWidth = 1.5; g.beginPath();
    const step = Math.max(1, Math.floor(n / (w * 2)));
    for (let i = 0; i < n; i += step) { const px = x(i), py = y(data[i]); if (i === 0) g.moveTo(px, py); else g.lineTo(px, py); }
    g.stroke();
  };
  if (opts.ch1 !== false) trace(rec.ch1, '#f2d44b');
  if (opts.ch2 !== false) trace(rec.ch2, '#4cc9e8');
}
