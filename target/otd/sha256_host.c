/* Host harness of sha256.c (tools/tests/test_otd_pair.py): hashes stdin, argv[1] = chunk size of the update calls (0 = one call), argv[2] = "rep:<n>" repeats the input n times.
 * Prints the digest as 64 hex digits. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "sha256.h"

int main(int argc, char **argv)
{
    static unsigned char buf[1 << 20];
    size_t n = fread(buf, 1, sizeof buf, stdin);
    unsigned chunk = argc > 1 ? (unsigned)atoi(argv[1]) : 0;
    unsigned long reps = argc > 2 && !strncmp(argv[2], "rep:", 4) ? strtoul(argv[2] + 4, 0, 10) : 1;
    struct sha256 c;
    sha256_init(&c);
    for (unsigned long r = 0; r < reps; r++) {
        if (!chunk) sha256_update(&c, buf, (unsigned)n);
        else for (size_t o = 0; o < n; o += chunk) sha256_update(&c, buf + o, (unsigned)(n - o < chunk ? n - o : chunk));
    }
    unsigned char d[32];
    sha256_final(&c, d);
    for (int i = 0; i < 32; i++) printf("%02x", d[i]);
    printf("\n");
    return 0;
}
