/* unit checks of round 7 for busgold.c / busstream.c (no UI): build in test_otd_golden_bus.py; prints "name ok" or "name FAIL ..." */
#include <stdio.h>
#include <string.h>
#include "busview.h"

static int fails;
#define CHECK(name, cond) do { if (cond) printf("%s ok\n", name); else { printf("%s FAIL\n", name); fails++; } } while (0)

static void golden_slices(void)
{
    memset(&gold, 0, sizeof gold);
    gold.bus = DK_UART; gold.period_ns = 1000; gold.n = GD_MAX; gold.nmsg = GD_MAX;
    for (int i = 0; i < GD_MAX; i++) {
        gold.it[i].kind = EK_BYTE; gold.it[i].v = (unsigned)((i * 7) % 251); gold.it[i].msg = (unsigned short)i; gold.it[i].t_us = (unsigned)i * 100;
        gold.mfirst[i] = (unsigned short)i;
    }
    gold.mfirst[GD_MAX] = GD_MAX;
    bst_reset(DK_UART, 1000);
    int n = BS_MAX;
    for (int i = 0; i < n; i++) {
        struct bs_item *t = &bst.it[i];
        t->kind = EK_BYTE; t->v = (unsigned)((i * 7) % 251); t->gmsg = (unsigned)i; t->t = (unsigned long long)i * 100000ull; t->dur = 1000; t->gap = 1; t->rec = 1;
    }
    bst.n = n; bst.recs = 1; bst.last_org = 1000000000000ull;
    gd_on = 1; gd_tol = 0;
    gd_reset_counts(1);
    gd_compare();
    CHECK("slice_first_call_stops", gd_more() && gds.msgs > 0 && gds.msgs < 100);
    unsigned calls = 1, biggest = gds.msgs, prev = gds.msgs;
    while (gd_more() && calls < 100000) {
        gd_compare(); calls++;
        if (gds.msgs - prev > biggest) biggest = gds.msgs - prev;
        prev = gds.msgs;
    }
    CHECK("slice_all_messages_in_the_end", !gd_more() && gds.msgs == (unsigned)n);
    CHECK("slice_many_calls", calls > 20);
    CHECK("slice_bounded_per_call", biggest < 100);
    CHECK("slice_nothing_lost", gd_total() == 0 && gds.okmsgs == (unsigned)n);
}

static void text_context(void)
{
    bst_reset(DK_I2C, 1000);
    int k = 0;
    bst.it[k].kind = EK_ADDR; bst.it[k++].gmsg = 0;
    for (int c = 0; c < 8; c++) { bst.it[k].kind = EK_DATA; bst.it[k].v = (unsigned)('A' + c); bst.it[k++].gmsg = 0; bst.it[k].kind = EK_CAN_ACK; bst.it[k++].gmsg = 0; }
    for (int i = 0; i < 4; i++) { bst.it[k].kind = EK_DATA; bst.it[k].v = 'z'; bst.it[k++].gmsg = 0; }       /* the message goes on */
    bst.it[k].kind = EK_DATA; bst.it[k].v = 'A'; bst.it[k++].gmsg = 1;
    bst.n = k;
    memcpy(bq.text, "ABCDEFGH", 8); bq.tn = 8; bq.kind = BQ_TEXT;
    unsigned long long lt = 0;
    CHECK("text_found_whole", bq_stream(0, 0, &lt) == 1);
    int marked = 0; for (int i = 0; i < k; i++) marked += bst.it[i].hit;
    CHECK("text_8_marked", marked == 8);
    int lo = 18;                                                    /* new items from here on: the text began 17 items before */
    CHECK("context_is_message_start", bq_context(lo) == 0 && bq_context(k - 1) == k - 1);
    int found = bq_stream(bq_context(lo), lo, &lt);
    marked = 0; for (int i = 0; i < k; i++) marked += bst.it[i].hit;
    CHECK("text_rescan_keeps_marks", marked == 8 && found == 0);
    found = bq_stream(lo, lo, &lt);                                  /* even a short context never takes a mark away */
    marked = 0; for (int i = 0; i < k; i++) marked += bst.it[i].hit;
    CHECK("short_context_keeps_marks", marked == 8 && found == 0);
    bq.kind = BQ_OFF;
}

static void file_format(void)
{
    static unsigned char buf[GD_FILE_MAX + 8];
    memset(&gold, 0, sizeof gold);
    gold.bus = DK_UART; gold.period_ns = 1000; gold.n = 3; gold.nmsg = 3;
    for (int i = 0; i < 3; i++) { gold.it[i].kind = EK_BYTE; gold.it[i].v = (unsigned)i; gold.it[i].msg = (unsigned short)i; gold.mfirst[i] = (unsigned short)i; }
    gold.mfirst[3] = 3;
    int n = gd_pack(buf, sizeof buf);
    CHECK("pack_length", n == 12 + 3 * 12 + 4 && buf[4] == 2);
    gd_clear();
    CHECK("unpack_ok", gd_unpack(buf, n) == 0 && gold.n == 3);
    buf[14] ^= 1;
    gd_clear();
    CHECK("bit_error_refused", gd_unpack(buf, n) != 0 && gold.n == 0);
    buf[14] ^= 1;
    CHECK("cut_refused", gd_unpack(buf, n - 1) != 0);
    unsigned char b2[GD_FILE_MAX]; memcpy(b2, buf, (size_t)n);
    b2[4] = 1;                                                       /* version 1: no checksum, still read */
    CHECK("v1_still_read", gd_unpack(b2, n - 4) == 0 && gold.n == 3);
}

int main(void)
{
    golden_slices();
    text_context();
    file_format();
    return fails ? 1 : 0;
}
