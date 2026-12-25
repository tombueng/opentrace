/* FPGA access of otd. Register n is the 16 bit word at byte offset 2n; writes and reads of the same number
 * are different registers (see hw.c). ARM: volatile pointer into /dev/dso-fpga. Host: hw_sim.c. */
#ifndef OTD_HW_H
#define OTD_HW_H
#include "platform.h"

#define GROUPS 1016
#define NSAMP (GROUPS * 4)
#define CENTER 2022            /* sample index of the trigger point (measured) */

struct vstamp {                                     /* vertical state a record was taken with (vert.c) */
    signed char vb[2];                              /* range 0..10 at the instrument input (2 mV .. 5 V per division) */
    unsigned char probe[2];                         /* probe index 0 = 1x, 1 = 10x, 2 = 100x */
    short pos[2];                                   /* position in ADC counts (0 V line above screen centre) */
};

struct record {
    signed char ch[2][NSAMP];
    unsigned status, count, void_groups, tdc, cnt;
    int valid;
    struct vstamp vs;
};

/* hw_locked: 1 until profile.c has verified the scope matches its profile (permanent if it does not): hw_wr() then does nothing.
 * On the device a locked otd also maps the FPGA read-only, so a write that slipped through ends the program instead of reaching the hardware. */
extern unsigned char hw_locked;
extern int hw_check_only;                           /* otd -P: the FPGA is only ever mapped read-only */

#ifdef HOST
unsigned sim_rd(unsigned reg);
void sim_wr(unsigned reg, unsigned val);
int sim_init(const char *src1, const char *src2);
static inline unsigned hw_rd(unsigned reg) { return sim_rd(reg); }
extern unsigned short hw_r0;                         /* last value written to register 0 (write-only register): bit 15 = DACs enabled */
static inline void hw_wr(unsigned reg, unsigned val) { if (hw_locked) return; if (reg == 0) hw_r0 = (unsigned short)val; sim_wr(reg, val); }
#else
extern volatile unsigned short *hw_fr;
static inline unsigned hw_rd(unsigned reg) { return hw_fr[reg]; }
extern unsigned short hw_r0;
static inline void hw_wr(unsigned reg, unsigned val) { if (hw_locked) return; if (reg == 0) hw_r0 = (unsigned short)val; hw_fr[reg] = (unsigned short)val; }
#endif

int hw_init(void);                                  /* 0 ok */
int hw_ok(void);                                    /* FPGA usable: mapped and not locked by the profile check */
int hw_rd_ok(void);                                 /* registers readable (also while locked: read-only mapping) */
int hw_reg_is_analog(unsigned reg);                 /* the analog front end: relays 0x40.., dividers, VGA, position and comparator DACs 0x16..0x25 */
int hw_reg_allowed(unsigned reg);                   /* allow-list of registers the link may write; never analog, nothing while locked */
int hw_write(unsigned reg, unsigned val);           /* 0 ok, -1 refused */
void hw_clear_fifo(void);
static inline int hw_done(void) { return (int)(hw_rd(0x0d) & 1); }
void vert_stamp(struct record *r);                  /* vert.c: the vertical state the record is taken with */
void hw_read_record(struct record *r);              /* FIFO -> samples, clears nothing */

#endif
