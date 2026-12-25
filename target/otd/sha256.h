/* SHA-256 (FIPS 180-4) without a C library: only plain integer code, no memcpy, no unaligned access (the ARM build is freestanding).
 * Used by pairing.c: only the hash of a pairing token is stored on the device. Test vectors: tools/tests/test_otd_pair.py (sha256_host.c). */
#ifndef OTD_SHA256_H
#define OTD_SHA256_H

struct sha256 {
    unsigned h[8];
    unsigned long long len;      /* bytes hashed so far */
    unsigned char buf[64];
    unsigned n;                  /* bytes in buf */
};

void sha256_init(struct sha256 *c);
void sha256_update(struct sha256 *c, const void *data, unsigned n);
void sha256_final(struct sha256 *c, unsigned char out[32]);          /* the context is wiped */
void sha256(const void *data, unsigned n, unsigned char out[32]);    /* one shot */

#endif
