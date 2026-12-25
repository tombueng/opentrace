#!/bin/sh
# Replaced 2026-12-01. The original start script is kept as run.sh.orig and is the fallback of everything below.
cd /
if [ -x /own/boot.sh ]; then
    /own/boot.sh && exit 0      # status 0: boot.sh has started one of the two programs
fi
exec /dso/run.sh.orig           # boot.sh missing or broken
