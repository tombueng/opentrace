/* Pairing for the shell command of the link: see pairing.h and docs/host_api.md section 11.
 *
 * Security properties (all tested in tools/tests/test_otd_pair.py):
 *  - the allowing is a press of ONE key at the scope (PAIR_KEY). A key code that comes over the link (0x72 UI_KEY, 0x6e op 22) never counts on the device;
 *    only the host build accepts the injected code when a test switches that on (op 0xF2), because a test has no finger.
 *  - the token is 128 bit from /dev/urandom. No source, or too few bytes: nothing is allowed, no weaker source is tried (fail closed).
 *  - the device stores only SHA-256(token), with label and times, in paired.cfg (next to settings.cfg, written through a temporary file and renamed, mode 0600
 *    as far as the system lets). A file that cannot be written: no pairing (fail closed). The token itself is only in RAM between the key press and its
 *    delivery (and wiped 15 s after it, 60 s after the decision at the latest); it is never logged, never shown, never part of a reply other than that delivery.
 *  - the token goes to the client that knows the nonce of the request; the nonce is 128 bit chosen by the client, so a page that did not send it cannot collect the token.
 *  - the check of a token compares the hash with every entry without leaving early (constant time over the table).
 *  - questions: at most one in 10 s, 30 s to answer, three unanswered or refused in a row lock new questions for 5 minutes. A question never stops the measurement:
 *    only the picture (one more layer, ui.c) and the keys are taken. */
#include "otd.h"
#include "pairing.h"
#include "sha256.h"

#define TOKEN_LEN 16
#define NONCE_LEN 16
#define DEVID_LEN 8
#define HASH_LEN 32
#define DAY_S 86400u

#define T_ASK_MS 30000u             /* time to answer the question */
#define T_GAP_MS 10000u             /* at most one question in this time */
#define T_LOCK_MS 300000u           /* lock after FAILS_MAX unanswered or refused questions in a row */
#define FAILS_MAX 3
#define T_DEBOUNCE_MS 700u          /* keys in the first 0.7 s after the question appears are ignored (meant for something else) */
#define T_CONFIRM_MS 15000u         /* REVOKE ALL: confirm within this time */
#define T_KEEP_MS 60000u            /* a token stays in RAM at most this long (15 s after delivery) */
#define T_DELIV_MS 15000u
#define T_LU_RETRY_MS 3600000u      /* retry a failed "last used" write after an hour */

/* status of the reply of op 0 / 1: the first byte */
enum { PC_OK = 0, PC_PENDING = 1, PC_DENIED = 2, PC_TIMEOUT = 3, PC_LOCKED = 4, PC_BUSY = 5, PC_FULL = 6, PC_STORE = 7, PC_NORAND = 8, PC_BAD = 9, PC_UNKNOWN = 10, PC_NOAUTH = 11 };
/* error frame 0xD2 [code][text]: only for a broken AUTH frame. A refused request is answered in the reply of the request itself (see pair_gate). */
enum { AE_BADFRAME = 2 };
#define NOAUTH_TEXT "not authorized (pair first)"

struct pent { unsigned char used; unsigned char hash[HASH_LEN]; char label[PAIR_LABEL + 1]; unsigned created, last; };
static struct pent tab[PAIR_MAX];
static unsigned char devid[DEVID_LEN];
static int devid_ok, loaded;
static unsigned devid_try, lu_retry;

static int cur_auth = -1;                                    /* table entry of the token of the frame in work, or -1 */

/* the question */
enum { S_IDLE, S_ASK, S_DONE };
static struct {
    int st, result;
    unsigned char nonce[NONCE_LEN], token[TOKEN_LEN];
    int have_token;                                          /* the token is in RAM (a decision that allowed) */
    char label[PAIR_LABEL + 1];
    unsigned t0, t_dec, t_deliv;
    int delivered;
} pq;
static int ui_mode;                                          /* PU_* */
static unsigned ui_t0, ui_gen;
static int fails;
static unsigned lock_until, last_prompt_ms, have_last_prompt, lock_active;
static unsigned t_ask = T_ASK_MS, t_gap = T_GAP_MS, t_lock = T_LOCK_MS;

#ifdef HOST
static int host_rnd_mode, host_inject_ok, host_wall_off;
#endif

/* small helpers */
static int auth_disabled(void)
{
#ifdef HOST
    static int v = -1;                                       /* test hook, host build only */
    if (v < 0) { const char *e = os_getenv("OTD_AUTH_DISABLE"); v = e && e[0] == '1' && !e[1]; }
    return v;
#else
    return 0;
#endif
}

static unsigned wall_now(void)
{
    unsigned w = os_wall_s();
#ifdef HOST
    if (w) w += (unsigned)host_wall_off;
#endif
    return w;
}

static void wipe(void *p, int n) { volatile unsigned char *q = (volatile unsigned char *)p; while (n-- > 0) *q++ = 0; }

static int ct_eq(const unsigned char *a, const unsigned char *b, int n)       /* constant time over the length */
{
    unsigned d = 0;
    for (int i = 0; i < n; i++) d |= (unsigned)(a[i] ^ b[i]);
    return d == 0;
}

static const char hexd[] = "0123456789abcdef";
static int hexval(char c) { return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1; }
static int unhex(const char *s, unsigned char *out, int n)               /* 2n hex digits -> n bytes; 0 = not that */
{
    for (int i = 0; i < n; i++) {
        int a = hexval(s[2 * i]), b = a < 0 ? -1 : hexval(s[2 * i + 1]);
        if (a < 0 || b < 0) return 0;
        out[i] = (unsigned char)(a * 16 + b);
    }
    return 1;
}
static char *put_hex(char *p, const unsigned char *b, int n) { for (int i = 0; i < n; i++) { *p++ = hexd[b[i] >> 4]; *p++ = hexd[b[i] & 15]; } return p; }

/* random */
/* n bytes from /dev/urandom or nothing: -1 when the source is missing, gives less than n, or gives only zeros. No other source is tried. */
static int rnd_fill(unsigned char *buf, int n)
{
    const char *path = "/dev/urandom";
    int want = n;
#ifdef HOST
    if (host_rnd_mode == 1) path = "/nonexistent/otd-urandom";                     /* test: source missing */
    if (host_rnd_mode == 2) want = n - 3;                                           /* test: too few bytes */
#endif
    long fd = os_open(path, OS_RDONLY, 0);
    if (fd < 0) return -1;
    int got = 0;
    for (int tries = 0; tries < 8 && got < want; tries++) {
        long r = os_read(fd, buf + got, want - got);
        if (r <= 0) break;
        got += (int)r;
    }
    os_close(fd);
    if (got < n) { wipe(buf, n); return -1; }
    unsigned any = 0;
    for (int i = 0; i < n; i++) any |= buf[i];
    if (!any) return -1;                                                            /* an all-zero source is broken */
    return 0;
}

/* the file */
static const char *pair_path(int tmp)
{
    static char p[2][320];
    const char *s = os_ui_path(0);                                                   /* paired.cfg lies next to settings.cfg */
    int n = 0, k;
    while (s[n]) n++;
    k = n;
    while (k > 0 && s[k - 1] != '/') k--;
    if (k > 250) { p[tmp][0] = 0; return p[tmp]; }
    int i = 0;
    for (; i < k; i++) p[tmp][i] = s[i];
    const char *name = tmp ? "paired.cfg.tmp" : "paired.cfg";
    for (int j = 0; name[j]; j++) p[tmp][i++] = name[j];
    p[tmp][i] = 0;
    return p[tmp];
}

static unsigned parse_dec(const char **sp)
{
    const char *s = *sp;
    unsigned v = 0;
    while (*s >= '0' && *s <= '9') { v = v * 10u + (unsigned)(*s - '0'); s++; }
    *sp = s;
    return v;
}

static void load(void)
{
    static char buf[2048];
    if (loaded) return;
    loaded = 1;
    long fd = os_open(pair_path(0), OS_RDONLY, 0);
    if (fd < 0) return;                                                              /* no file: nobody paired, no device id yet */
    long n = os_read(fd, buf, sizeof buf - 1);
    os_close(fd);
    if (n <= 0) return;
    buf[n] = 0;
    int cnt = 0;
    for (char *l = buf; *l;) {
        char *e = l;
        while (*e && *e != '\n') e++;
        char save = *e;
        *e = 0;
        if (l[0] == 'd' && l[1] == 'e' && l[2] == 'v' && l[3] == 'i' && l[4] == 'd' && l[5] == '=') {
            if (unhex(l + 6, devid, DEVID_LEN) && l[6 + 2 * DEVID_LEN] == 0) devid_ok = 1;
        } else if (l[0] == 'p' && l[1] == '=' && cnt < PAIR_MAX) {
            struct pent *t = &tab[cnt];
            const char *s = l + 2;
            if (unhex(s, t->hash, HASH_LEN) && s[2 * HASH_LEN] == ',') {
                s += 2 * HASH_LEN + 1;
                t->created = parse_dec(&s);
                if (*s == ',') {
                    s++;
                    t->last = parse_dec(&s);
                    if (*s == ',') {
                        s++;
                        int k = 0;
                        while (s[k] && k < PAIR_LABEL && s[k] >= 32 && s[k] < 127) { t->label[k] = s[k]; k++; }
                        t->label[k] = 0;
                        t->used = 1;
                        cnt++;
                    }
                }
            }
        }
        *e = save;
        l = *e ? e + 1 : e;
    }
}

/* write the table as paired.cfg via paired.cfg.tmp and rename: the old file stays intact on failure. 0 ok, -1 failed */
static int save_table(const struct pent *t)
{
    static char b[1536];
    char *p = b;
    p = put_str(p, "# otd paired clients: SHA-256 of the tokens, never the tokens. Delete a line or use REVOKE on the scope.\n");
    if (devid_ok) { p = put_str(p, "devid="); p = put_hex(p, devid, DEVID_LEN); *p++ = '\n'; }
    for (int i = 0; i < PAIR_MAX; i++) {
        if (!t[i].used) continue;
        p = put_str(p, "p="); p = put_hex(p, t[i].hash, HASH_LEN); *p++ = ',';
        p = put_uint(p, t[i].created); *p++ = ','; p = put_uint(p, t[i].last); *p++ = ',';
        p = put_str(p, t[i].label); *p++ = '\n';
    }
    const char *tmp = pair_path(1), *fin = pair_path(0);
    if (!tmp[0]) return -1;
    long fd = os_open(tmp, OS_WR_TRUNC, 0600);
    if (fd < 0) return -1;
    long w = os_write(fd, b, p - b);
    os_close(fd);
    if (w != p - b || os_rename(tmp, fin) != 0) { os_unlink(tmp); return -1; }
    return 0;
}

static int storable(void)                                                            /* can the file be written now? (checked before asking) */
{
    const char *tmp = pair_path(1);
    if (!tmp[0]) return 0;
    long fd = os_open(tmp, OS_WR_TRUNC, 0600);
    if (fd < 0) return 0;
    os_close(fd);
    os_unlink(tmp);
    return 1;
}

static int devid_get(void)
{
    load();
    if (devid_ok) return 1;
    unsigned now = os_now_ms();
    if (devid_try && now - devid_try < 30000u) return 0;
    devid_try = now ? now : 1;
    if (rnd_fill(devid, DEVID_LEN) < 0) return 0;
    devid_ok = 1;
    save_table(tab);                                                                 /* best effort: without a file the id lasts until restart */
    return 1;
}

static int count_used(void) { int n = 0; for (int i = 0; i < PAIR_MAX; i++) n += tab[i].used; return n; }

/* tokens */
static int auth_lookup(const unsigned char *token)
{
    unsigned char h[HASH_LEN];
    sha256(token, TOKEN_LEN, h);
    int idx = -1;
    for (int i = 0; i < PAIR_MAX; i++) {                                              /* every entry, no early exit */
        unsigned eq = (unsigned)ct_eq(h, tab[i].hash, HASH_LEN) & tab[i].used;
        int m = -(int)eq;
        idx = (idx & ~m) | (i & m);
    }
    wipe(h, sizeof h);
    return idx;
}

static void touch_last_used(int i)                                                    /* at most one write per day and client (flash) */
{
    unsigned w = wall_now(), now = os_now_ms();
    if (!w || (tab[i].last && w >= tab[i].last && w - tab[i].last < DAY_S)) return;
    if (lu_retry && now - lu_retry < T_LU_RETRY_MS) return;
    struct pent copy[PAIR_MAX];
    for (int k = 0; k < PAIR_MAX; k++) copy[k] = tab[k];
    copy[i].last = w;
    if (save_table(copy) == 0) { tab[i].last = w; lu_retry = 0; }
    else lu_retry = now ? now : 1;
}

/* replies */
static void reply_err(int code, const char *text)
{
    unsigned char r[64];
    int k = 0;
    r[k++] = (unsigned char)code;
    for (; text[k - 1] && k < 60; k++) r[k] = (unsigned char)text[k - 1];
    link_reply(0x43, 0x52, r, k);                                                     /* cmd 0x52 | 0x80 = 0xD2 (head C also for an AUTH frame of head S) */
}

static void reply_pair(int code, unsigned secs, const unsigned char *tok, const char *msg)
{
    unsigned char r[64];
    int k = 0;
    r[k++] = (unsigned char)code;
    for (int i = 0; i < DEVID_LEN; i++) r[k++] = devid_ok ? devid[i] : 0;
    if (secs > 65535u) secs = 65535u;
    r[k++] = (unsigned char)secs; r[k++] = (unsigned char)(secs >> 8);
    if (tok) for (int i = 0; i < TOKEN_LEN; i++) r[k++] = tok[i];
    else if (msg) for (int i = 0; msg[i] && k < 62; i++) r[k++] = (unsigned char)msg[i];
    link_reply(0x43, 0x51, r, k);
}

/* state changes */
static void ui_set(int mode)
{
    ui_mode = mode; ui_t0 = os_now_ms(); ui_gen++;
}

static void drop_token(void) { wipe(pq.token, TOKEN_LEN); pq.have_token = 0; }

static void lock_check(void)
{
    if (fails >= FAILS_MAX) { lock_until = os_now_ms() + t_lock; lock_active = 1; fails = 0; remote_log("PAIR locked"); }
}

static void decide(int result)
{
    pq.st = S_DONE; pq.result = result; pq.t_dec = os_now_ms(); pq.delivered = 0;
    ui_set(PU_NONE);
}

static void deny(int result)
{
    drop_token();
    decide(result);
    fails++;
    lock_check();
    notice(result == PC_TIMEOUT ? "shell access request timed out" : "shell access denied");
    remote_log(result == PC_TIMEOUT ? "PAIR timed out" : "PAIR denied");
}

static void approve(void)
{
    int slot = -1;
    for (int i = 0; i < PAIR_MAX; i++) if (!tab[i].used) { slot = i; break; }
    if (slot < 0) { drop_token(); decide(PC_FULL); notice("pairing list is full: revoke one on the scope"); return; }
    struct pent copy[PAIR_MAX];
    for (int i = 0; i < PAIR_MAX; i++) copy[i] = tab[i];
    struct pent *e = &copy[slot];
    sha256(pq.token, TOKEN_LEN, e->hash);
    for (int i = 0; i <= PAIR_LABEL; i++) e->label[i] = pq.label[i];
    e->used = 1; e->created = wall_now(); e->last = e->created;
    if (!devid_get() || save_table(copy) != 0) {                                      /* fail closed: nothing allowed, no token goes out */
        drop_token(); decide(PC_STORE);
        notice("pairing failed: cannot write the file, nothing allowed");
        remote_log("PAIR store failed");
        return;
    }
    tab[slot] = *e;
    wipe(copy, sizeof copy);
    fails = 0;
    decide(PC_OK);
    pq.have_token = 1;
    notice("shell access allowed");
    remote_log("PAIR allowed");
}

static void revoke_all(void)
{
    for (int i = 0; i < PAIR_MAX; i++) { tab[i].used = 0; wipe(tab[i].hash, HASH_LEN); }
    if (save_table(tab) != 0) notice("revoked, but the file could not be written");
    else notice("all pairings revoked");
    remote_log("PAIR revoked all");
}

/* link */
void pair_poll(void)
{
    unsigned now = os_now_ms();
    load();
    if (lock_active && (int)(now - lock_until) >= 0) { lock_active = 0; fails = 0; }
    if (pq.st == S_ASK) {
        if (now - pq.t0 >= t_ask) deny(PC_TIMEOUT);
        else { static unsigned beat; if (now - beat >= 1000u) { beat = now; otd_activity(); } }         /* keep the display awake while the question is shown */
    } else if (pq.st == S_DONE && pq.have_token) {
        if ((pq.delivered && now - pq.t_deliv >= T_DELIV_MS) || now - pq.t_dec >= T_KEEP_MS) drop_token();
    }
    if (ui_mode == PU_CONFIRM) {
        static unsigned beat2; if (now - beat2 >= 1000u) { beat2 = now; otd_activity(); }
        if (now - ui_t0 >= T_CONFIRM_MS) { ui_set(PU_NONE); notice("revoke cancelled"); }
    }
}

int pair_unwrap(unsigned *cmd, const unsigned char **pl, int *n)
{
    const unsigned char *p = *pl;
    if (*n < TOKEN_LEN + 1) { reply_err(AE_BADFRAME, "bad AUTH frame"); return 0; }
    if (p[TOKEN_LEN] == 0x52) { reply_err(AE_BADFRAME, "bad AUTH frame (nested)"); return 0; }
    load();
    cur_auth = auth_lookup(p);
    if (cur_auth >= 0) touch_last_used(cur_auth);
    *cmd = p[TOKEN_LEN];
    *pl = p + TOKEN_LEN + 1;
    *n -= TOKEN_LEN + 1;
    return 1;
}

/* The locked commands (docs/host_api.md section 11.1, table of every command): everything that reads or writes any file, runs a program or can stop the service.
 * 0x10 read file (head S), 0x11 shell, 0x50 write file, 0x7d RAW register writer (bring-up), 0x7e quit (the boot chain then starts the original program), PAIR list / revoke. */
int pair_gate(unsigned head, unsigned cmd, const unsigned char *pl, int n)
{
    int locked = (head == 0x53 && cmd == 0x10) || (head == 0x43 && (cmd == 0x11 || cmd == 0x50 || cmd == 0x7d || cmd == 0x7e || (cmd == 0x51 && n >= 1 && (pl[0] == 2 || pl[0] == 3))));
    if (!locked || auth_disabled() || cur_auth >= 0) return 1;
    if (cmd != 0x51) {                                                                /* reply of the request itself: 00 01 "not authorized (pair first)" (for 0x10: tag 03 01 in a stream frame); code 01 for token-aware clients */
        unsigned char r[2 + sizeof NOAUTH_TEXT];
        int k = 0;
        r[k++] = head == 0x53 ? 3 : 0; r[k++] = 1;
        for (const char *s = NOAUTH_TEXT; *s; s++) r[k++] = (unsigned char)*s;
        link_reply(head, cmd, r, k);
    } else reply_pair(PC_NOAUTH, 0, 0, NOAUTH_TEXT);
    return 0;
}

void pair_frame_done(void) { cur_auth = -1; }

static int label_ok(const unsigned char *s, int n)
{
    if (n < 1 || n > PAIR_LABEL) return 0;
    int vis = 0;
    for (int i = 0; i < n; i++) { if (s[i] < 32 || s[i] > 126) return 0; if (s[i] != ' ') vis = 1; }
    return vis;
}

static unsigned secs_up(unsigned ms) { return (ms + 999u) / 1000u; }

static void op_request(const unsigned char *p, int n)                                 /* p = after the op byte: nonce 16, label */
{
    unsigned now = os_now_ms();
    if (n < NONCE_LEN + 1 || !label_ok(p + NONCE_LEN, n - NONCE_LEN)) { reply_pair(PC_BAD, 0, 0, "bad request (nonce 16 bytes, label 1..24 printable characters)"); return; }
    devid_get();
    if (pq.st != S_IDLE && ct_eq(pq.nonce, p, NONCE_LEN)) {                            /* repeated frame: same answer */
        if (pq.st == S_ASK) reply_pair(PC_PENDING, secs_up(t_ask - (now - pq.t0)), 0, "waiting for the key at the scope");
        else if (pq.result == PC_OK && pq.have_token) { pq.delivered = 1; pq.t_deliv = now; reply_pair(PC_OK, 0, pq.token, 0); }
        else reply_pair(pq.result, 0, 0, pq.result == PC_TIMEOUT ? "timed out" : pq.result == PC_DENIED ? "denied at the scope" : "not allowed");
        return;
    }
    if (lock_active) { reply_pair(PC_LOCKED, secs_up(lock_until - now), 0, "locked out, try later"); return; }
    if (pq.st == S_ASK || ui_mode != PU_NONE) { reply_pair(PC_BUSY, 0, 0, "busy: the scope is asking another question"); return; }
    if (have_last_prompt && now - last_prompt_ms < t_gap) { reply_pair(PC_BUSY, secs_up(t_gap - (now - last_prompt_ms)), 0, "too soon, try again later"); return; }
    if (count_used() >= PAIR_MAX) { reply_pair(PC_FULL, 0, 0, "list full: revoke one on the scope"); return; }
    if (!devid_ok) { reply_pair(PC_NORAND, 0, 0, "no random source: pairing refused"); notice("pairing refused: no /dev/urandom"); return; }
    unsigned char tok[TOKEN_LEN];
    if (rnd_fill(tok, TOKEN_LEN) < 0) { reply_pair(PC_NORAND, 0, 0, "no random source: pairing refused"); notice("pairing refused: no /dev/urandom"); return; }
    if (!storable()) { wipe(tok, TOKEN_LEN); reply_pair(PC_STORE, 0, 0, "pairing file not writable: pairing refused"); notice("pairing refused: cannot write the file"); return; }
    drop_token();
    for (int i = 0; i < NONCE_LEN; i++) pq.nonce[i] = p[i];
    for (int i = 0; i < TOKEN_LEN; i++) pq.token[i] = tok[i];
    wipe(tok, TOKEN_LEN);
    pq.have_token = 1;
    for (int i = 0; i < n - NONCE_LEN; i++) pq.label[i] = (char)p[NONCE_LEN + i];
    pq.label[n - NONCE_LEN] = 0;
    pq.st = S_ASK; pq.result = PC_PENDING; pq.t0 = now; pq.delivered = 0;
    last_prompt_ms = now; have_last_prompt = 1;
    ui_set(PU_ASK);
    otd_activity();
    remote_log("PAIR question");
    reply_pair(PC_PENDING, secs_up(t_ask), 0, "waiting for the key at the scope");
}

static void op_status(const unsigned char *p, int n)
{
    unsigned now = os_now_ms();
    devid_get();
    if (n < NONCE_LEN || pq.st == S_IDLE || !ct_eq(pq.nonce, p, NONCE_LEN)) { reply_pair(PC_UNKNOWN, 0, 0, "no such request"); return; }
    if (pq.st == S_ASK) { reply_pair(PC_PENDING, secs_up(t_ask - (now - pq.t0)), 0, "waiting for the key at the scope"); return; }
    if (pq.result == PC_OK && pq.have_token) {
        if (!pq.delivered) { pq.delivered = 1; pq.t_deliv = now; }
        reply_pair(PC_OK, 0, pq.token, 0);
        return;
    }
    reply_pair(pq.result, 0, 0, pq.result == PC_TIMEOUT ? "timed out" : pq.result == PC_DENIED ? "denied at the scope" : pq.result == PC_STORE ? "pairing file not writable: nothing allowed" : pq.result == PC_FULL ? "list full: revoke one on the scope" : pq.result == PC_OK ? "token already delivered" : "not allowed");
}

static void op_list(void)                                                              /* needs a token: [0][count][wall now u32] then per client [created u32][last u32][flags][label len][label] */
{
    unsigned char r[8 + PAIR_MAX * (10 + PAIR_LABEL)];
    int k = 0;
    r[k++] = 0; r[k++] = (unsigned char)count_used();
    unsigned w = wall_now();
    for (int i = 0; i < 4; i++) r[k++] = (unsigned char)(w >> (8 * i));
    for (int i = 0; i < PAIR_MAX; i++) {
        if (!tab[i].used) continue;
        for (int b = 0; b < 4; b++) r[k++] = (unsigned char)(tab[i].created >> (8 * b));
        for (int b = 0; b < 4; b++) r[k++] = (unsigned char)(tab[i].last >> (8 * b));
        r[k++] = (unsigned char)(i == cur_auth ? 1 : 0);
        int l = 0;
        while (tab[i].label[l]) l++;
        r[k++] = (unsigned char)l;
        for (int b = 0; b < l; b++) r[k++] = (unsigned char)tab[i].label[b];
    }
    link_reply(0x43, 0x51, r, k);                                                      /* never a hash, never a token */
}

static void op_revoke(void)                                                            /* a token revokes itself; "all" only in the menu at the scope */
{
    unsigned char r[1] = {PC_OK};
    if (cur_auth < 0) { r[0] = PC_UNKNOWN; link_reply(0x43, 0x51, r, 1); return; }
    struct pent copy[PAIR_MAX];
    for (int i = 0; i < PAIR_MAX; i++) copy[i] = tab[i];
    copy[cur_auth].used = 0;
    tab[cur_auth].used = 0;                                                            /* gone for this run regardless */
    for (int k = 0; k < HASH_LEN; k++) tab[cur_auth].hash[k] = 0;
    if (save_table(copy) != 0) r[0] = PC_STORE;                                        /* still in the file: would return at next start */
    cur_auth = -1;
    remote_log("PAIR revoked");
    link_reply(0x43, 0x51, r, 1);
}

#ifdef HOST
/* test hooks of the host build (never in the ARM binary): op 0xF0 wall clock offset s32, 0xF1 random mode (0 normal, 1 missing, 2 too short), 0xF2 injected keys count (1) or not (0),
 * 0xF3 forget the state (arg 1: and the table), 0xF4 limits [ask_ms u32, gap_ms u32, lock_ms u32] (0 = keep; always answers the values), 0xF5 state, 0xF6 the lines of the remote ticker as text (the test that no token is in it) */
static void op_host(int op, const unsigned char *p, int n)
{
    unsigned char r[40 + 4 * 48];
    int k = 0;
    r[k++] = 0;
    if (op == 0xF6) {
        char tk[4 * 48];
        unsigned age[4];
        int nl = ticker_lines(4, tk, age);
        for (int i = 0; i < nl; i++) { for (const char *s = tk + 48 * i; *s; s++) r[k++] = (unsigned char)*s; r[k++] = '\n'; }
        link_reply(0x43, 0x51, r, k);
        return;
    }
    if (op == 0xF0 && n >= 4) host_wall_off = (int)(p[0] | (p[1] << 8) | (p[2] << 16) | ((unsigned)p[3] << 24));
    if (op == 0xF1 && n >= 1) host_rnd_mode = p[0];
    if (op == 0xF2 && n >= 1) host_inject_ok = p[0] != 0;
    if (op == 0xF3) {
        pq.st = S_IDLE; drop_token(); ui_set(PU_NONE); fails = 0; lock_active = 0; have_last_prompt = 0; lu_retry = 0;
        if (n >= 1 && p[0]) { load(); for (int i = 0; i < PAIR_MAX; i++) tab[i].used = 0; save_table(tab); }
    }
    if (op == 0xF4 && n >= 12) {
        unsigned v[3];
        for (int i = 0; i < 3; i++) v[i] = (unsigned)(p[4 * i] | (p[4 * i + 1] << 8) | (p[4 * i + 2] << 16) | ((unsigned)p[4 * i + 3] << 24));
        if (v[0]) t_ask = v[0];
        if (v[1]) t_gap = v[1];
        if (v[2]) t_lock = v[2];
    }
    unsigned val[6] = {t_ask, t_gap, t_lock, (unsigned)fails, (unsigned)count_used(), (unsigned)(ui_mode | (lock_active ? 16 : 0) | (host_inject_ok ? 32 : 0))};
    for (int i = 0; i < 6; i++) for (int b = 0; b < 4; b++) r[k++] = (unsigned char)(val[i] >> (8 * b));
    link_reply(0x43, 0x51, r, k);
}
#endif

void pair_link(const unsigned char *pl, int n)
{
    int op = n > 0 ? pl[0] : -1;
    load();
    switch (op) {
    case 0: op_request(pl + 1, n - 1); break;
    case 1: op_status(pl + 1, n - 1); break;
    case 2: op_list(); break;
    case 3: op_revoke(); break;
    case 4: { unsigned char r[16]; r[0] = 0; int k = 1 + pair_status_tail(r + 1); link_reply(0x43, 0x51, r, k); break; }     /* INFO: [0][flags][count][device id 8], no token needed */
    default:
#ifdef HOST
        if (op >= 0xF0 && op <= 0xF6) { op_host(op, pl + 1, n - 1); break; }
#endif
        reply_pair(PC_BAD, 0, 0, "unknown PAIR operation");
        break;
    }
}

int pair_status_tail(unsigned char *o)               /* [flags: 1 shell lock on, 2 question up, 4 locked out, 8 device id known][paired count][device id 8] */
{
    devid_get();
    o[0] = (unsigned char)((auth_disabled() ? 0 : 1) | (pq.st == S_ASK ? 2 : 0) | (lock_active ? 4 : 0) | (devid_ok ? 8 : 0));
    o[1] = (unsigned char)count_used();
    for (int i = 0; i < DEVID_LEN; i++) o[2 + i] = devid_ok ? devid[i] : 0;
    return 2 + DEVID_LEN;
}

/* keys, LED */
int pair_modal(void) { return ui_mode != PU_NONE; }

void pair_key(int idx, int injected)
{
    if (ui_mode == PU_NONE) return;
#ifdef HOST
    if (injected && !host_inject_ok) return;
#else
    if (injected) return;                                                              /* a key over the link is not a physical press */
#endif
    if (idx < 0) return;
    unsigned now = os_now_ms();
    if (now - ui_t0 < T_DEBOUNCE_MS) return;
    switch (ui_mode) {
    case PU_ASK: if (idx == PAIR_KEY) approve(); else deny(PC_DENIED); break;
    case PU_LIST: ui_set(PU_NONE); break;
    case PU_CONFIRM:
        if (idx == PAIR_KEY) { ui_set(PU_NONE); revoke_all(); }
        else { ui_set(PU_NONE); notice("revoke cancelled"); }
        break;
    }
}

int pair_led(unsigned now_ms)
{
    if (ui_mode != PU_ASK && ui_mode != PU_CONFIRM) return -1;
    return (int)(((now_ms - ui_t0) / 300u) & 1u) == 0;                                 /* 300 ms on, 300 ms off (LEDs only switch, no PWM) */
}

/* screen */
int pair_ui_mode(void) { return ui_mode; }
const char *pair_ui_label(void) { return pq.label; }
unsigned pair_ui_total_ms(void) { return ui_mode == PU_CONFIRM ? T_CONFIRM_MS : t_ask; }
unsigned pair_ui_left_ms(void)
{
    unsigned el = os_now_ms() - ui_t0, tot = pair_ui_total_ms();
    return el >= tot ? 0 : tot - el;
}
int pair_ui_count(void) { load(); return count_used(); }
unsigned pair_ui_gen(void) { return ui_gen; }

static char *age_text(char *p, unsigned created)
{
    unsigned w = wall_now();
    if (!created || !w || w < created) return put_str(p, "age unknown");
    unsigned d = w - created;
    if (d < 60) return put_str(p, "just now");
    if (d < 3600) { p = put_uint(p, d / 60); return put_str(p, " min"); }
    if (d < DAY_S) { p = put_uint(p, d / 3600); return put_str(p, " h"); }
    p = put_uint(p, d / DAY_S);
    return put_str(p, d / DAY_S == 1 ? " day" : " days");
}

int pair_ui_row(int i, char *label, char *age)
{
    int k = 0;
    for (int e = 0; e < PAIR_MAX; e++) {
        if (!tab[e].used) continue;
        if (k++ != i) continue;
        char *q = put_str(label, tab[e].label); *q = 0;
        q = age_text(age, tab[e].created); *q = 0;
        return 1;
    }
    return 0;
}

/* menu: System page, entries 16 and 17 */
int pair_menu_item(int i, const char **label, char *value, int *state)
{
    load();
    int n = count_used();
    char *p = value;
    if (i == 0) {
        *label = "PAIRED CLIENTS";
        if (!n) put_str(p, "none"); else { p = put_uint(p, (unsigned)n); p = put_str(p, " of "); p = put_uint(p, PAIR_MAX); }
        *state = n ? 1 : 2;
        return 1;
    }
    if (i == 1) { *label = "REVOKE ALL"; put_str(p, n ? "press" : "none"); *state = n ? 0 : 2; return 1; }
    return 0;
}

void pair_menu_press(int i)
{
    load();
    if (pq.st == S_ASK || ui_mode != PU_NONE) return;
    int n = count_used();
    if (i == 0) { if (n) ui_set(PU_LIST); else notice("no paired clients"); }
    else if (i == 1) { if (n) ui_set(PU_CONFIRM); else notice("nothing to revoke"); }
}
