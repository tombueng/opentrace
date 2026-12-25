/* Named setup snapshots A and B (docs/setups.md): time base and trigger (struct cfg) saved under a name taken from the signal ("10.0 kHz SQUARE"),
 * loaded, or swapped. Restored via cfg_apply_payload() (link command 0x70); the vertical / analog stage is not part of a snapshot and never written here.
 * Menu: Acquire page entries SNAP_E0 .. +2; link command 0x6e op 13; settings snaa0 .. snab3 (name packed into snan*). */
#include "otd.h"
#include "insight.h"

#define NAMEL 20
struct snap { unsigned char used; struct cfg c; char name[NAMEL]; };
static struct snap sn[2];
static int cur_slot = -1;                                          /* slot last saved or loaded: SWAP stores into it and loads the other */

int snap_used(int s) { return s >= 0 && s < 2 && sn[s].used; }
const char *snap_name(int s) { return snap_used(s) ? sn[s].name : ""; }
int snap_current(void) { return cur_slot; }

static void make_name(char *out, const struct cfg *c)
{
    const struct mres *m = meas_get(0);
    char *p = out;
    for (int i = 0; i < NAMEL; i++) out[i] = 0;                       /* clear the rest of an earlier, longer name */
    if (m->f_ok && m->n >= 8) {
        char v[24];
        const char *u = meas_fmt_freq(v, m->f_mhz, 3);
        p = put_str(p, v); *p++ = ' '; p = put_str(p, u); *p++ = ' ';
        p = put_str(p, m->shape == 1 ? "SINE" : m->shape == 2 ? "SQUARE" : "SIGNAL");
    } else { p = put_time_ns(p, tb_ps(c->tb) / 1000ULL); p = put_str(p, "/div"); }
    *p = 0;
    out[NAMEL - 1] = 0;
}

int snap_differs(int s)                                            /* saved setup differs from the present one */
{
    if (!snap_used(s)) return 0;
    const struct cfg *a = &sn[s].c;
    return a->tb != cfg.tb || a->slope != cfg.slope || a->level != cfg.level || a->autotrig != cfg.autotrig || a->trig_type != cfg.trig_type ||
           (a->trig_type != TRIG_EDGE && (a->pulse_neg != cfg.pulse_neg || a->pulse_when != cfg.pulse_when || a->pulse_time_ns != cfg.pulse_time_ns));
}

void snap_save(int s)
{
    if (s < 0 || s > 1) return;
    sn[s].c = cfg; sn[s].used = 1;
    make_name(sn[s].name, &cfg);
    cur_slot = s;
    char t[48], *p = put_str(t, "setup "); *p++ = (char)('A' + s); p = put_str(p, " saved: "); p = put_str(p, sn[s].name); *p = 0;
    notice(t);
    sug_force();
    settings_save();
}

int snap_load(int s)                                               /* 0 loaded, -1 empty slot, else the error of cfg_configure */
{
    if (!snap_used(s)) { notice("setup is empty: save first"); return -1; }
    auto_touch();                                               /* a stored setup replaces time base and trigger */
    const struct cfg *c = &sn[s].c;
    unsigned char pl[19] = {(unsigned char)c->tb, (unsigned char)c->slope, (unsigned char)c->level, (unsigned char)(c->level >> 8), 0xFF, 0xFF,
                            (unsigned char)c->autotrig, CFG_KEEP8, 0xFF, 0xFF, 0xFF, 0xFF, (unsigned char)c->trig_type, (unsigned char)c->pulse_neg, (unsigned char)c->pulse_when,
                            (unsigned char)c->pulse_time_ns, (unsigned char)(c->pulse_time_ns >> 8), (unsigned char)(c->pulse_time_ns >> 16), (unsigned char)(c->pulse_time_ns >> 24)};
    int r = cfg_apply_payload(pl, (int)sizeof pl);              /* as link command 0x70: sensitivity, run mode and sleep time are kept */
    if (r) { notice("setup could not be applied"); return r; }
    cur_slot = s;
    char t[48], *p = put_str(t, "setup "); *p++ = (char)('A' + s); p = put_str(p, " loaded: "); p = put_str(p, sn[s].name); *p = 0;
    notice(t);
    sug_force();
    settings_save();
    return 0;
}

int snap_swap(void)                                                /* edits go back into the setup being left, the other is loaded; an empty other slot takes the present setup; 0 or the load error */
{
    if (!sn[0].used && !sn[1].used) { snap_save(0); return 0; }            /* first use: this is setup A */
    if (cur_slot < 0) {                                                    /* present setup unknown: overwrite nothing, load B (A if B is empty) */
        int to = sn[1].used ? 1 : 0;
        return snap_load(to);
    }
    int from = cur_slot, to = 1 - from;
    if (!sn[to].used) { snap_save(to); return 0; }                         /* other slot empty: the present setup is saved into it */
    snap_save(from);
    int r = snap_load(to);
    if (!r) { char t[48], *p = put_str(t, "setup "); *p++ = (char)('A' + from); p = put_str(p, " updated, "); *p++ = (char)('A' + to); p = put_str(p, " loaded"); *p = 0; notice(t); }
    return r;
}

/* menu (Acquire page entries SNAP_E0 .. SNAP_E0 + 2) */
int snap_menu_item(int i, const char **label, char *value, int *state)
{
    if (i == 2) {
        *label = "SWAP A/B";
        put_str(value, cur_slot == 0 ? "A -> B" : cur_slot == 1 ? "B -> A" : "start");
        *state = snap_used(0) || snap_used(1) ? 0 : 2; return 1;
    }
    if (i != 0 && i != 1) return 0;
    *label = i ? "SETUP B" : "SETUP A";
    if (snap_used(i)) { put_str(value, sn[i].name); *state = cur_slot == i ? 1 : 0; }
    else { put_str(value, "empty"); *state = 2; }
    return 1;
}
static int arm_slot = -1; static unsigned arm_t;                     /* value mode: right turn arms "overwrite", next click does it */
void snap_menu_press(int i)                                        /* click: load a saved setup, save into an empty one */
{
    if (i == 2) snap_swap();
    else if (!snap_used(i)) { arm_slot = -1; snap_save(i); }
    else snap_load(i);
}
void snap_menu_commit(int i)                                       /* click ending value mode: saves if a right turn armed the overwrite */
{
    if (i >= 0 && i < 2 && arm_slot == i && os_now_ms() - arm_t < 8000u) snap_save(i);
    arm_slot = -1;
}
void snap_menu_step(int i, int dir)                                /* value mode: left = load (once), right = arm overwrite; saving only on click */
{
    if (i == 2) { snap_swap(); return; }
    if (dir < 0) { arm_slot = -1; if (cur_slot != i || snap_differs(i)) snap_load(i); }
    else if (snap_used(i)) { arm_slot = i; arm_t = os_now_ms(); char t[48], *p = put_str(t, "click: overwrite setup "); *p++ = (char)('A' + i); *p = 0; notice(t); }
}

/* link command 0x6e op 13: [13, cmd, slot]: cmd 0 save, 1 load, 2 swap, 3 query; reply: result, current slot (255 none), then per slot: used, name (20) */
int snap_link(const unsigned char *p, int n, unsigned char *out)
{
    int cmd = n > 1 ? p[1] : 3, s = n > 2 ? p[2] : 0, r = 0;
    if (cmd <= 1 && s > 1) r = 1;
    else if (cmd == 0) snap_save(s);
    else if (cmd == 1) r = snap_load(s) ? 2 : 0;
    else if (cmd == 2) r = snap_swap() ? 2 : 0;
    else if (cmd != 3) r = 1;
    unsigned char *o = out;
    *o++ = (unsigned char)r; *o++ = (unsigned char)(cur_slot < 0 ? 255 : cur_slot);
    for (int k = 0; k < 2; k++) { *o++ = sn[k].used; for (int i = 0; i < NAMEL; i++) *o++ = (unsigned char)(sn[k].used ? sn[k].name[i] : 0); }
    return (int)(o - out);
}

/* settings.cfg: per slot snaX0 = used | tb << 1 | slope << 7 | auto << 8 | type << 9 | neg << 12 | when << 13, snaX1 = level + 32768, snaX2 = sens,
 * snaX3 = pulse time, snaX4 .. snaX8 = the name, four characters each */
char *snap_settings(char *p)
{
    for (int s = 0; s < 2; s++) {
        if (!sn[s].used) continue;
        const struct cfg *c = &sn[s].c;
        unsigned v[4] = {1u | (unsigned)c->tb << 1 | (unsigned)c->slope << 7 | (unsigned)c->autotrig << 8 | (unsigned)c->trig_type << 9 | (unsigned)c->pulse_neg << 12 | (unsigned)c->pulse_when << 13,
                         (unsigned)(c->level + 32768), c->sens, c->pulse_time_ns};
        for (int k = 0; k < 4; k++) { p = put_str(p, s ? "snab" : "snaa"); *p++ = (char)('0' + k); *p++ = '='; p = put_uint(p, v[k]); *p++ = '\n'; }
        for (int k = 0; k < 5; k++) {
            unsigned w = 0;
            for (int i = 0; i < 4; i++) w |= (unsigned)(unsigned char)sn[s].name[k * 4 + i] << (8 * i);
            p = put_str(p, s ? "snab" : "snaa"); *p++ = (char)('4' + k); *p++ = '='; p = put_uint(p, w); *p++ = '\n';
        }
    }
    p = put_str(p, "snapcur="); p = put_uint(p, (unsigned)(cur_slot + 1)); *p++ = '\n';
    return p;
}
int snap_load_kv(const char *k, unsigned v)
{
    if (str_eq(k, "snapcur")) { cur_slot = v <= 2 ? (int)v - 1 : -1; return 1; }
    if (k[0] != 's' || k[1] != 'n' || k[2] != 'a' || (k[3] != 'a' && k[3] != 'b') || k[4] < '0' || k[4] > '8' || k[5]) return 0;
    int s = k[3] == 'b', i = k[4] - '0';
    struct snap *a = &sn[s];
    if (i == 0) {
        a->used = (unsigned char)(v & 1);
        a->c.pulse_time_ns = PULSE_MIN_NS;                                              /* missing snaX3 line: shortest time instead of 0 */
        a->c.tb = (int)(v >> 1 & 63); a->c.slope = (int)(v >> 7 & 1); a->c.autotrig = (int)(v >> 8 & 1); a->c.trig_type = (int)(v >> 9 & 7);
        a->c.pulse_neg = (int)(v >> 12 & 1); a->c.pulse_when = (int)(v >> 13 & 3);
        if (a->c.trig_type != TRIG_EDGE && a->c.trig_type != TRIG_PULSE && a->c.trig_type != TRIG_OVERTIME) a->used = 0;
        if (a->c.tb < 9 || a->c.tb > 31) a->used = 0;                                   /* damaged line: slot stays empty */
    }
    else if (i == 1) { a->c.level = (int)v - 32768; if (a->c.level < -1000 || a->c.level > 1000) a->used = 0; }   /* range cfg_apply_payload accepts */
    else if (i == 2) a->c.sens = v;
    else if (i == 3) a->c.pulse_time_ns = v < PULSE_MIN_NS ? PULSE_MIN_NS : v > PULSE_MAX_NS ? PULSE_MAX_NS : v;
    else for (int j = 0; j < 4; j++) a->name[(i - 4) * 4 + j] = (char)(v >> (8 * j) & 255);
    a->name[NAMEL - 1] = 0;
    return 1;
}
