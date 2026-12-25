/* Device profile check (experimental): which scope is this, and may otd write to it?
 *
 * At every start otd reads what the scope says about itself (board, kernel, version of the original program, type name, EEPROM options, size of the
 * FPGA file and of the calibration file, display, and the FPGA design version in register 0x13) and compares it with the profile file /own/profile.json
 * (a file of the profiles folder of the package, put there by the installer). Everything must match, else otd never writes to the hardware:
 *
 *   PROF_SUPPORTED  the profile matches in every checked value: normal operation (the gates for the analog stage still apply)
 *   PROF_READONLY   the board is the one the profile describes, but this variant is not: the FPGA is mapped read-only, no register, relay, divider, VGA or
 *                   position DAC is written, no LED or backlight write; the link answers (STATUS, register reads) and says why
 *   PROF_UNKNOWN    the board is not recognised, or there is no usable profile: the FPGA and the frame buffer are not even opened, only the link runs
 *
 * `otd -P` only runs this check and exits (0 supported, 7 read-only, 8 unknown): boot.sh asks before it takes over from the original program, and leaves the
 * original program running when the answer is not 0. A value that cannot be read counts as a difference, never as a guess.
 * Host build (-DHOST): without $OTD_DEVROOT the check is skipped (the simulator is no device); with it the files of that directory play the scope. */
#ifndef OTD_PROFILE_H
#define OTD_PROFILE_H

enum { PROF_SUPPORTED = 0, PROF_READONLY = 1, PROF_UNKNOWN = 2, PROF_UNCHECKED = 3 };
enum { PR_OK = 0, PR_SIM = 1, PR_NO_PROFILE = 2, PR_BAD_PROFILE = 3, PR_MODEL = 4, PR_PLATFORM = 5, PR_VARIANT = 6, PR_FPGA = 7 };
#define PROFILE_LOCKED 4                 /* reply code of the link commands that would write to the hardware */
#define PROF_EXIT_READONLY 7
#define PROF_EXIT_UNKNOWN 8

struct prof {
    int state;                           /* PROF_* (PROF_UNCHECKED before prof_detect) */
    int reason;                          /* PR_* */
    unsigned fp;                         /* fingerprint of what was read (first 4 bytes of a SHA-256) */
    int analog_ok;                       /* the profile allows the analog writers at all ("analog_writes": "gated") */
    int fb_ok;                           /* the frame buffer is 800 x 480, 16 bit: the display may be used */
    int fpga_pending;                    /* the file checks passed, register 0x13 is not read yet */
    char id[28], name[28];               /* of the profile file */
    char why[200];                       /* the first difference, plain text */
    char sum[200];                       /* what was read: type, software, FPGA design, kernel, EEPROM options */
};
extern struct prof prof;

void prof_detect(void);                  /* file checks (before the FPGA is opened) */
void prof_fpga(unsigned reg13);          /* the design version, read through a read-only mapping; finishes the check */
int prof_locked(void);                   /* 1 unless PROF_SUPPORTED: nothing may be written to the hardware */
int prof_analog_ok(void);                /* supported and the profile allows the analog stage writers */
int prof_exit_code(void);                /* 0, PROF_EXIT_READONLY, PROF_EXIT_UNKNOWN */
const char *prof_state_name(void);       /* "supported", "readonly", "unknown", "unchecked" */
int prof_info(unsigned char *o);         /* link 0x6e op 41: [0][state][reason][fp u32][analog_ok][fb_ok] id 0 name 0 why 0 sum 0 */
int prof_banner(char *o, int n);         /* the short text for the screen of a locked otd */

#endif
