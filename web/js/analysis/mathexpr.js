// Expression language of the math channel: a small tokenizer, parser and evaluator (no eval, no Function). Evaluation is vectorized over the samples.
//   numbers with SI suffix (1.5k, 20m, 3u, 2e-3), variables ch1 ch2 ref t, constant pi, operators + - * / ^, unary minus, parentheses,
//   functions abs sqrt sin cos min max, ddt (d/dt), integral, lowpass(x, f), highpass(x, f), avg(x, n).
// Errors are MathError with the position (0-based) in the text.

export class MathError extends Error { constructor(message, pos = 0) { super(message); this.name = 'MathError'; this.pos = pos; } }

export const VARIABLES = ['ch1', 'ch2', 'ref', 't'];
const CONSTANTS = { pi: Math.PI };
// name -> [min args, max args]
export const FUNCTIONS = { abs: [1, 1], sqrt: [1, 1], sin: [1, 1], cos: [1, 1], min: [2, 2], max: [2, 2], ddt: [1, 1], integral: [1, 1], lowpass: [2, 2], highpass: [2, 2], avg: [2, 2] };
const ALIAS = { int: 'integral', 'd/dt': 'ddt', deriv: 'ddt' };
const SI = { p: 1e-12, n: 1e-9, u: 1e-6, m: 1e-3, k: 1e3, M: 1e6, G: 1e9 };

export function tokenize(text) {
  const out = []; let i = 0;
  while (i < text.length) {
    const c = text[i];
    if (c === ' ' || c === '\t') { i++; continue; }
    let m;
    if ((m = /^\d+\.?\d*(?:[eE][+-]?\d+)?|^\.\d+(?:[eE][+-]?\d+)?/.exec(text.slice(i)))) {
      let len = m[0].length, v = parseFloat(m[0]);
      const suf = text[i + len];
      if (suf && SI[suf] && !/[A-Za-z0-9_]/.test(text[i + len + 1] || '')) { v *= SI[suf]; len++; }
      out.push({ t: 'num', v, pos: i }); i += len; continue;
    }
    if (text.startsWith('d/dt', i) && !/[A-Za-z0-9_]/.test(text[i + 4] || '')) { out.push({ t: 'id', v: 'ddt', pos: i }); i += 4; continue; }
    if ((m = /^[A-Za-z_][A-Za-z0-9_]*/.exec(text.slice(i)))) { out.push({ t: 'id', v: m[0], pos: i }); i += m[0].length; continue; }
    if ('+-*/^(),'.includes(c)) { out.push({ t: c, pos: i }); i++; continue; }
    throw new MathError(`unexpected character "${c}"`, i);
  }
  out.push({ t: 'end', pos: text.length });
  return out;
}

/** Parses the text; returns {ast, vars (Set of variable names used)}. */
export function parse(text) {
  const tk = tokenize(String(text)), vars = new Set(); let p = 0;
  const peek = () => tk[p], next = () => tk[p++];
  const expect = (t, what) => { if (peek().t !== t) throw new MathError(`expected ${what}`, peek().pos); return next(); };
  function expr() { let a = term(); while (peek().t === '+' || peek().t === '-') { const op = next().t; a = { type: 'bin', op, a, b: term() }; } return a; }
  function term() { let a = unary(); while (peek().t === '*' || peek().t === '/') { const op = next().t; a = { type: 'bin', op, a, b: unary() }; } return a; }
  function unary() { if (peek().t === '-') { next(); return { type: 'neg', a: unary() }; } if (peek().t === '+') { next(); return unary(); } return power(); }
  function power() { const a = atom(); if (peek().t === '^') { next(); return { type: 'bin', op: '^', a, b: unary() }; } return a; }
  function atom() {
    const k = next();
    if (k.t === 'num') return { type: 'num', v: k.v };
    if (k.t === '(') { const e = expr(); expect(')', '")"'); return e; }
    if (k.t === 'id') {
      const name = ALIAS[k.v] || k.v;
      if (peek().t === '(') {
        if (!Object.prototype.hasOwnProperty.call(FUNCTIONS, name)) throw new MathError(`unknown function "${k.v}"`, k.pos);
        next(); const args = [];
        if (peek().t !== ')') { args.push(expr()); while (peek().t === ',') { next(); args.push(expr()); } }
        expect(')', '")"');
        const [lo, hi] = FUNCTIONS[name];
        if (args.length < lo || args.length > hi) throw new MathError(`${name} needs ${lo === hi ? lo : `${lo} to ${hi}`} argument${hi > 1 ? 's' : ''}`, k.pos);
        return { type: 'call', name, args, pos: k.pos };
      }
      if (VARIABLES.includes(name)) { vars.add(name); return { type: 'var', name }; }
      if (Object.prototype.hasOwnProperty.call(CONSTANTS, name)) return { type: 'num', v: CONSTANTS[name] };
      throw new MathError(`unknown name "${k.v}" (use ch1, ch2, ref, t or a function)`, k.pos);
    }
    if (k.t === 'end') throw new MathError('the expression ends too early', k.pos);
    throw new MathError(`unexpected "${k.t}"`, k.pos);
  }
  if (peek().t === 'end') throw new MathError('empty expression', 0);
  const ast = expr();
  if (peek().t !== 'end') throw new MathError(`unexpected "${peek().t === 'num' ? 'number' : peek().v || peek().t}"`, peek().pos);
  return { ast, vars };
}

const isArr = (v) => typeof v !== 'number';
function lift(n, a, b, f) {
  const o = new Float64Array(n), A = isArr(a), B = isArr(b);
  for (let i = 0; i < n; i++) o[i] = f(A ? a[i] : a, B ? b[i] : b);
  return o;
}
const full = (n, v) => (isArr(v) ? v : new Float64Array(n).fill(v));
const constArg = (v, what, pos) => { if (isArr(v)) throw new MathError(`${what} must be a constant`, pos); return v; };

/** Evaluates a parsed expression. env: {ch1, ch2, ref (or null), t} arrays of equal length n; dt: sample period (s). Returns Float64Array(n). */
export function evaluate({ ast }, env, dt) {
  const n = env.t.length;
  const ev = (a) => {
    switch (a.type) {
      case 'num': return a.v;
      case 'var': { const v = env[a.name]; if (!v) throw new MathError(`no ${a.name === 'ref' ? 'reference curve stored (use "Store reference")' : `data for ${a.name}`}`, 0); return v; }
      case 'neg': { const v = ev(a.a); return isArr(v) ? v.map((x) => -x) : -v; }
      case 'bin': {
        const x = ev(a.a), y = ev(a.b);
        if (!isArr(x) && !isArr(y)) return a.op === '+' ? x + y : a.op === '-' ? x - y : a.op === '*' ? x * y : a.op === '/' ? x / y : x ** y;
        return lift(n, x, y, a.op === '+' ? (p, q) => p + q : a.op === '-' ? (p, q) => p - q : a.op === '*' ? (p, q) => p * q : a.op === '/' ? (p, q) => p / q : (p, q) => p ** q);
      }
      case 'call': return call(a);
      default: throw new MathError('bad expression', 0);
    }
  };
  function call(a) {
    const args = a.args.map(ev), f = a.name;
    const un = (g) => (isArr(args[0]) ? args[0].map(g) : g(args[0]));
    switch (f) {
      case 'abs': return un(Math.abs); case 'sqrt': return un((x) => Math.sqrt(Math.max(0, x))); case 'sin': return un(Math.sin); case 'cos': return un(Math.cos);
      case 'min': return lift(n, args[0], args[1], Math.min); case 'max': return lift(n, args[0], args[1], Math.max);
      case 'ddt': { const x = full(n, args[0]), o = new Float64Array(n); for (let i = 1; i < n - 1; i++) o[i] = (x[i + 1] - x[i - 1]) / (2 * dt); if (n > 1) { o[0] = (x[1] - x[0]) / dt; o[n - 1] = (x[n - 1] - x[n - 2]) / dt; } return o; }
      case 'integral': { const x = full(n, args[0]), o = new Float64Array(n); for (let i = 1; i < n; i++) o[i] = o[i - 1] + 0.5 * (x[i] + x[i - 1]) * dt; return o; }
      case 'lowpass': case 'highpass': {
        const x = full(n, args[0]), fc = constArg(args[1], 'the cut-off frequency', a.pos);
        if (!(fc > 0)) throw new MathError('the cut-off frequency must be positive', a.pos);
        const al = dt / (1 / (2 * Math.PI * fc) + dt), y = new Float64Array(n); y[0] = x[0];
        for (let i = 1; i < n; i++) y[i] = y[i - 1] + al * (x[i] - y[i - 1]);
        if (f === 'lowpass') return y;
        return x.map((v, i) => v - y[i]);
      }
      case 'avg': {
        const x = full(n, args[0]), w = Math.round(constArg(args[1], 'the window length', a.pos));
        if (!(w >= 1 && w <= n)) throw new MathError(`the window must be 1 to ${n} samples`, a.pos);
        const o = new Float64Array(n); let s = 0;
        for (let i = 0; i < n; i++) { s += x[i]; if (i >= w) s -= x[i - w]; o[i] = s / Math.min(i + 1, w); }
        return o;
      }
      default: throw new MathError(`unknown function ${f}`, a.pos);
    }
  }
  return full(n, ev(ast));
}

export function compile(text) { return parse(text); }
/** Convenience: parse and evaluate. */
export function calc(text, env, dt) { return evaluate(parse(text), env, dt); }

export const MATH_PRESETS = [['ch1 - ch2', 'Difference CH1 - CH2'], ['ch1 + ch2', 'Sum'], ['ch1 * ch2', 'Product (power)'], ['ddt(ch1)', 'Derivative d/dt CH1'], ['integral(ch1)', 'Integral of CH1'],
  ['lowpass(ch1, 1k)', 'Low pass 1 kHz'], ['highpass(ch1, 100)', 'High pass 100 Hz'], ['avg(ch1, 32)', 'Moving average 32'], ['abs(ch1)', 'Absolute value'], ['ch1 - ref', 'CH1 minus reference'], ['sqrt(ch1^2 + ch2^2)', 'Magnitude']];
