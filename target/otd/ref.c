/* Reference curves R1 .. R4, each the channel pair (2 x 4064 int8) of one record with its time base.
 * 'Store' takes the shown record (live or history); the link (0x78 REF) can also take a history position or write a curve. Curves live in RAM
 * (4 x 8 KB) and in /own/ref/r1.ref .. r4.ref (32 byte header + both channels): a file is written only on the command (store, last chunk of a write)
 * and deleted by clear, never otherwise (flash wear); files are read once at start. Show / hide is a bit in settings.cfg.
 * The display draws a reference as a thin dim layer behind the live traces, only while its time base equals that of the shown record (ui.c);
 * the mask test (mask.c) takes its tolerance band from one reference. */
#include "otd.h"

#define HDR 32
#define MAGIC 0x3152544Fu                       /* "OTR1" */

struct ref {
    struct ref_info i;
    int wip;                                    /* a transfer from the link is open (0x78 op 6): the curve is not usable yet */
    signed char d[2][NSAMP] __attribute__((aligned(4)));
};
static struct ref refs[REF_N];
static unsigned gen = 1;
static int sel;

unsigned ref_gen(void) { return gen; }
int ref_sel(void) { return sel; }
void ref_sel_next(void) { sel = (sel + 1) % REF_N; }
const struct ref_info *ref_get(int slot) { return slot >= 0 && slot < REF_N ? &refs[slot].i : 0; }
const signed char *ref_samples(int slot, int ch) { return slot >= 0 && slot < REF_N && refs[slot].i.used && (ch == 0 || ch == 1) ? refs[slot].d[ch] : 0; }
int ref_matches(int slot, int tb) { return slot >= 0 && slot < REF_N && refs[slot].i.used && refs[slot].i.tb == tb; }

unsigned ref_used_bits(void) { unsigned b = 0; for (int k = 0; k < REF_N; k++) if (refs[k].i.used) b |= 1u << k; return b; }
unsigned ref_shown_bits(void) { unsigned b = 0; for (int k = 0; k < REF_N; k++) if (refs[k].i.used && refs[k].i.shown) b |= 1u << k; return b; }

void ref_set_shown_bits(unsigned bits)
{
    for (int k = 0; k < REF_N; k++) refs[k].i.shown = refs[k].i.used && ((bits >> k) & 1);
    gen++;
}

long ref_read(int slot, int ch, unsigned off, unsigned char *buf, unsigned n)
{
    if (slot < 0 || slot >= REF_N || (ch != 0 && ch != 1) || off > (unsigned)NSAMP || n > (unsigned)NSAMP - off) return -1;
    if (!refs[slot].i.used) return -2;
    for (unsigned i = 0; i < n; i++) buf[i] = (unsigned char)refs[slot].d[ch][off + i];
    return (long)n;
}

static char *ref_path(char *buf, int slot, const char *ext)
{
    char *p = put_str(buf, os_data_path(3));
    p = put_str(p, "/r");
    *p++ = (char)('1' + slot);
    p = put_str(p, ext);
    *p = 0;
    return buf;
}

static unsigned sum_data(const struct ref *r)
{
    unsigned s = 0;
    for (int c = 0; c < 2; c++) for (int i = 0; i < NSAMP; i++) s = s * 31u + (unsigned char)r->d[c][i];
    return s;
}

static void w16(unsigned char *p, unsigned v) { p[0] = (unsigned char)v; p[1] = (unsigned char)(v >> 8); }
static void w32(unsigned char *p, unsigned v) { w16(p, v & 0xFFFF); w16(p + 2, v >> 16); }
static unsigned r16(const unsigned char *p) { return (unsigned)(p[0] | (p[1] << 8)); }
static unsigned r32(const unsigned char *p) { return r16(p) | (r16(p + 2) << 16); }

static int write_all(long fd, const void *buf, long n)
{
    const char *p = (const char *)buf;
    while (n > 0) {
        long w = os_write(fd, p, n);
        if (w <= 0) return -1;
        p += w; n -= w;
    }
    return 0;
}

/* write to rN.tmp, then rename: a cut file (power loss, disk full) never replaces a good one */
static int ref_save(int slot)
{
    static unsigned char h[HDR];
    char tmp[320], fin[320];
    const struct ref *r = &refs[slot];
    for (int i = 0; i < HDR; i++) h[i] = 0;
    w32(h, MAGIC); w16(h + 4, 1); w16(h + 6, NSAMP);
    h[8] = (unsigned char)r->i.tb; h[9] = (unsigned char)r->i.slope; w16(h + 10, (unsigned)r->i.level & 0xFFFF); w16(h + 12, r->i.sens);
    w32(h + 16, r->i.period_ns); w32(h + 20, r->i.t_ms); w32(h + 24, sum_data(r));
    os_mkdir(os_data_path(3));
    ref_path(tmp, slot, ".tmp"); ref_path(fin, slot, ".ref");
    long fd = os_open(tmp, OS_WR_TRUNC, 0644);
    if (fd < 0) return -1;
    int bad = write_all(fd, h, HDR) || write_all(fd, r->d[0], NSAMP) || write_all(fd, r->d[1], NSAMP);
    os_close(fd);
    if (bad || os_rename(tmp, fin)) { os_unlink(tmp); return -1; }
    return 0;
}

static int ref_load(int slot)
{
    static unsigned char h[HDR];
    char fin[320];
    struct ref *r = &refs[slot];
    ref_path(fin, slot, ".ref");
    long fd = os_open(fin, OS_RDONLY, 0);
    if (fd < 0) return -1;
    long got = 0, n;
    while (got < HDR && (n = os_read(fd, h + got, HDR - got)) > 0) got += n;
    int ok = got == HDR && r32(h) == MAGIC && r16(h + 4) == 1 && r16(h + 6) == (unsigned)NSAMP && h[8] >= 9 && h[8] <= 31;
    for (int c = 0; ok && c < 2; c++) {
        got = 0;
        while (got < NSAMP && (n = os_read(fd, r->d[c] + got, NSAMP - got)) > 0) got += n;
        ok = got == NSAMP;
    }
    char extra;
    if (ok && os_read(fd, &extra, 1) > 0) ok = 0;                             /* longer than it should be: not our file */
    os_close(fd);
    if (ok && sum_data(r) != r32(h + 24)) ok = 0;
    if (!ok) { r->i.used = 0; return -1; }
    r->i.used = 1; r->i.shown = 1; r->i.saved = 1; r->i.tb = h[8]; r->i.slope = h[9];
    r->i.level = (short)r16(h + 10); r->i.sens = r16(h + 12); r->i.period_ns = sample_period_ns(h[8]); r->i.t_ms = r32(h + 20);
    return 0;
}

void ref_init(void)
{
    for (int k = 0; k < REF_N; k++) {
        refs[k].i.used = refs[k].i.shown = refs[k].i.saved = refs[k].wip = 0;
        ref_load(k);
    }
    gen++;
}

static void copy_bytes(signed char *d, const signed char *s, int n) { for (int i = 0; i < n; i++) d[i] = s[i]; }

int ref_store(int slot, int source)
{
    if (slot < 0 || slot >= REF_N || source < 0 || (source > 0xFFFF)) return 1;
    if (source == 0xFFFF) source = hist_view();                                 /* the shown record: a history position or the live record */
    struct ref *r = &refs[slot];
    const signed char *s0, *s1;
    struct ref_info ni;
    for (unsigned i = 0; i < sizeof ni; i++) ((char *)&ni)[i] = 0;
    if (source == 0) {
        s0 = hist_live_rec(0); s1 = hist_live_rec(1);
        if (!s0 || !s1) return 2;
        ni.tb = cfg.tb; ni.slope = cfg.slope; ni.level = cfg.level; ni.sens = cfg.sens;
    } else {
        const struct hmeta *m = hist_meta(source);
        if (!m) return hist_count() ? 1 : 2;
        s0 = hist_samples(source, 0); s1 = hist_samples(source, 1);
        ni.tb = m->tb; ni.slope = m->slope; ni.level = m->level; ni.sens = m->sens;
    }
    copy_bytes(r->d[0], s0, NSAMP); copy_bytes(r->d[1], s1, NSAMP);
    ni.used = 1; ni.shown = 1; ni.period_ns = sample_period_ns(ni.tb); ni.t_ms = os_now_ms();
    r->i = ni; r->wip = 0;
    r->i.saved = ref_save(slot) == 0;
    gen++;
    settings_save();
    mask_ref_changed(slot, 0);
    return r->i.saved ? 0 : 5;
}

int ref_show(int slot, int on)
{
    if (slot < 0 || slot >= REF_N) return 1;
    if (!refs[slot].i.used) return 2;
    refs[slot].i.shown = on != 0;
    gen++;
    settings_save();
    return 0;
}

int ref_clear(int slot)
{
    if (slot < 0 || slot >= REF_N) return 1;
    char fin[320], tmp[320];
    struct ref *r = &refs[slot];
    int was = r->i.used || r->wip;
    r->i.used = r->i.shown = r->i.saved = 0; r->wip = 0;
    if (was || os_file_size(ref_path(fin, slot, ".ref")) >= 0) { os_unlink(ref_path(fin, slot, ".ref")); os_unlink(ref_path(tmp, slot, ".tmp")); }
    gen++;
    settings_save();
    mask_ref_changed(slot, 1);
    return 0;
}

/* transfer from the link: begin (flags bit0: the slot is emptied, tb given), chunks, commit (flags bit1: the curve is usable, shown and saved) */
int ref_write(int slot, int flags, int tb, int ch, unsigned off, unsigned n, const unsigned char *data)
{
    if (slot < 0 || slot >= REF_N || (ch != 0 && ch != 1) || off > (unsigned)NSAMP || n > (unsigned)NSAMP - off) return 1;
    struct ref *r = &refs[slot];
    if (flags & 1) {
        if (tb < 9 || tb > 31) return 1;
        r->i.used = r->i.shown = r->i.saved = 0;
        for (int c = 0; c < 2; c++) for (int i = 0; i < NSAMP; i++) r->d[c][i] = 0;
        r->wip = 1; r->i.tb = tb;
        gen++;
        mask_ref_changed(slot, 1);
    }
    if (!r->wip) return 2;
    for (unsigned i = 0; i < n; i++) r->d[ch][off + i] = (signed char)data[i];
    if (flags & 2) {
        r->wip = 0;
        r->i.used = 1; r->i.shown = 1; r->i.period_ns = sample_period_ns(r->i.tb); r->i.t_ms = os_now_ms();
        r->i.slope = 0; r->i.level = 0; r->i.sens = 0;
        r->i.saved = ref_save(slot) == 0;
        gen++;
        settings_save();
        mask_ref_changed(slot, 0);
        return r->i.saved ? 0 : 5;
    }
    return 0;
}
