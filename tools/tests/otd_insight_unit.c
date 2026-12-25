/* Unit harness for tools/tests/test_otd_insight.py: insight.c, overlay.c, tour.c and tips.c of otd with stubs for the rest.
 *   gcc -DHOST -I target/otd -o otd_insight_unit tools/tests/otd_insight_unit.c target/otd/insight.c target/otd/overlay.c target/otd/tour.c target/otd/tips.c
 * usage: otd_insight_unit [-r x,y,w,h]... [-R step,x,y,w,h] [-g gw,gh] [-t steps] [-d dump.bin] [-m mode] [-n sigma] [-T] [-c] spec1 [spec2]
 * spec: sq:period:duty%:rise:lo:hi | sine:period:lo:hi | burst:period:cycles:start:lo:hi | glitch:period:lo:hi:pos:width | dc:level | none
 * Prints FEAT / PRIM / XF / CH / COST lines. The record has its rising edge at CENTER. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "otd.h"
#include "insight.h"

struct cfg cfg;
struct record rec;
int menu_page = -1;
static unsigned g_ms = 100000;
static unsigned long long g_us;
static signed char smp[2][NSAMP];
static int ch_on[2] = {1, 1};
static struct mres mr[2];
static struct xres xr[NMEAS];
static int g_cursor;

unsigned long long os_now_us(void) { return g_us += 3; }
unsigned os_now_ms(void) { return g_ms; }
unsigned sample_period_ns(int idx) { (void)idx; return 100; }
int hist_disp_tb(void) { return 14; }
unsigned vert_uv(int c) { (void)c; return 40000; }
int vert_pos(int c) { (void)c; return 0; }
int vert_vb(int c) { (void)c; return 5; }
int vert_on(int c) { return ch_on[c]; }
const signed char *proc_samples(int c) { return c < 2 ? smp[c] : 0; }
const struct mres *meas_get(int c) { (void)c; return &mr[c & 1]; }
const struct xres *xmeas_get(int c, int m) { (void)c; return &xr[m]; }
/* the calm copies (stat.c): the harness feeds the engine directly, so what the statistics would have accepted is what it is given; the phase of acceptance of the
 * feature set (insight.c calm_set) is a short one here (the host tests run the real STABLE_MS) */
const struct mres *meas_calm(int c) { static struct mres k[2]; k[c & 1] = mr[c & 1]; k[c & 1].have = 15; return &k[c & 1]; }
const struct xres *xmeas_calm(int c, int m) { static struct xres k[NMEAS]; (void)c; k[m] = xr[m]; k[m].have = 1; return &k[m]; }
unsigned calm_now(void) { return g_ms; }
unsigned calm_stable_ms(void) { return 500; }
int cursor_on(void) { return g_cursor; }
int help_page(void) { return -1; }
int probe_open(void) { return 0; }
void settings_save(void) {}
const char *os_getenv(const char *name) { (void)name; return 0; }
char *put_uint(char *p, unsigned v) { return p + sprintf(p, "%u", v); }
char *put_str(char *p, const char *s) { while (*s) *p++ = *s++; return p; }
char *put_fixed(char *p, unsigned long long v, int dec) { unsigned long long d = 1; for (int i = 0; i < dec; i++) d *= 10; p += sprintf(p, "%llu", v / d); if (dec) p += sprintf(p, ".%0*llu", dec, v % d); return p; }
int ui_explain_info(int *a, int *b, int *c, int *d) { *a = *b = *c = *d = 0; return 0; }
void ui_set_card(const char *title, const char *l1, const char *l2, int accent, unsigned ttl_s) { (void)title; (void)l1; (void)l2; (void)accent; (void)ttl_s; }       /* integrity.c: the toast */
int str_eq(const char *a, const char *b) { return strcmp(a, b) == 0; }
/* guide.c / busview.c stubs: the harness has no suggestions, no bus view and no kept measurements */
int suggest_on;
int auto_level = 1;                                  /* AUTO LAYOUT on by default here (the separation tests); -A n sets the level, -A 0 = hand control (auto.c) */
int busview_active(void) { return 0; }
int snd_seq(int id) { (void)id; return 0; }
unsigned long long perf_us[PF_N]; unsigned perf_cnt[PF_N], perf_max[PF_N];     /* otd.h perf_add (main.c on the device) */
int tick_count;
void snd_tick(void) { tick_count++; }
void snd_glitch(void) { tick_count++; }
int guide_target(int *pg, int *e) { (void)pg; (void)e; return 0; }
void menu_key_for(int pg, int e, char *out) { (void)pg; (void)e; out[0] = 'F'; out[1] = '0'; out[2] = 0; }
void notice(const char *t) { (void)t; }
int sub_has(int kind, int ch) { (void)kind; (void)ch; return 0; }
int sub_add(int kind, int ch) { (void)kind; (void)ch; return 0; }
void sub_clear(void) {}
void sug_refresh(unsigned now) { (void)now; }
int sug_rule_target(int rule, int *pg, int *e) { (void)rule; (void)pg; (void)e; return 0; }
void guide_target_set(int pg, int e, unsigned now, unsigned ttl) { (void)pg; (void)e; (void)now; (void)ttl; }
int hint_blocked(int owner) { (void)owner; return 0; }
int guide_load_kv(const char *k, unsigned v) { (void)k; (void)v; return 0; }
char *guide_settings(char *p) { return p; }

static int clip8(int v) { return v < -127 ? -127 : v > 127 ? 127 : v; }

static void gen(int c, const char *spec, int sigma)
{
    char kind[16];
    double a[6] = {0};
    int n = 0;
    const char *p = spec;
    int k = 0;
    while (*p && *p != ':' && k < 15) kind[k++] = *p++;
    kind[k] = 0;
    while (*p == ':' && n < 6) { p++; a[n++] = atof(p); while (*p && *p != ':') p++; }
    for (int i = 0; i < NSAMP; i++) {
        double v = 0;
        int t = i - CENTER;
        if (!strcmp(kind, "sq")) {
            int P = (int)a[0], hi_w = (int)(a[0] * a[1] / 100.0), rise = (int)a[2];
            int ph = ((t % P) + P) % P;
            double lo = a[3], hi = a[4];
            double f = ph < rise ? (double)ph / (rise ? rise : 1) : ph < hi_w ? 1 : ph < hi_w + rise ? 1.0 - (double)(ph - hi_w) / (rise ? rise : 1) : 0;
            v = lo + (hi - lo) * f;
        } else if (!strcmp(kind, "sine")) {
            double ph = 2 * 3.14159265358979 * t / a[0];
            v = (a[1] + a[2]) / 2 + (a[2] - a[1]) / 2 * -__builtin_cos(ph + 3.14159265 / 2 * 0 + 3.14159265);
        } else if (!strcmp(kind, "burst")) {
            int P = (int)a[0], cyc = (int)a[1], start = (int)a[2];
            int rel = i - start;
            v = a[3];
            if (rel >= 0 && rel < P * cyc) v = (rel % P) < P / 2 ? a[4] : a[3];
        } else if (!strcmp(kind, "glitch")) {
            int P = (int)a[0], pos = (int)a[3], w = (int)a[4];
            int ph = ((t % P) + P) % P;
            v = ph < P / 2 ? a[2] : a[1];
            if (i >= pos && i < pos + w) v = a[2];
        } else if (!strcmp(kind, "dc")) v = a[0];
        if (sigma) v += (rand() % (2 * sigma + 1)) - sigma;
        smp[c][i] = (signed char)clip8((int)(v >= 0 ? v + 0.5 : v - 0.5));
    }
    if (!strcmp(kind, "none")) { memset(smp[c], 0, NSAMP); }
}

static int tw(int font, const char *s) { (void)font; return 7 * (int)strlen(s); }

int main(int argc, char **argv)
{
    const char *spec[2] = {"none", "none"};
    int ns = 0, steps = 30, sigma = 0, mode = ANN_AUTO, nres = 0;
    struct ov_env env;
    memset(&env, 0, sizeof env);
    const char *dump = 0;
    int tour = 0, gw = 640, gh = 400, late_step = -1;
    struct ov_rect late = {0, 0, 0, 0};
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "-r") && i + 1 < argc) { struct ov_rect *r = &env.res[nres++]; sscanf(argv[++i], "%d,%d,%d,%d", &r->x, &r->y, &r->w, &r->h); }
        else if (!strcmp(argv[i], "-t")) steps = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-d")) dump = argv[++i];
        else if (!strcmp(argv[i], "-m")) mode = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-n")) sigma = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-T")) tour = 1;
        else if (!strcmp(argv[i], "-g")) sscanf(argv[++i], "%d,%d", &gw, &gh);
        else if (!strcmp(argv[i], "-R")) sscanf(argv[++i], "%d,%d,%d,%d,%d", &late_step, &late.x, &late.y, &late.w, &late.h);
        else if (!strcmp(argv[i], "-c")) g_cursor = 1;
        else if (!strcmp(argv[i], "-A")) auto_level = atoi(argv[++i]);
        else if (ns < 2) spec[ns++] = argv[i];
    }
    srand(7);
    ch_on[1] = strcmp(spec[1], "none") != 0;
    for (int c = 0; c < 2; c++) gen(c, spec[c], sigma);
    env.gx = 14; env.gy = 36; env.gw = gw; env.gh = gh; env.blk = 8; env.ppc = 2; env.zero_y = gh / 2;
    env.zq10[0] = env.zq10[1] = env.zq10[2] = 1024;
    env.nsamp = NSAMP; env.center = CENTER; env.ch_on[0] = 1; env.ch_on[1] = ch_on[1];
    env.smp[0] = smp[0]; env.smp[1] = smp[1]; env.nres = nres; env.cursors = g_cursor;
    env.text_w = tw; env.font_s = 1; env.font_xs = 0; env.font_l = 3; env.h_s = 12; env.h_xs = 10; env.h_l = 19;
    overlay_init();
    annotate_mode = mode; tips_on = 1; tour_badge_on = 1;
    overlay_set_full(CENTER - gw * 5 / 2, gw * 5);
    for (int c = 0; c < 2; c++) { mr[c].n = 0; mr[c].f_ok = 0; }
    insight_reset();
    int pvs = -1, pvn = -1;
    unsigned pbits = 0;
    for (int s = 0; s < steps; s++) {
        g_ms += 100;
        insight_on_record(0);
        env.now_ms = g_ms; env.sig = 1; env.idle_ms = 5000;
        if (s == late_step) { env.res[env.nres++] = late; env.sig = 2; }
        else if (late_step >= 0 && s > late_step) { env.sig = 2; }
        if (tour && s == steps / 2) { printf("TOUR_START %d avail %d\n", tour_start(), tour_available()); }
        tour_poll(g_ms, 5000, 0);
        tips_poll(g_ms, 5000, 0);
        overlay_update(&env);
        int vs0, vn0;
        overlay_view(&vs0, &vn0);
        if (vs0 != pvs || vn0 != pvn) { printf("VIEWCHG %d %d %d\n", s, vs0, vn0); pvs = vs0; pvn = vn0; }
        if (tips_seen_bits() != pbits) { pbits = tips_seen_bits(); printf("TIPBIT %d %u\n", s, pbits); }
        if (s == steps - 2 && late_step < 0) { const struct ov_state *o2 = overlay_get(); printf("PLANS_BEFORE_LAST %u\n", o2->plans); }
    }
    const struct ins_set *is = insight_get();
    for (int c = 0; c < 2; c++) {
        const struct ins_chan *ci = &is->ch[c];
        printf("CH %d valid %d flat %d digital %d clipped %d lo %d hi %d lvl_lo %d lvl_hi %d mid %d pp %d noise10 %d edges %d\n", c, ci->valid, ci->flat, ci->digital, ci->clipped, ci->lo, ci->hi, ci->lvl_lo, ci->lvl_hi, ci->mid, ci->pp, ci->noise_x10, ci->nedges);
    }
    for (int i = 0; i < is->n; i++) {
        const struct ins_feat *f = &is->f[i];
        printf("FEAT %s ch %d conf %d flags %d value %lld unc %u x0 %d x1 %d y %d y2 %d stable %u aux %u\n", insight_name(f->kind), f->ch, f->conf, f->flags, f->value, f->unc, f->x0, f->x1, f->y, f->y2, f->stable_ms, f->aux);
    }
    const struct ov_state *ov = overlay_get();
    for (int i = 0; i < ov->nprim; i++) {
        const struct ov_prim *p = &ov->p[i];
        printf("PRIM type %d col %d key %d prio %d x %d y %d w %d h %d dashed %d text %s\n", p->type, p->col, p->key, p->prio, p->x, p->y, p->w, p->h, p->dashed, p->text);
    }
    for (int c = 0; c < 2; c++) printf("XF %d y0 %d y1 %d y2 %d\n", c, overlay_ymap(c, 100), overlay_ymap(c, 200), overlay_ymap(c, 300));
    printf("OV overlap %d dropped %d plans %u sep %d lines %d\n", ov->overlap_px, ov->dropped, ov->plans, ov->sep_active, overlay_lines_active());
    printf("COST insight %u max %u overlay %u max %u\n", insight_cost_us(), insight_cost_max_us(), ov->cost_us, ov->cost_max_us);
    printf("TIPS %u\n", tips_seen_bits());
    printf("TICKS %d\n", tick_count);
    int vs, vn; overlay_view(&vs, &vn); printf("VIEW %d %d\n", vs, vn);
    if (dump) { FILE *f = fopen(dump, "wb"); fwrite(smp, 1, sizeof smp, f); fclose(f); }
    return 0;
}
