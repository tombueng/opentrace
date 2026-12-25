#!/bin/sh
# Build dist/opentrace-<version>.tar.gz and .zip (see tools/package.py). Build the binaries first:
#   make -C target/otd arm; make -C target otdog ownd; python3 tools/ui_assets.py
cd "$(dirname "$0")/.." && exec python3 tools/package.py "$@"
