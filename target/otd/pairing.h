/* Pairing for the shell command of the link (docs/host_api.md section 11).
 *
 * Link command 0x11 runs any Linux shell command and is served only with a token: the client asks (PAIR_REQUEST 0x51 op 0), the scope shows a
 * modal question and blinks ONE key (MATH, VT-MATH-MENU); pressing it at the scope allows. The device then makes a random token (128 bit from
 * /dev/urandom), keeps only its SHA-256 and hands the token to the client that knows the request nonce. Locked requests are wrapped:
 * AUTH 0x52 [token 16][inner command][inner payload]. The rest of the link is open. State, paired.cfg, screen and menu: pairing.c, pairing_ui.inc. */
#ifndef OTD_PAIRING_H
#define OTD_PAIRING_H

#define PAIR_MAX 8                 /* paired clients at most */
#define PAIR_LABEL 24              /* characters of a label */
#define PAIR_KEY 23                /* the allowing key: index of VT-MATH-MENU in the key table (menu.c); LED bit 0x20 */

/* link (link.c) */
void pair_poll(void);                                                    /* every link poll: time limits, wipes a delivered token */
int pair_unwrap(unsigned *cmd, const unsigned char **pl, int *n);        /* AUTH frame: strips token and checks it; 1 = go on with the inner request, 0 = answered (bad frame) */
int pair_gate(unsigned head, unsigned cmd, const unsigned char *pl, int n);  /* 1 = serve, 0 = refused and answered ("not authorized (pair first)"); gates 0x10, 0x11, 0x50, 0x7d, 0x7e, PAIR list / revoke */
void pair_frame_done(void);                                              /* after a frame: no token is current any more */
void pair_link(const unsigned char *pl, int n);                          /* 0x51 PAIR: op 0 request, 1 status, 2 list, 3 revoke (own token), 4 info */
int pair_status_tail(unsigned char *out);                                /* PAIR op 4 (INFO): [flags][count][device id 8]; returns the length */

/* keys (menu.c panel_key_q, ui_key) */
int pair_modal(void);                                                    /* a question, list or confirmation is shown: it takes every key */
void pair_key(int idx, int injected);                                    /* panel key press (idx < 0 = knob turn or release: ignored); injected: code came over the link (0x6e op 22) */

/* LED (led.c) */
int pair_led(unsigned now_ms);                                           /* -1 = not asking, else 0 / 1: blink of the allowing key (300 ms steps) */

/* screen (ui.c, pairing_ui.inc) */
enum { PU_NONE, PU_ASK, PU_LIST, PU_CONFIRM };
int pair_ui_mode(void);
const char *pair_ui_label(void);                                         /* the label of the asking client */
unsigned pair_ui_left_ms(void);                                          /* time left of the question (or the confirmation) */
unsigned pair_ui_total_ms(void);
int pair_ui_count(void);                                                 /* paired clients */
int pair_ui_row(int i, char *label, char *age);                          /* row i of the list: label, age text; 0 = no such row */
unsigned pair_ui_gen(void);                                              /* changes when the screen layer appears, goes or changes its content */

/* menu (menu.c, page System entries 16 and 17) */
int pair_menu_item(int i, const char **label, char *value, int *state);
void pair_menu_press(int i);

#endif
