/* pairing_ui.inc: included by ui.c. The modal of the pairing (pairing.c): the question "a program wants shell access", the list of paired clients and
 * the confirmation of REVOKE ALL. Layer R_PAIR, the top one of the paint order (docs/ui/paint_order.md); the overlay bubbles keep out of its rectangle.
 * Large type: F_XL (24 px) for the text, F_XXL (30 px) for the title, label and key. The measurement behind it goes on. */
#include "pairing.h"

#define PQ_W 600
#define PQ_H 352
#define PQ_X ((800 - PQ_W) / 2)
#define PQ_Y 64

/* word wrap into at most max lines of 80 characters; returns the number of lines */
static int pq_wrap(int font, const char *s, int w, char lines[][80], int max)
{
    int nl = 0;
    char cur[80];
    int cn = 0;
    cur[0] = 0;
    for (;;) {
        char word[48];
        int wn = 0;
        while (*s == ' ') s++;
        if (!*s) break;
        while (*s && *s != ' ' && wn < 46) word[wn++] = *s++;
        word[wn] = 0;
        char tryb[80];
        char *q = put_str(tryb, cur);
        if (cn) *q++ = ' ';
        q = put_str(q, word); *q = 0;
        if (cn && text_w(font, tryb) > w && nl < max - 1) {
            put_str(lines[nl++], cur)[0] = 0;
            put_str(cur, word)[0] = 0; cn = 1;
        } else { put_str(cur, tryb)[0] = 0; cn = 1; }
    }
    if (cn && nl < max) put_str(lines[nl++], cur)[0] = 0;
    return nl;
}

/* the key that allows, drawn as a key: amber, name large; the small line under it is the name the firmware uses */
static int pq_keybox(int x, int y, int w, unsigned col)
{
    panel(x, y, w, 58, col, 255);
    text(F_XXL, x + w / 2, y + 30, "MATH", COL_BG, 'c');
    text(F_S, x + w / 2, y + 49, key_name(PAIR_KEY), COL_BG, 'c');
    return y + 58;
}

static void draw_pair(void)
{
    const int x = PQ_X, y = PQ_Y, w = PQ_W, h = PQ_H, m = pair_ui_mode();
    const unsigned acc = m == PU_LIST ? COL_INFO : COL_WAIT;
    char lines[4][80];
    panel(x, y, w, h, COL_PANEL, 252);
    fill(x, y, w, 46, acc, 255);
    fill(x, y + 46, 4, h - 46, acc, 255); fill(x + w - 4, y + 46, 4, h - 46, acc, 255); fill(x, y + h - 4, w, 4, acc, 255);
    text(F_XXL, x + 20, y + 35, m == PU_ASK ? "SHELL ACCESS REQUEST" : m == PU_LIST ? "PAIRED CLIENTS" : "REVOKE ALL PAIRINGS?", COL_BG, 'l');
    int yy = y + 46 + 8;
    if (m == PU_ASK) {
        int nl = pq_wrap(F_XL, "A PROGRAM WANTS SHELL ACCESS TO THIS SCOPE:", w - 48, lines, 3);
        for (int i = 0; i < nl; i++) { text(F_XL, x + 24, yy + 24, lines[i], COL_TEXT, 'l'); yy += 28; }
        char lb[PAIR_LABEL + 4], *q = lb;
        *q++ = '"'; q = put_str(q, pair_ui_label()); *q++ = '"'; *q = 0;
        text(F_XXL, x + 24, yy + 32, lb, COL_WAIT, 'l'); yy += 40;
        text(F_XL, x + 24, yy + 22, "This lets it run any command on the scope.", COL_TEXT, 'l'); yy += 34;
        text(F_XL, x + 24, yy + 22, "Press the BLINKING key to ALLOW,", COL_TEXT, 'l'); yy += 30;
        yy = pq_keybox(x + w / 2 - 110, yy, 220, acc) + 10;
        text(F_XL, x + 24, yy + 22, "any other key to DENY.", COL_TEXT, 'l');
    } else if (m == PU_CONFIRM) {
        char t[64], *q = put_uint(t, (unsigned)pair_ui_count());
        q = put_str(q, pair_ui_count() == 1 ? " paired program loses its shell access" : " paired programs lose their shell access"); *q = 0;
        int nl = pq_wrap(F_XL, t, w - 48, lines, 3);
        for (int i = 0; i < nl; i++) { text(F_XL, x + 24, yy + 24, lines[i], COL_TEXT, 'l'); yy += 28; }
        text(F_XL, x + 24, yy + 24, "and must pair again.", COL_TEXT, 'l'); yy += 40;
        text(F_XL, x + 24, yy + 22, "Press the BLINKING key to CONFIRM,", COL_TEXT, 'l'); yy += 30;
        yy = pq_keybox(x + w / 2 - 110, yy, 220, acc) + 10;
        text(F_XL, x + 24, yy + 22, "any other key to CANCEL.", COL_TEXT, 'l');
    } else {
        int n = pair_ui_count();
        char t[48], *q = put_uint(t, (unsigned)n); q = put_str(q, " of "); q = put_uint(q, PAIR_MAX); q = put_str(q, " places used; each can run any command"); *q = 0;
        text(F_L, x + 24, yy + 20, t, COL_TEXT2, 'l'); yy += 30;
        for (int i = 0; i < PAIR_MAX; i++) {
            char lb[PAIR_LABEL + 1], ag[24];
            if (!pair_ui_row(i, lb, ag)) break;
            text(F_XL, x + 24, yy + 24, lb, COL_TEXT, 'l');
            text(F_L, x + w - 24, yy + 22, ag, COL_TEXT2, 'r');
            fill(x + 24, yy + 30, w - 48, 1, COL_TEXT3, 90);
            yy += 31;
        }
        text(F_L, x + 24, y + h - 14, "Press any key to close.", COL_TEXT3, 'l');
        return;
    }
    {
        unsigned left = pair_ui_left_ms(), tot = pair_ui_total_ms();
        int bw = w - 48, fw = (int)((unsigned long long)bw * left / (tot ? tot : 1));
        fill(x + 24, y + h - 22, bw, 8, COL_TEXT3, 110);
        fill(x + 24, y + h - 22, fw, 8, acc, 255);
        char b[16], *q = put_uint(b, (left + 999) / 1000); q = put_str(q, " s"); *q = 0;
        text(F_L, x + w - 24, y + h - 30, b, COL_TEXT2, 'r');
    }
}
