/* Device profile check, see profile.h. Reads only; nothing in this file writes to the hardware. */
#include "platform.h"
#include "hw.h"
#include "profile.h"
#include "sha256.h"

struct prof prof = {PROF_UNCHECKED, PR_NO_PROFILE, 0, 0, 0, 0, "", "", "profile not checked yet", ""};

#define FILE_BUF 16384                       /* /i2c.log is 8 KB and its option lines sit in the second half */
static char fbuf[FILE_BUF + 1];              /* one file at a time; wiped after every use (the EEPROM text holds a serial number: it is never kept) */
static char pbuf[FILE_BUF + 1];              /* the profile file */
static long plen;

static int slen(const char *s) { int n = 0; while (s[n]) n++; return n; }
static int seq(const char *a, const char *b) { while (*a && *a == *b) { a++; b++; } return *a == *b; }
static int sprefix(const char *s, const char *pre) { while (*pre) { if (*s++ != *pre++) return 0; } return 1; }
static void wipe(char *b, long n) { for (long i = 0; i < n; i++) b[i] = 0; }

static void setstr(char *d, int n, const char *s)                       /* copy, printable ASCII only, always terminated */
{
    int i = 0;
    for (; s[i] && i < n - 1; i++) d[i] = (s[i] >= 32 && s[i] < 127) ? s[i] : '?';
    d[i] = 0;
}
static char *app(char *q, const char *end, const char *s) { while (*s && q < end - 1) *q++ = *s++; *q = 0; return q; }
static char *appu(char *q, const char *end, unsigned v)
{
    char t[12]; int n = 0;
    do { t[n++] = (char)('0' + v % 10); v /= 10; } while (v && n < 11);
    while (n && q < end - 1) *q++ = t[--n];
    *q = 0;
    return q;
}
static char *apph(char *q, const char *end, unsigned v, int digits)
{
    for (int i = digits - 1; i >= 0 && q < end - 1; i--) *q++ = "0123456789abcdef"[(v >> (4 * i)) & 15];
    *q = 0;
    return q;
}

static const char *find(const char *s, long n, const char *needle)
{
    int m = slen(needle);
    for (long i = 0; i + m <= n; i++) {
        int k = 0;
        while (k < m && s[i + k] == needle[k]) k++;
        if (k == m) return s + i;
    }
    return 0;
}

static const char *devpath(const char *p, char *buf, int n)
{
#ifdef HOST
    const char *root = os_getenv("OTD_DEVROOT");                         /* tests: a directory plays the scope; the ARM build never looks at the environment */
    if (root) { char *q = app(buf, buf + n, root); app(q, buf + n, p); return buf; }
#else
    (void)buf; (void)n;
#endif
    return p;
}
static long rdfile(const char *path, char *b, long cap)                  /* bytes read, -1 if the file cannot be read; b is terminated */
{
    char pb[200];
    long r = os_read_at(devpath(path, pb, sizeof pb), 0, b, cap);
    if (r < 0) { b[0] = 0; return -1; }
    b[r] = 0;
    return r;
}
static int file_sha256(const char *path, char *hex)                       /* 1 and the 64 hex digits; 0 if the file cannot be read */
{
    char pb[200];
    const char *rp = devpath(path, pb, sizeof pb);
    static unsigned char blk[1024];
    struct sha256 c;
    sha256_init(&c);
    unsigned off = 0;
    for (;;) {
        long r = os_read_at(rp, off, blk, sizeof blk);
        if (r < 0) return 0;
        if (r == 0) break;
        sha256_update(&c, blk, (unsigned)r);
        off += (unsigned)r;
    }
    unsigned char h[32];
    sha256_final(&c, h);
    for (int i = 0; i < 32; i++) { hex[2 * i] = "0123456789abcdef"[h[i] >> 4]; hex[2 * i + 1] = "0123456789abcdef"[h[i] & 15]; }
    hex[64] = 0;
    return off > 0;
}
static long fsize(const char *path)
{
    char pb[200];
    return os_file_size(devpath(path, pb, sizeof pb));
}

/* JSON: the value of a dotted path ("match.eeprom.pcb") as text */
static const char *ws(const char *p, const char *e) { while (p < e && (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r')) p++; return p; }
static const char *skip_str(const char *p, const char *e)               /* p at the opening quote */
{
    p++;
    while (p < e && *p != '"') { if (*p == '\\' && p + 1 < e) p++; p++; }
    return p < e ? p + 1 : e;
}
static const char *skip_val(const char *p, const char *e)
{
    p = ws(p, e);
    if (p >= e) return e;
    if (*p == '"') return skip_str(p, e);
    if (*p == '{' || *p == '[') {
        int d = 0;
        while (p < e) {
            if (*p == '"') { p = skip_str(p, e); continue; }
            if (*p == '{' || *p == '[') d++;
            else if (*p == '}' || *p == ']') { d--; if (d == 0) return p + 1; }
            p++;
        }
        return e;
    }
    while (p < e && *p != ',' && *p != '}' && *p != ']' && *p != ' ' && *p != '\n' && *p != '\r' && *p != '\t') p++;
    return p;
}
/* 1: found a scalar (string without quotes, or the literal text of a number / true / false), 2: found an object (out empty), 0: not there */
static int jget(const char *path, char *out, int on)
{
    const char *p = pbuf, *e = pbuf + plen;
    out[0] = 0;
    p = ws(p, e);
    if (p >= e || *p != '{') return 0;
    for (;;) {
        char comp[28]; int cn = 0;
        while (*path && *path != '.' && cn < 27) comp[cn++] = *path++;
        comp[cn] = 0;
        int last = *path == 0;
        if (!last) path++;
        p = ws(p + 1, e);                                                 /* inside the object */
        int hit = 0;
        while (p < e && *p != '}') {
            if (*p != '"') return 0;
            const char *k = p + 1, *ke = skip_str(p, e);
            int same = (int)(ke - 1 - k) == cn;
            for (int i = 0; same && i < cn; i++) if (k[i] != comp[i]) same = 0;
            p = ws(ke, e);
            if (p >= e || *p != ':') return 0;
            p = ws(p + 1, e);
            if (same) { hit = 1; break; }
            p = ws(skip_val(p, e), e);
            if (p < e && *p == ',') p = ws(p + 1, e);
        }
        if (!hit) return 0;
        if (last) {
            if (p >= e) return 0;
            if (*p == '{') return 2;
            if (*p == '"') {
                int i = 0;
                for (const char *q = p + 1; q < e && *q != '"' && i < on - 1; q++) out[i++] = (*q == '\\' && q + 1 < e) ? *++q : *q;
                out[i] = 0;
                return 1;
            }
            const char *v = skip_val(p, e);
            int i = 0;
            for (const char *q = p; q < v && i < on - 1; q++) out[i++] = *q;
            out[i] = 0;
            return i ? 1 : 0;
        }
        if (*p != '{') return 0;
    }
}

struct det {
    char dst_type[16], dst_file[16], soft[32], hardware[32], processor[40], kernel[24];
    char pcb[10], lcd[10], front[10], buf[10];
    long rbf, cal;
    int fb_w, fb_h, fb_bpp;
    char fpga[8];
    char rbf_sha[65];
};
static struct det D;

/* "[name]value" or "[name]" + the value on the next line */
static void inf_val(const char *s, long n, const char *name, char *out, int on)
{
    char key[40]; char *q = key;
    q = app(q, key + sizeof key, "["); q = app(q, key + sizeof key, name); app(q, key + sizeof key, "]");
    out[0] = 0;
    const char *p = find(s, n, key);
    if (!p) return;
    p += slen(key);
    const char *e = s + n;
    while (p < e && (*p == ' ' || *p == '\t')) p++;
    if (p < e && (*p == '\n' || *p == '\r' || *p == 0)) { while (p < e && (*p == '\n' || *p == '\r' || *p == ' ')) p++; }
    int i = 0;
    while (p < e && *p >= 32 && *p < 127 && i < on - 1) out[i++] = *p++;
    while (i > 0 && out[i - 1] == ' ') i--;
    out[i] = 0;
}
static void eeprom_val(const char *s, long n, const char *name, char *out, int on)       /* only the four option lines are ever looked at: the serial number is not */
{
    char key[16]; char *q = app(key, key + sizeof key, "[");
    q = app(q, key + sizeof key, name); app(q, key + sizeof key, "]");
    out[0] = 0;
    const char *p = find(s, n, key);
    if (!p) return;
    p += slen(key);
    while (p < s + n && (*p == ' ' || *p == '\t')) p++;
    int i = 0;
    while (p < s + n && *p > ' ' && *p < 127 && i < on - 1) out[i++] = *p++;
    out[i] = 0;
}
static void line_val(const char *s, long n, const char *name, char *out, int on)         /* "Name<tab>: value" at the start of a line */
{
    out[0] = 0;
    int m = slen(name);
    for (long i = 0; i + m < n; i++) {
        if ((i == 0 || s[i - 1] == '\n') && sprefix(s + i, name)) {
            const char *p = s + i + m, *e = s + n;
            while (p < e && (*p == ' ' || *p == '\t')) p++;
            if (p >= e || *p != ':') continue;
            p++;
            while (p < e && *p == ' ') p++;
            int k = 0;
            while (p < e && *p >= 32 && *p < 127 && k < on - 1) out[k++] = *p++;
            out[k] = 0;
            return;
        }
    }
}
static int to_int(const char *s)
{
    int v = 0, any = 0;
    while (*s >= '0' && *s <= '9') { v = v * 10 + (*s++ - '0'); any = 1; }
    return any ? v : -1;
}

static void read_device(void)
{
    long n;
    char t[40];
    if ((n = rdfile("/sys.inf", fbuf, 1024)) > 0) {
        inf_val(fbuf, n, "DST type", t, sizeof t);
        int ok = slen(t) == 8 && t[0] == 'd' && t[1] == 's' && t[2] == 't' && t[7] == 'b';
        for (int i = 3; ok && i < 7; i++) if (t[i] < '0' || t[i] > '9') ok = 0;
        if (ok) setstr(D.dst_type, sizeof D.dst_type, t);
        inf_val(fbuf, n, "soft version", D.soft, sizeof D.soft);
    }
    wipe(fbuf, FILE_BUF);
    if ((n = rdfile("/proc/cpuinfo", fbuf, 2000)) > 0) {
        line_val(fbuf, n, "Hardware", D.hardware, sizeof D.hardware);
        line_val(fbuf, n, "Processor", D.processor, sizeof D.processor);
    }
    if ((n = rdfile("/proc/version", fbuf, 300)) > 0) {
        const char *p = find(fbuf, n, "Linux version ");
        if (p) { p += 14; int i = 0; while (*p > ' ' && i < (int)sizeof D.kernel - 1) D.kernel[i++] = *p++; D.kernel[i] = 0; }
    }
    wipe(fbuf, FILE_BUF);
    if ((n = rdfile("/i2c.log", fbuf, FILE_BUF)) > 0) {
        eeprom_val(fbuf, n, "pcb", D.pcb, sizeof D.pcb);
        eeprom_val(fbuf, n, "lcd", D.lcd, sizeof D.lcd);
        eeprom_val(fbuf, n, "front", D.front, sizeof D.front);
        eeprom_val(fbuf, n, "buf", D.buf, sizeof D.buf);
    }
    wipe(fbuf, FILE_BUF);
    D.rbf = fsize("/dn.rbf");
    D.cal = fsize("/param/sav/chk1kb_091023");
    if ((n = rdfile("/sys/class/graphics/fb0/virtual_size", fbuf, 40)) > 0) { D.fb_w = to_int(fbuf); const char *c = fbuf; while (*c && *c != ',') c++; D.fb_h = *c ? to_int(c + 1) : -1; }
    else { D.fb_w = D.fb_h = -1; }
    D.fb_bpp = rdfile("/sys/class/graphics/fb0/bits_per_pixel", fbuf, 40) > 0 ? to_int(fbuf) : -1;
    wipe(fbuf, FILE_BUF);
    {
        char names[16 * 64], rp[200];                                       /* the type file in the root directory: an empty file /dstNNNNb */
        int cnt = os_listdir(devpath("/", rp, sizeof rp), names, 16, 64);
        for (int i = 0; i < cnt; i++) {
            const char *nm = names + i * 16;
            if (nm[0] == 'd' && nm[1] == 's' && nm[2] == 't' && slen(nm) == 8 && nm[7] == 'b') setstr(D.dst_file, sizeof D.dst_file, nm);
        }
    }
}

static void make_summary(void)
{
    char *q = prof.sum; const char *end = prof.sum + sizeof prof.sum;
    prof.sum[0] = 0;
    q = app(q, end, D.dst_type[0] ? D.dst_type : "?");
    q = app(q, end, " sw "); q = app(q, end, D.soft[0] ? D.soft : "?");
    q = app(q, end, " kernel "); q = app(q, end, D.kernel[0] ? D.kernel : "?");
    q = app(q, end, " board "); q = app(q, end, D.hardware[0] ? D.hardware : "?");
    q = app(q, end, " pcb "); q = app(q, end, D.pcb[0] ? D.pcb : "?");
    q = app(q, end, " lcd "); q = app(q, end, D.lcd[0] ? D.lcd : "?");
    q = app(q, end, " front "); q = app(q, end, D.front[0] ? D.front : "?");
    q = app(q, end, " buf "); q = app(q, end, D.buf[0] ? D.buf : "?");
    q = app(q, end, " rbf "); if (D.rbf >= 0) q = appu(q, end, (unsigned)D.rbf); else q = app(q, end, "?");
    q = app(q, end, " cal "); if (D.cal >= 0) q = appu(q, end, (unsigned)D.cal); else q = app(q, end, "?");
    q = app(q, end, " fb "); if (D.fb_w >= 0) { q = appu(q, end, (unsigned)D.fb_w); q = app(q, end, "x"); q = appu(q, end, (unsigned)D.fb_h); q = app(q, end, "x"); q = appu(q, end, (unsigned)D.fb_bpp); } else q = app(q, end, "?");
    (void)q;
    unsigned char h[32];
    sha256(prof.sum, (unsigned)slen(prof.sum), h);
    prof.fp = (unsigned)h[0] << 24 | (unsigned)h[1] << 16 | (unsigned)h[2] << 8 | h[3];
}

static void set_state(int s, int reason, const char *why)
{
    prof.state = s; prof.reason = reason;
    setstr(prof.why, sizeof prof.why, why);
    hw_locked = s != PROF_SUPPORTED;                                         /* the one switch every hardware writer looks at (hw.h) */
}
static void fail(int s, int reason, const char *what, const char *have, const char *want)
{
    char t[200]; char *q = t; const char *end = t + sizeof t;
    q = app(q, end, what);
    if (!have || !have[0]) app(q, end, " not readable");
    else { q = app(q, end, ": "); q = app(q, end, have); q = app(q, end, " (profile: "); q = app(q, end, want); app(q, end, ")"); }
    set_state(s, reason, t);
}
/* 1 equal; else the state is set and 0 */
static int need_str(int s, int reason, const char *path, const char *what, const char *have)
{
    char want[80];
    if (!jget(path, want, sizeof want)) return 1;                           /* the profile does not list this field: nothing to compare */
    if (have[0] && seq(have, want)) return 1;
    fail(s, reason, what, have, want);
    return 0;
}
static int need_num(int s, int reason, const char *path, const char *what, long have)
{
    char want[24];
    if (!jget(path, want, sizeof want)) return 1;
    long w = to_int(want);
    if (have >= 0 && have == w) return 1;
    char hs[16]; if (have >= 0) { char *q = appu(hs, hs + sizeof hs, (unsigned)have); (void)q; } else hs[0] = 0;
    fail(s, reason, what, hs, want);
    return 0;
}

void prof_detect(void)
{
    char v[64];
    prof.state = PROF_UNCHECKED;
#ifdef HOST
    if (!os_getenv("OTD_DEVROOT")) {                                        /* the simulator is no device */
        setstr(prof.id, sizeof prof.id, "simulator"); setstr(prof.name, sizeof prof.name, "Simulator");
        prof.analog_ok = 1; prof.fb_ok = 1;
        set_state(PROF_SUPPORTED, PR_SIM, "");
        return;
    }
#endif
    read_device();
    make_summary();
    prof.fb_ok = D.fb_w == FB_W && D.fb_h == FB_H && D.fb_bpp == 16;
    plen = rdfile("/own/profile.json", pbuf, FILE_BUF);
    if (plen <= 0) { set_state(PROF_UNKNOWN, PR_NO_PROFILE, "no profile file /own/profile.json: run the installer again"); return; }
    if (!jget("schema", v, sizeof v) || !seq(v, "opentrace-profile/1") || !jget("id", prof.id, sizeof prof.id) || !jget("name", prof.name, sizeof prof.name)) {
        set_state(PROF_UNKNOWN, PR_BAD_PROFILE, "the profile file /own/profile.json is not usable");
        return;
    }
    jget("support", v, sizeof v);
    if (!seq(v, "supported") && !seq(v, "experimental")) { set_state(PROF_UNKNOWN, PR_MODEL, "the profile says: no support for this model"); return; }
    jget("analog_writes", v, sizeof v);
    prof.analog_ok = seq(v, "gated");
    /* the platform: if this is not the board of the profile, nothing about the model is looked at */
    if (!D.dst_type[0]) { set_state(PROF_UNKNOWN, PR_PLATFORM, "no type name of the original program (/sys.inf)"); return; }
    if (!need_str(PROF_UNKNOWN, PR_PLATFORM, "platform.cpu_hardware", "board", D.hardware)) return;
    if (jget("platform.cpu_processor_prefix", v, sizeof v) && !sprefix(D.processor, v)) { fail(PROF_UNKNOWN, PR_PLATFORM, "CPU", D.processor, v); return; }
    if (!jget("platform.kernel_release_prefix", v, sizeof v) || !D.kernel[0] || !sprefix(D.kernel, v)) { fail(PROF_UNKNOWN, PR_PLATFORM, "kernel", D.kernel, v); return; }
    /* the variant: every value the profile lists must be equal; a value that cannot be read is a difference */
    if (!need_str(PROF_READONLY, PR_VARIANT, "match.dst_type", "type", D.dst_type)) return;
    if (D.dst_file[0] && !seq(D.dst_file, D.dst_type)) { fail(PROF_READONLY, PR_VARIANT, "type file in the root directory", D.dst_file, D.dst_type); return; }
    if (!need_str(PROF_READONLY, PR_VARIANT, "match.soft_version", "software version", D.soft)) return;
    if (!need_str(PROF_READONLY, PR_VARIANT, "match.eeprom.pcb", "EEPROM pcb", D.pcb)) return;
    if (!need_str(PROF_READONLY, PR_VARIANT, "match.eeprom.lcd", "EEPROM lcd", D.lcd)) return;
    if (!need_str(PROF_READONLY, PR_VARIANT, "match.eeprom.front", "EEPROM front", D.front)) return;
    if (!need_str(PROF_READONLY, PR_VARIANT, "match.eeprom.buf", "EEPROM buf", D.buf)) return;
    if (!need_num(PROF_READONLY, PR_VARIANT, "match.rbf.size", "FPGA file size", D.rbf)) return;
    {
        char want[72];
        if (jget("match.rbf.sha256", want, sizeof want)) {                  /* the FPGA configuration file itself, not only its size */
            if (!file_sha256("/dn.rbf", D.rbf_sha)) D.rbf_sha[0] = 0;
            if (!need_str(PROF_READONLY, PR_VARIANT, "match.rbf.sha256", "FPGA file hash", D.rbf_sha)) return;
        }
    }
    if (!need_num(PROF_READONLY, PR_VARIANT, "match.calibration_size", "calibration file size", D.cal)) return;
    if (!need_num(PROF_READONLY, PR_VARIANT, "match.display.width", "display width", D.fb_w)) return;
    if (!need_num(PROF_READONLY, PR_VARIANT, "match.display.height", "display height", D.fb_h)) return;
    if (!need_num(PROF_READONLY, PR_VARIANT, "match.display.bits_per_pixel", "display bits per pixel", D.fb_bpp)) return;
    prof.fpga_pending = 1;
    set_state(PROF_READONLY, PR_FPGA, "the FPGA design version was not read");
}

void prof_fpga(unsigned reg13)
{
    if (!prof.fpga_pending) return;                                         /* sim, or an earlier check already failed: nothing to add */
    prof.fpga_pending = 0;
    char have[8], *q = have; q = app(q, have + sizeof have, "0x"); apph(q, have + sizeof have, reg13 & 0xffffu, 4);
    setstr(D.fpga, sizeof D.fpga, have);
    char want[16];
    if (jget("match.fpga_design", want, sizeof want) && !seq(want, have)) { fail(PROF_READONLY, PR_FPGA, "FPGA design", have, want); return; }
    if (!jget("match.fpga_design", want, sizeof want)) { set_state(PROF_READONLY, PR_FPGA, "the profile does not name the FPGA design"); return; }
    set_state(PROF_SUPPORTED, PR_OK, "");
}

int prof_locked(void) { return prof.state != PROF_SUPPORTED; }
int prof_analog_ok(void) { return prof.state == PROF_SUPPORTED && prof.analog_ok; }
int prof_exit_code(void) { return prof.state == PROF_SUPPORTED ? 0 : prof.state == PROF_READONLY ? PROF_EXIT_READONLY : PROF_EXIT_UNKNOWN; }
const char *prof_state_name(void) { return prof.state == PROF_SUPPORTED ? "supported" : prof.state == PROF_READONLY ? "readonly" : prof.state == PROF_UNKNOWN ? "unknown" : "unchecked"; }

int prof_info(unsigned char *o)
{
    unsigned char *p = o;
    *p++ = 0; *p++ = (unsigned char)prof.state; *p++ = (unsigned char)prof.reason;
    for (int i = 0; i < 4; i++) *p++ = (unsigned char)(prof.fp >> (8 * i));
    *p++ = (unsigned char)prof.analog_ok; *p++ = (unsigned char)prof.fb_ok;
    const char *s[4] = {prof.id, prof.name, prof.why, prof.sum};
    for (int k = 0; k < 4; k++) { for (const char *c = s[k]; *c; c++) *p++ = (unsigned char)*c; *p++ = 0; }
    return (int)(p - o);
}

int prof_banner(char *o, int n)
{
    char *q = o; const char *end = o + n;
    o[0] = 0;
    q = app(q, end, prof.state == PROF_READONLY ? "READ-ONLY: this unit differs from its profile" : "UNKNOWN DEVICE: display only");
    if (prof.why[0]) { q = app(q, end, " - "); app(q, end, prof.why); }
    return slen(o);
}
