/* FPGA access shared by ARM and host: positive list, FIFO clear, record readout (decoding as in target/ownd.c). */
#include "hw.h"

#include "profile.h"

extern const char *otd_src[2];
unsigned short hw_r0;
unsigned char hw_locked = 1;
int hw_check_only;

#ifndef HOST
volatile unsigned short *hw_fr;
#endif

int hw_init(void)
{
#ifdef HOST
    int r = sim_init(otd_src[0], otd_src[1]);
    if (r == 0) prof_fpga(hw_rd(0x13));
    return r;
#else
    if (prof.state == PROF_UNKNOWN) return -1;
    volatile unsigned short *ro = os_mmap_fpga_ro();
    if (!ro) return -1;
    prof_fpga(ro[0x13]);  /* design version, read through the read-only mapping before anything can be written */
    hw_fr = (prof_locked() || hw_check_only) ? ro : os_mmap_fpga();
    return hw_fr ? 0 : -1;
#endif
}

int hw_rd_ok(void)
{
#ifdef HOST
    return prof.state != PROF_UNKNOWN;
#else
    return hw_fr != 0;
#endif
}

int hw_ok(void)
{
    if (hw_locked) return 0;
#ifdef HOST
    return 1;
#else
    return hw_fr != 0;
#endif
}

int hw_reg_is_analog(unsigned reg)
{
    if (reg >= 0x16 && reg <= 0x17) return 1;                /* position DAC CH1 (data, command) */
    if (reg >= 0x1c && reg <= 0x21) return 1;                /* position DAC CH2 and the second comparator pairs */
    if (reg >= 0x24 && reg <= 0x25) return 1;
    if (reg >= 0x40 && reg <= 0x4f) return 1;               /* relays (0x40), VGA gain and the trigger source (0x41), analog test signal (0x42), the rest */
    return 0;
}

int hw_reg_allowed(unsigned reg)
{
    if (hw_locked) return 0;  /* profile check not passed: nothing is written */
    if (hw_reg_is_analog(reg)) return 0;  /* analogue front end: never from outside, whatever the list below says */
    if (reg <= 0x15) return 1;                               /* mode, divider, hold-off, counters */
    if (reg == 0x18 || reg == 0x19) return 1;                /* trigger level DAC */
    if (reg == 0x1a || reg == 0x1b) return 1;                /* video trigger level DAC */
    if (reg == 0x22 || reg == 0x23) return 1;                /* trigger sensitivity DAC */
    if (reg >= 0x2b && reg <= 0x2e) return 1;                /* frequency counter gate, FIFO clear, auto trigger */
    return 0;
}

int hw_write(unsigned reg, unsigned val)
{
    if (!hw_ok() || !hw_reg_allowed(reg)) return -1;
    hw_wr(reg, val);
    return 0;
}

void hw_clear_fifo(void)
{
    if (!hw_ok()) return;
    hw_wr(0x2d, 2);
    hw_wr(0x2d, 0);
}

void hw_read_record(struct record *r)
{
    static const signed char adc[8] = {-1, 1, -1, 1, -1, 1, -1, 1};
    unsigned count = hw_rd(0x06) & 0x7fff;
    unsigned void_groups = count > GROUPS ? count - GROUPS : 0;
    for (unsigned g = 0; g < void_groups; g++) { (void)hw_rd(0); (void)hw_rd(1); (void)hw_rd(2); (void)hw_rd(3); }
    for (int i = 0; i < GROUPS; i++) {
        unsigned w0 = hw_rd(0), w2 = hw_rd(2), w1 = hw_rd(1), w3 = hw_rd(3);
        r->ch[0][4 * i + 3] = (signed char)((w0 & 0xff) + adc[0] - 128);
        r->ch[0][4 * i + 0] = (signed char)((w0 >> 8) + adc[2] - 128);
        r->ch[0][4 * i + 1] = (signed char)((w2 & 0xff) + adc[4] - 128);
        r->ch[0][4 * i + 2] = (signed char)((w2 >> 8) + adc[6] - 128);
        r->ch[1][4 * i + 3] = (signed char)((w1 & 0xff) + adc[1] - 128);
        r->ch[1][4 * i + 0] = (signed char)((w1 >> 8) + adc[3] - 128);
        r->ch[1][4 * i + 1] = (signed char)((w3 & 0xff) + adc[5] - 128);
        r->ch[1][4 * i + 2] = (signed char)((w3 >> 8) + adc[7] - 128);
    }
    r->count = count;
    r->void_groups = void_groups;
    r->tdc = hw_rd(0x0a) & 0x3f;
    r->cnt = hw_rd(0x14) | ((unsigned)hw_rd(0x15) << 16);
    r->status = hw_rd(0x0d);
    vert_stamp(r);
    r->valid = 1;
}
