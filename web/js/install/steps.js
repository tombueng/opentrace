// Structured step log for the installer: every shell request, file transfer and status check is one entry
// (name, a short form of what was sent, result, duration, error), shown live in the UI, never just a spinner.
// A failed step always stops the whole operation (the caller's state machine does not continue past a throw).

export class StepError extends Error {
  constructor(message, step, cause) { super(message); this.name = 'StepError'; this.step = step; this.cause = cause; this.kind = cause && cause.kind; }
}

export class StepLog {
  constructor(onStep = null) {
    this.steps = [];
    this.onStep = onStep;
  }

  /** Runs fn(), records one step (name, cmd, ok, ms, error), reports it live, and re-throws on failure
   * (wrapped as StepError so the caller can read which step broke without re-deriving it from the message). */
  async run(name, cmd, fn) {
    const t0 = performance.now();
    const rec = { name, cmd, ok: null, ms: 0, error: null, result: undefined, time: Date.now() };
    this.steps.push(rec);
    try {
      rec.result = await fn();
      rec.ok = true;
    } catch (e) {
      rec.ok = false;
      rec.error = String((e && e.message) || e);
      rec.ms = performance.now() - t0;
      if (this.onStep) this.onStep({ ...rec });
      throw new StepError(rec.error, rec, e);
    }
    rec.ms = performance.now() - t0;
    if (this.onStep) this.onStep({ ...rec });
    return rec.result;
  }

  clear() { this.steps = []; }
}
