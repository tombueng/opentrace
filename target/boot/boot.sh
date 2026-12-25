#!/bin/sh
# OpenTrace start with a safety net. Called by /dso/run.sh at boot.
#
#  - /own/disable exists                       -> only the original program (the old default)
#  - three starts in a row never became healthy -> only the original program
#  - otd exits (quit command, crash)           -> the original program is started again
#  - `otd -P` (device profile check, target/otd/profile.h) says this is not the unit its profile describes (exit status other than 0)
#                                              -> the original program keeps running, nothing of ours takes over, nothing is written to the hardware
#
# How it works: the original program still initialises the analog front end (relays, gain, FPGA configuration).
# We start it, give it time to settle, stop it and let otd (display, acquisition, USB link) take over.
# A start is healthy once otd has been running for 90 s (the counter is cleared by a background job) or the PC
# wrote 0 to /own/count. The hardware watchdog is fed by otdog, which stops feeding when /tmp/otd.hb stops
# changing: a hung otd resets the scope, the counter counts, after three bad starts the original program stays.
#
# Exit status 0 means "a program was started, run.sh has nothing left to do". The original program must never be
# started twice at the same time.
cd /
N=$(cat /own/count 2>/dev/null)
[ -z "$N" ] && N=0
N=$((N + 1))
echo $N > /own/count
sync
if [ -f /own/disable ] || [ "$N" -gt 3 ] || [ ! -x /own/otd ]; then
    /dso/run.sh.orig
    exit 0
fi
# watchdog supervisor instead of the original feeder wdg (one command line: the watchdog must not run unfed)
if [ -x /own/otdog ] && [ ! -f /own/nodog ]; then
    kill $(pidof wdg) 2>/dev/null; /own/otdog </dev/null >/dev/null 2>&1 &
fi
# /own/novendor: no original program at all. The FPGA is configured and /dev/dso-fpga exists before run.sh (rcS loads the modules), so otd only has to write the
# analog front end itself (-K: relays, gain, DACs from the calibration file). The counter above still falls back to the original program after three bad starts,
# and so does an exit of otd. Without /own/chk1kb-compatible calibration (/param/sav/chk1kb_091023) otd reports the failure on the screen and the front end stays unset.
if [ -f /own/novendor ]; then
    for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do [ -e /dev/dso-fpga ] && break; sleep 1; done
    # which unit is this? Not the one the profile describes: no cold start of the analog stage (-K), the original program does its own
    if ! /own/otd -P </dev/null >/tmp/otd.out 2>&1; then
        echo 0 > /own/count
        /dso/run.sh.orig
        exit 0
    fi
    ( sleep 90; pidof otd >/dev/null && echo 0 > /own/count ) </dev/null >/dev/null 2>&1 &
    ARGS="-t 14 -L -K $(cat /own/novendor 2>/dev/null | head -c 5)"
    case "$ARGS" in *"-K "|*"-K  ") ARGS="-t 14 -L -K 7,7" ;; esac
    [ -f /own/nosplash ] || ARGS="$ARGS -S"
    /own/otd $ARGS </dev/null >/tmp/otd.out 2>&1
    rm -f /tmp/otd.hb
    /dso/run.sh.orig
    exit 0
fi
/dso/run.sh.orig
sleep $(cat /own/settle 2>/dev/null || echo 45)
# which unit is this? (reads only; the FPGA design is read through a read-only mapping). Not the one the profile describes, or no profile: the original program
# keeps running as it is and we do not take over. This is a clean outcome, not a failed start: the counter goes back to 0.
if ! /own/otd -P </dev/null >/tmp/otd.out 2>&1; then
    echo 0 > /own/count
    exit 0
fi
kill -9 $(pidof dsod) 2>/dev/null
sleep 1
kill -9 $(pidof dso.exe) 2>/dev/null
sleep 2
( sleep 90; pidof otd >/dev/null && echo 0 > /own/count ) </dev/null >/dev/null 2>&1 &
ARGS="-t 14 -L"
[ -f /own/nosplash ] || ARGS="$ARGS -S"
/own/otd $ARGS </dev/null >/tmp/otd.out 2>&1
rm -f /tmp/otd.hb
/dso/run.sh.orig
exit 0
