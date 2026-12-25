/* Unit harness of tools/tests/test_otd_integrity.py: the pure analysis of target/otd/integrity.c on records from files.
 *   gcc -O1 -I target/otd -o otd_integrity_unit tools/tests/otd_integrity_unit.c target/otd/integrity.c
 * usage: otd_integrity_unit file.i8 period_ns uvc pos cls hum [other.i8]
 * file: 4064 raw int8 samples of the channel (the window is CENTER +- 1600). Prints one line per quantity: Q <index> have grade flags v v2 unc aux aux2 x0 x1 y y2, and CH lines. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "integrity.h"

static signed char a[4064], b[4064];
int main(int argc, char **argv)
{
    if (argc < 7) return 2;
    FILE *f = fopen(argv[1], "rb");
    if (!f) return 3;
    fseek(f, 0, SEEK_END);
    long nrec = ftell(f) / 4064;                          /* a file of several records: they are analysed one after the other, the edge profiles accumulate */
    fseek(f, 0, SEEK_SET);
    if (nrec < 1) return 3;
    static struct intg_prof prof[2];
    intg_prof_reset(&prof[0]); intg_prof_reset(&prof[1]);
    static struct intg_chan c;
    struct intg_in in;
    memset(&in, 0, sizeof in);
    in.s = a; in.a0 = 2022 - 1600; in.a1 = 2022 + 1600; in.center = 2022;
    in.period_ns = (unsigned)atoi(argv[2]); in.uvc = (unsigned)atoi(argv[3]); in.pos = atoi(argv[4]); in.cls_override = atoi(argv[5]); in.want_hum = atoi(argv[6]);
    if (argc > 7) { FILE *fo = fopen(argv[7], "rb"); if (!fo || fread(b, 1, 4064, fo) != 4064) return 3; fclose(fo); in.other = b; in.uvc_other = in.uvc; }
    in.prof[0] = &prof[0]; in.prof[1] = &prof[1];
    fseek(f, 0, SEEK_SET);
    for (long r = 0; r < nrec; r++) {
        if (fread(a, 1, 4064, f) != 4064) return 3;
        intg_analyze(&in, &c);
    }
    fclose(f);
    printf("GL %d", c.ngl);
    for (int i = 0; i < c.ngl; i++) printf(" %lld:%lld:%d:%d", c.gl[i].delay_ps, c.gl[i].width_ps, c.gl[i].amp_c, c.gl[i].x16);
    printf("\n");
    printf("CH valid %d cls %d digital %d flat %d grade %d lo %d hi %d pp %d nedges %d P16 %d clipped %d\n", c.valid, c.cls, c.digital, c.flat, c.grade, c.lo, c.hi, c.pp, c.nedges, c.period_samples16, c.clipped);
    for (int k = 0; k < IQ_NQ; k++) {
        const struct intg_q *q = &c.q[k];
        printf("Q %d %d %d %d %lld %lld %u %d %d %d %d %d %d\n", k, q->have, q->grade, q->flags, q->v, q->v2, q->unc, q->aux, q->aux2, q->x0, q->x1, q->y, q->y2);
    }
    return 0;
}
