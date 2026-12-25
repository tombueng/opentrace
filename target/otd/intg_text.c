/* Signal integrity: the explanation of a finding in four blocks (what you see, the values, the rating, what to do), the one-line summaries of the toast and the
 * card, and the rows of the integrity card. Pure text from the numbers of integrity.c; the popup (integrity_ui.inc) only draws it. */
#include "otd.h"
#include "integrity.h"

typedef long long ll;
static ll labs_(ll v) { return v < 0 ? -v : v; }

/* value x 1000 with three significant digits */
static char *put_milli(char *p, ll m)
{
    if (m < 0) { *p++ = '-'; m = -m; }
    if (m >= 100000) return put_uint(p, (unsigned)((m + 500) / 1000));
    if (m >= 10000) return put_fixed(p, (unsigned long long)((m + 50) / 100), 1);
    return put_fixed(p, (unsigned long long)((m + 5) / 10), 2);
}
static char *put_time(char *p, ll ps)
{
    if (ps >= 1000000000LL) { p = put_milli(p, ps / 1000000); return put_str(p, " ms"); }
    if (ps >= 1000000LL) { p = put_milli(p, ps / 1000); return put_str(p, " us"); }
    if (ps >= 1000LL) { p = put_milli(p, ps); return put_str(p, " ns"); }
    p = put_uint(p, (unsigned)ps); return put_str(p, " ps");
}
static char *put_volt(char *p, ll uv)
{
    ll a = labs_(uv);
    if (uv < 0) *p++ = '-';
    if (a >= 1000000LL) { p = put_milli(p, a / 1000); return put_str(p, " V"); }
    if (a >= 1000LL) { p = put_milli(p, a); return put_str(p, " mV"); }
    p = put_uint(p, (unsigned)a); return put_str(p, " uV");
}
static char *put_pct(char *p, ll pm)                                     /* permille -> "38 %" or "3.8 %" */
{
    if (pm < 0) { *p++ = '-'; pm = -pm; }
    if (pm >= 100) p = put_uint(p, (unsigned)((pm + 5) / 10));
    else p = put_fixed(p, (unsigned long long)pm, 1);
    return put_str(p, " %");
}
static char *put_freq(char *p, ll mhz)
{
    if (mhz >= 1000000000LL) { p = put_milli(p, mhz / 1000000); return put_str(p, " MHz"); }
    if (mhz >= 1000000LL) { p = put_milli(p, mhz / 1000); return put_str(p, " kHz"); }
    p = put_milli(p, mhz); return put_str(p, " Hz");
}
static char *put_ratio(char *p, int x10) { p = put_fixed(p, (unsigned long long)x10, 1); return put_str(p, "x"); }

static const char *const find_name[FD_N] = {"RINGING", "OVERSHOOT", "EDGE SPEED", "NOISE", "JITTER", "CLIPPING", "DROOP", "GLITCH", "CROSSTALK", "HUM", "DUTY CYCLE"};
const char *intg_find_name(int t) { return t >= 0 && t < FD_N ? find_name[t] : ""; }

/* limits (good / ok) and the consequence, per finding type */
static const char *const lim_good[FD_N] = {"3 %", "5 %", "5 % of the pulse", "2 % of the swing", "1 % of the period", "0.2 %", "2 %", "none", "3 %", "2 %", "3 points"};
static const char *const lim_ok[FD_N] = {"10 %", "15 %", "20 % of the pulse", "5 % of the swing", "3 % of the period", "1 %", "5 %", "one", "10 %", "5 %", "8 points"};
static const char *const conseq[FD_N] = {
    "The ring can cross a threshold and look like an extra edge.", "The peak can exceed the supply and stress inputs.", "The edge eats the pulse: timing margin is lost.",
    "Thresholds are crossed too early or late; small signals vanish.", "Timing margin shrinks; a receiver may sample the wrong bit.", "Peaks are cut off: amplitude and edges are wrong.",
    "The level changes during the pulse: a receiver sees a different value at the end.", "A receiver may count it as a bit or a clock edge.", "The quiet line can switch by mistake.",
    "Low levels are unreliable.", "The pulses are not what a clock should be."};

/* one-line summary */
int intg_summary(const struct intg_chan *c, const struct intg_find *f, char *out)
{
    char *p = out;
    const struct intg_q *q = c->q;
    switch (f->type) {
    case FD_RING: p = put_str(p, "ringing "); p = put_pct(p, q[IQ_RING].v); break;
    case FD_OVER: p = put_str(p, f->q == IQ_UNDER ? "undershoot " : "overshoot "); p = put_pct(p, q[f->q].v); break;
    case FD_SLOW:
        if (q[IQ_SLEW].aux2 >= 30 && q[IQ_SLEW].grade >= IG_OK) { p = put_str(p, q[IQ_SLEW].aux ? "fall " : "rise "); p = put_ratio(p, q[IQ_SLEW].aux2); p = put_str(p, " slower"); }
        else { p = put_str(p, "rise "); if (q[IQ_RISE].flags & INTG_UNRES) *p++ = '<'; p = put_time(p, q[IQ_RISE].v); p = put_str(p, ", fall "); if (q[IQ_FALL].flags & INTG_UNRES) *p++ = '<'; p = put_time(p, q[IQ_FALL].v); }
        break;
    case FD_NOISE: p = put_str(p, "noise "); if (q[IQ_NOISE].flags & INTG_UNRES) *p++ = '<'; p = put_volt(p, q[IQ_NOISE].v); p = put_str(p, " rms"); break;
    case FD_JITTER: p = put_str(p, "jitter "); if (q[IQ_JITTER].flags & INTG_UNRES) *p++ = '<'; p = put_time(p, q[IQ_JITTER].v); p = put_str(p, " rms"); break;
    case FD_CLIP: p = put_str(p, "clipping "); p = put_pct(p, q[IQ_CLIP].v); break;
    case FD_DROOP: p = put_str(p, "droop "); p = put_pct(p, labs_(q[IQ_DROOP].v)); break;
    case FD_GLITCH: { unsigned r, w; intg_glitch_stats(f->ch, &r, &w);
        p = put_str(p, "glitches in "); p = put_uint(p, w); p = put_str(p, " of "); p = put_uint(p, r); p = put_str(p, " records"); break; }
    case FD_XTALK: p = put_str(p, "crosstalk "); if (q[IQ_XTALK].flags & INTG_UNRES) *p++ = '<'; p = put_pct(p, q[IQ_XTALK].v); break;
    case FD_HUM: p = put_str(p, "hum "); if (q[IQ_HUM].flags & INTG_UNRES) *p++ = '<'; p = put_volt(p, q[IQ_HUM].v); break;
    case FD_DUTY: p = put_str(p, "duty "); p = put_pct(p, q[IQ_DUTY].v); break;
    }
    *p = 0;
    return (int)(p - out);
}

/* the four blocks */
static char *todo_put(struct intg_text *t, const char *s)
{
    if (t->ntodo >= 3) return 0;
    char *p = put_str(t->todo[t->ntodo], s); *p = 0;
    t->ntodo++;
    return p;
}

int intg_explain(const struct intg_chan *c, const struct intg_find *f, struct intg_text *t)
{
    unsigned char *z = (unsigned char *)t;
    for (unsigned i = 0; i < sizeof *t; i++) z[i] = 0;
    const struct intg_q *q = c->q;
    const int g = f->grade;
    t->grade = g; t->type = f->type; t->ch = f->ch;
    char *p = put_str(t->title, find_name[f->type]); p = put_str(p, f->ch ? "  CH2" : "  CH1"); *p = 0;
    char *v = t->values;
    const ll sw_uv = (ll)(c->hi - c->lo) * c->uvc;
    char sm[96];
    intg_summary(c, f, sm);

    switch (f->type) {
    case FD_RING: {
        const struct intg_q *r = &q[IQ_RING];
        p = put_str(t->what, "After the edge the level swings up and down before it settles: ringing.");
        v = put_str(v, "Ring "); v = put_pct(v, r->v); v = put_str(v, " ±"); v = put_pct(v, r->unc); v = put_str(v, " of swing ("); v = put_volt(v, r->v * sw_uv / 1000); v = put_str(v, ")");
        if (r->v2 > 0) { v = put_str(v, " at "); v = put_freq(v, r->v2); } else v = put_str(v, r->flags & INTG_UNDER ? ", too fast to resolve" : "");
        if (r->aux > 1) { v = put_str(v, ", "); v = put_uint(v, (unsigned)r->aux); v = put_str(v, " swings"); }
        if (r->aux2 > 0) { v = put_str(v, ", damping "); v = put_fixed(v, (unsigned long long)r->aux2 / 10, 2); }
        v = put_str(v, ". Overshoot "); v = put_pct(v, q[IQ_OVER].v);
        if (q[IQ_SETTLE].have) { v = put_str(v, ". Settles in "); v = put_time(v, q[IQ_SETTLE].v); }
        v = put_str(v, ".");
        if (g == IG_GOOD) todo_put(t, "Nothing to do. Keep the ground lead short.");
        else if (r->v2 >= 50000000000LL || (r->flags & INTG_UNDER)) {
            todo_put(t, "Use the short ground spring on the probe, not the clip lead.");
            todo_put(t, "CH page: 20 MHz bandwidth limit shows if the ring is real.");
            todo_put(t, "Probe on x10: a x1 probe rings more.");
        } else {
            todo_put(t, "Add 22 to 47 ohm in series at the driver output.");
            todo_put(t, "Terminate the line: match its impedance at the far end.");
            todo_put(t, "Shorten the wire; keep ground close to the signal.");
        }
        break; }
    case FD_OVER: {
        const struct intg_q *o = &q[IQ_OVER], *u = &q[IQ_UNDER];
        p = put_str(t->what, f->q == IQ_UNDER ? "The signal dips below its low level at the edge: undershoot." : "The signal shoots past its final level at the edge: overshoot.");
        v = put_str(v, "Overshoot "); v = put_pct(v, o->v); v = put_str(v, " ±"); v = put_pct(v, o->unc); v = put_str(v, " ("); v = put_volt(v, o->v2); v = put_str(v, "), undershoot "); v = put_pct(v, u->v);
        v = put_str(v, " ("); v = put_volt(v, u->v2); v = put_str(v, "). Swing "); v = put_volt(v, sw_uv); v = put_str(v, ", from "); v = put_uint(v, (unsigned)(o->aux > u->aux ? o->aux : u->aux)); v = put_str(v, " edges.");
        if (g == IG_GOOD) todo_put(t, "Nothing to do.");
        else {
            todo_put(t, "Compensate the probe: PROBE CHECK, trim for flat tops.");
            todo_put(t, "Add 33 ohm in series at the source to damp the edge.");
            todo_put(t, "Shorten the ground lead; use the spring tip.");
        }
        break; }
    case FD_SLOW: {
        const struct intg_q *r = &q[IQ_RISE], *fa = &q[IQ_FALL], *sl = &q[IQ_SLEW];
        const int asym = sl->aux2 >= 30 && sl->grade >= IG_OK, unres = (r->have && (r->flags & INTG_UNRES)) || (fa->have && (fa->flags & INTG_UNRES));
        p = put_str(t->what, asym ? "One edge is much slower than the other." : unres && g == IG_GOOD ? "The edges are fast: faster than this time base can resolve." : "The edges are slow: the level needs a long time to change.");
        v = put_str(v, "Rise "); if (r->flags & INTG_UNRES) *v++ = '<'; v = put_time(v, r->v); if (!(r->flags & INTG_UNRES)) { v = put_str(v, " ±"); v = put_time(v, r->unc); }
        v = put_str(v, ", fall "); if (fa->flags & INTG_UNRES) *v++ = '<'; v = put_time(v, fa->v); if (!(fa->flags & INTG_UNRES)) { v = put_str(v, " ±"); v = put_time(v, fa->unc); }
        v = put_str(v, " (10-90 %). Slope "); { ll s = sl->v; v = put_milli(v, s); v = put_str(v, " mV/ns"); }
        if (asym) { v = put_str(v, ". Slow edge "); v = put_ratio(v, sl->aux2); v = put_str(v, " the fast one"); }
        if (r->v2 > 0) { v = put_str(v, ". Shorter pulse "); v = put_time(v, r->v2); }
        v = put_str(v, ".");
        if (unres) { v = put_str(v, " Below 3 samples only a limit (<)."); }
        if (g == IG_GOOD) todo_put(t, "Nothing to do: fast enough for this pulse width.");
        else if (asym) {
            todo_put(t, "Check the driver: one weak transistor, large pull-up?");
            todo_put(t, "A slow linear edge: current-limited driver, add drive.");
            todo_put(t, "Lower the load capacitance: shorter wire, fewer inputs.");
        } else {
            todo_put(t, "Lower the load: shorter wire, less capacitance.");
            todo_put(t, "A stronger driver, or a smaller pull-up or series R.");
            todo_put(t, "Check the probe: x10 loads less than x1.");
        }
        break; }
    case FD_NOISE: {
        const struct intg_q *n = &q[IQ_NOISE];
        p = put_str(t->what, "Random fuzz sits on the levels: noise.");
        v = put_str(v, "Noise "); if (n->flags & INTG_UNRES) *v++ = '<'; v = put_volt(v, n->v); v = put_str(v, " rms, "); v = put_volt(v, n->v2); v = put_str(v, " pk-pk");
        if (q[IQ_SNR].have) { v = put_str(v, ", SNR "); v = put_fixed(v, (unsigned long long)q[IQ_SNR].v, 1); v = put_str(v, " dB"); }
        v = put_str(v, ". One count = "); v = put_volt(v, c->uvc); v = put_str(v, " (8 bit)");
        if (n->flags & INTG_UNRES) v = put_str(v, "; below 0.3 count is only a limit");
        v = put_str(v, ".");
        if (g == IG_GOOD) todo_put(t, "Nothing to do.");
        else {
            todo_put(t, "Acquire page: AVERAGING calms the numbers.");
            todo_put(t, "CH page: 20 MHz bandwidth limit cuts fast noise.");
            todo_put(t, "Short ground lead; VOLTS/DIV down uses more of 8 bit.");
        }
        break; }
    case FD_JITTER: {
        const struct intg_q *j = &q[IQ_JITTER];
        p = put_str(t->what, "The edges do not come at exactly regular distances: jitter.");
        v = put_str(v, "Jitter "); if (j->flags & INTG_UNRES) *v++ = '<'; v = put_time(v, j->v); v = put_str(v, " rms, "); v = put_time(v, j->v2); v = put_str(v, " pk-pk = "); v = put_pct(v, j->aux2);
        v = put_str(v, " of the period, from "); v = put_uint(v, (unsigned)j->aux); v = put_str(v, " edges");
        if (j->flags & INTG_UNRES) v = put_str(v, "; this is the measurement floor, the true value is lower");
        v = put_str(v, ".");
        if (g == IG_GOOD) todo_put(t, "Nothing to do.");
        else {
            todo_put(t, "Trigger on one clean edge, level mid-swing.");
            todo_put(t, "Noise on a slow edge becomes jitter: speed it up.");
            todo_put(t, "Decouple the clock source: 100 nF at its supply pin.");
        }
        break; }
    case FD_CLIP: {
        const struct intg_q *k = &q[IQ_CLIP];
        p = put_str(t->what, "The trace touches the top or bottom of the screen: the signal is cut off.");
        v = put_str(v, "Clipping "); v = put_pct(v, k->v); v = put_str(v, " of the samples ("); v = put_uint(v, (unsigned)k->aux); v = put_str(v, ") sit at the limit. Everything beyond is not measured, rise time and overshoot are wrong.");
        if (g == IG_GOOD) todo_put(t, "Nothing to do.");
        else {
            todo_put(t, "Turn VOLTS/DIV up until the whole signal fits.");
            todo_put(t, "Use a x10 probe for large signals (CH page: probe).");
            todo_put(t, "Move the trace with POSITION; keep swing under 7 div.");
        }
        break; }
    case FD_DROOP: {
        const struct intg_q *d = &q[IQ_DROOP];
        p = put_str(t->what, "The flat part of the pulse sags or climbs while it lasts: droop.");
        v = put_str(v, d->aux ? "Low" : "High"); v = put_str(v, " level moves "); v = put_pct(v, labs_(d->v)); v = put_str(v, " ±"); v = put_pct(v, d->unc); v = put_str(v, " ("); v = put_volt(v, labs_(d->v2));
        v = put_str(v, ") over the pulse, "); v = put_str(v, d->v > 0 ? "towards the middle." : "away from the middle.");
        if (g == IG_GOOD) todo_put(t, "Nothing to do.");
        else {
            todo_put(t, "CH page: coupling DC; AC coupling makes tops sag.");
            todo_put(t, "Weak driver or supply: add decoupling, lower impedance.");
            todo_put(t, "A 1 kHz square with sag: probe under-compensated.");
        }
        break; }
    case FD_GLITCH: {
        unsigned r, w; intg_glitch_stats(f->ch, &r, &w);
        p = put_str(t->what, "Short unwanted pulses (glitches) or half-height pulses (runts) sit on the signal.");
        v = put_str(v, "Seen in "); v = put_uint(v, w); v = put_str(v, " of "); v = put_uint(v, r); v = put_str(v, " records: ");
        if (c->ngl > 0) { v = put_uint(v, (unsigned)c->ngl); v = put_str(v, " in the latest, narrowest "); v = put_time(v, q[IQ_GLITCH].v2); v = put_str(v, ", up to "); v = put_volt(v, (ll)c->gl[0].amp_c * c->uvc); v = put_str(v, " high, "); v = put_time(v, c->gl[0].delay_ps); v = put_str(v, " after the edge before it"); }
        else { v = put_uint(v, (unsigned)q[IQ_GLITCH].aux); v = put_str(v, " glitches"); }
        if (q[IQ_GLITCH].aux2 > 0) { v = put_str(v, "; runts "); v = put_uint(v, (unsigned)q[IQ_GLITCH].aux2); }
        v = put_str(v, ".");
        if (g == IG_GOOD) todo_put(t, "Nothing to do.");
        else {
            todo_put(t, "Acquire > HISTORY search finds more of them.");
            todo_put(t, "Trigger on it: pulse trigger below the normal width.");
            todo_put(t, "Find the cause: supply dip, crosstalk, switching load.");
        }
        break; }
    case FD_XTALK: {
        const struct intg_q *x = &q[IQ_XTALK];
        p = put_str(t->what, "The quiet line moves when the other line switches: crosstalk.");
        v = put_str(v, f->ch ? "CH2" : "CH1"); v = put_str(v, " picks up "); if (x->flags & INTG_UNRES) v = put_str(v, "under "); v = put_pct(v, x->v); v = put_str(v, " ("); v = put_volt(v, x->v2);
        v = put_str(v, ") of the edge swing of "); v = put_str(v, f->ch ? "CH1" : "CH2"); v = put_str(v, ", peak "); v = put_uint(v, (unsigned)(x->aux < 0 ? 0 : x->aux)); v = put_str(v, " samples after the edge.");
        if (g == IG_GOOD) todo_put(t, "Nothing to do.");
        else {
            todo_put(t, "Route signal and return together; keep lines apart.");
            todo_put(t, "Give each probe its own short ground.");
            todo_put(t, "Slow the aggressor edge with a series resistor.");
        }
        break; }
    case FD_HUM: {
        const struct intg_q *h = &q[IQ_HUM];
        p = put_str(t->what, "A slow wave of the mains frequency rides on the signal: hum.");
        v = put_str(v, h->v2 ? "" : "50 / 60 Hz "); if (h->v2) { v = put_freq(v, h->v2); v = put_str(v, " "); } v = put_str(v, "hum "); if (h->flags & INTG_UNRES) v = put_str(v, "under "); v = put_volt(v, h->v); v = put_str(v, " peak = "); v = put_pct(v, h->aux); v = put_str(v, " of the swing.");
        if (g == IG_GOOD) todo_put(t, "Nothing to do.");
        else {
            todo_put(t, "Short probe ground; keep leads off transformers and mains.");
            todo_put(t, "Scope and circuit: one ground, no loop.");
            todo_put(t, "AC coupling or bandwidth limit only hide it.");
        }
        break; }
    case FD_DUTY: {
        const struct intg_q *d = &q[IQ_DUTY];
        p = put_str(t->what, "High and low times differ: the duty cycle is not 50 %.");
        v = put_str(v, "Duty "); v = put_pct(v, d->v); v = put_str(v, " ±"); v = put_pct(v, d->unc); v = put_str(v, ", high time "); v = put_time(v, d->v2); v = put_str(v, ", "); v = put_pct(v, labs_(d->v - 500)); v = put_str(v, " away from 50 %.");
        if (g == IG_GOOD) todo_put(t, "Nothing to do.");
        else {
            todo_put(t, "Trigger level mid-swing: near a rail it shifts the duty.");
            todo_put(t, "Slow edges move the 50 % crossing: compare tr and tf.");
            todo_put(t, "In the circuit: oscillator / divider threshold, supply.");
        }
        break; }
    }
    *v = 0; (void)p;
    /* the rating */
    char *r = t->rating;
    r = put_str(r, g == IG_GOOD ? "GOOD: " : g == IG_OK ? "OK: " : "POOR: ");
    r = put_str(r, sm);
    if (g == IG_GOOD) { r = put_str(r, " is within "); r = put_str(r, lim_good[f->type]); r = put_str(r, "."); }
    else if (g == IG_OK) { r = put_str(r, " is above "); r = put_str(r, lim_good[f->type]); r = put_str(r, ", under "); r = put_str(r, lim_ok[f->type]); r = put_str(r, ". "); r = put_str(r, conseq[f->type]); }
    else { r = put_str(r, " is above "); r = put_str(r, lim_ok[f->type]); r = put_str(r, ". "); r = put_str(r, conseq[f->type]); }
    *r = 0;
    return 1;
}

/* the rows of the integrity card */
int intg_card_rows(const struct intg_chan *c, int row, char *label, char *value, int *grade)
{
    static const unsigned char order[] = {IQ_HIGH, IQ_LOW, IQ_RISE, IQ_FALL, IQ_OVER, IQ_UNDER, IQ_RING, IQ_SETTLE, IQ_NOISE, IQ_SNR, IQ_JITTER, IQ_DUTY, IQ_DROOP, IQ_GLITCH, IQ_CLIP, IQ_XTALK, IQ_HUM};
    static const char *const lab[IQ_NQ] = {"rise", "fall", "slew", "overshoot", "undershoot", "ringing", "settling", "noise", "SNR", "jitter", "duty", "high", "low", "droop", "glitch", "clipping", "crosstalk", "hum", "dc"};
    int n = 0;
    for (unsigned i = 0; i < sizeof order; i++) {
        const struct intg_q *q = &c->q[order[i]];
        if (!q->have) continue;
        if (n++ != row) continue;
        char *p = put_str(label, lab[order[i]]); *p = 0;
        p = value;
        if (q->flags & INTG_UNRES) *p++ = '<';
        switch (order[i]) {
        case IQ_HIGH: case IQ_LOW: p = put_volt(p, q->v); break;
        case IQ_RISE: case IQ_FALL: case IQ_SETTLE: case IQ_JITTER: p = put_time(p, q->v); break;
        case IQ_OVER: case IQ_UNDER: case IQ_RING: case IQ_DUTY: case IQ_DROOP: case IQ_CLIP: case IQ_XTALK: p = put_pct(p, q->v); break;
        case IQ_NOISE: case IQ_HUM: p = put_volt(p, q->v); break;
        case IQ_SNR: p = put_fixed(p, (unsigned long long)q->v, 1); p = put_str(p, " dB"); break;
        case IQ_GLITCH: p = put_uint(p, (unsigned)q->v); break;
        }
        *p = 0;
        *grade = q->grade;
        return 1;
    }
    return 0;
}

int intg_lens_text(int kind, int ch, int dir, char *out)
{
    const struct intg_chan *c = intg_get(ch);
    char *p = out;
    const struct intg_q *q = c->q;
    if (kind == 0) {
        const struct intg_q *r = &q[dir ? IQ_FALL : IQ_RISE];
        p = put_str(p, dir ? "tf " : "tr "); if (r->flags & INTG_UNRES) *p++ = '<'; p = put_time(p, r->v);
        if (!(r->flags & INTG_UNRES) && r->v > 0) { p = put_str(p, " ±"); p = put_uint(p, (unsigned)((ll)r->unc * 100 / r->v + 1)); p = put_str(p, " %"); }
    } else if (kind == 1) {
        const struct intg_q *o = &q[dir ? IQ_UNDER : IQ_OVER];
        *p++ = dir ? '-' : '+'; p = put_pct(p, o->v); p = put_str(p, " / "); p = put_volt(p, o->v2);
    } else if (kind == 2) {
        const struct intg_q *r = &q[IQ_RING];
        p = put_str(p, "ring "); if (r->v2 > 0) p = put_freq(p, r->v2); else p = put_str(p, "fast");
        if (q[IQ_SETTLE].have) { p = put_str(p, ", settles "); p = put_time(p, q[IQ_SETTLE].v); }
    } else {
        p = put_str(p, "jitter "); p = put_time(p, q[IQ_JITTER].v); p = put_str(p, " rms");
    }
    *p = 0;
    return (int)(p - out);
}
