/* detect.h: signal and bus recognition of otd (C port of tools/analysis).
 * Integer arithmetic only (times in 1/256 sample, levels in counts), no libc, static memory (about 130 KB).
 * One call analyses a record of both channels and returns ranked cards. */
#ifndef OTD_DETECT_H
#define OTD_DETECT_H

#define DET_N 4064               /* samples per record (hw.h NSAMP) */
#define DET_MAXCARDS 6

enum det_kind {
    DK_NONE = 0,
    DK_DC, DK_SINE, DK_SQUARE, DK_PWM, DK_PERIODIC, DK_BURST, DK_RINGING, DK_GLITCH, DK_DIGITAL,   /* signal classes */
    DK_UART, DK_CAN, DK_DMX, DK_I2C, DK_SPI, DK_WS2812, DK_ONEWIRE,                                 /* decoded buses */
    DK_LIN, DK_MODBUS, DK_CANFD                                                                     /* LIN, Modbus RTU (over UART / RS-485), CAN FD */
};

struct det_card {
    int kind;                    /* enum det_kind */
    int bus;                     /* 1 = decoded bus */
    int valid;                   /* 1 = bus with confidence >= 60 (CAN: CRC verified): the card is shown green */
    int conf;                    /* 0..100 */
    int rank;                    /* 0..300 ranking: a bus with conf >= 60 gets +100, so it beats every generic card */
    int score;                   /* timebase comparison (autodet.card_score), x1000 */
    int partial;                 /* the record cuts the message */
    int src;                     /* 0 CH1, 1 CH2, 2 pair */
    unsigned rate;               /* UART baud, CAN bit rate, I2C SCL, SPI clock, signal frequency in Hz (0 = unknown) */
    unsigned bit_ns;             /* bit time, 0 = unknown (CAN FD: the nominal / arbitration bit) */
    unsigned rate2;              /* CAN FD: bit rate of the data phase (0 = none, rate == rate2: no bit rate switch), else 0 */
    int id;                      /* CAN / CAN FD / LIN first identifier, Modbus first address, I2C first address, SPI mode, UART frames, WS2812 pixels, DMX slots, 1-Wire bytes; -1 none */
    int tb_hint;                 /* recommended timebase index (9..22), -1 none */
    int slope;                   /* trigger edge: 0 rising, 1 falling */
    int level;                   /* trigger level in counts (middle of the channel the signal is on) */
    char title[48];              /* e.g. "CAN 500 kbit/s ID 0x2B0" */
    char l1[56], l2[56];         /* two text lines (decoded text, reasons) */
};

struct det_result {
    int n;                       /* cards, sorted by rank (best first) */
    int best;                    /* index of the card with the best timebase score (-1 none) */
    int best_score;              /* its score x1000 */
    int ch1_mid;                 /* middle of CH1 in counts (trigger level), 0 if CH1 has no signal */
    int ch1_usable;
    struct det_card c[DET_MAXCARDS];
};

/* Analyse one record (ch2 may be 0). period_ns = sample period. Returns the number of cards. */
int detect_analyze(const signed char *ch1, const signed char *ch2, unsigned period_ns, struct det_result *res);
unsigned detect_period_ns(int tb);                       /* sample period of a timebase index (same as sample_period_ns) */

#endif
