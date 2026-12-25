/* sound_help.inc: explanations of the UTILITY entries of sound.c (same form as menu_help.inc, included by menu.c) */
static const struct { unsigned char pg, e; const char *t; } snd_help_tab[] = {
    {PG_SYS, 9, "Buzzer on or off, and how loud: Quiet, Normal, Loud.|Alarm, key clicks, ticks and jingles all follow it."},
    {PG_SYS, 10, "A short click for every key press and every knob step.|Quick turning gives a rattle, not a long tone."},
    {PG_SYS, 11, "Geiger: Events = a tick per triggered record, trigger hit,|mask fail; bus error = double tick. Max 30/s, then a rattle.|Every record = a tick per acquired record."},
    {PG_SYS, 14, "Start jingle and the tones for pin / unpin, autoset done,|tour on / off. Tones = pitch sequence, Sample = 1-bit sample|(tests sample playback). Off = no jingle."},
    {PG_DISP, 13, "A rising three-step tone once when the bus view locks on a bus|(\"bus sure\"). Off = silent. The Geiger ticks of bus errors and|glitches are set by GEIGER."},
    {PG_DISP, 12, "UI zoom 100 / 125 / 150 %: bigger F-menu tiles and text,|taller cards in the knob menu. 150 % leaves less room for the|traces; the bus view and the cards keep their size."},
    {PG_SYS, 15, "Drive the buzzer pin and timer directly, not through the driver:|no kernel log line per click. On = try it; if it is silent,|switch it off again (the driver tone is the safe way)."},
};
