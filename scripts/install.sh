#!/bin/sh
# Thin wrapper around tools/install.py: checks the Python dependencies, then hands over all arguments.
#   scripts/install.sh --dry-run | --check | (no argument: install/update) | --install-boot | --disable
set -eu
cd "$(dirname "$0")/.."
python3 - <<'PY' || { echo "Missing Python modules. Install them with:  pip install -r tools/requirements.txt" >&2; exit 1; }
import importlib, sys
missing = [m for m in ("usb", "numpy") if importlib.util.find_spec(m) is None]
sys.exit(1 if missing else 0)
PY
exec python3 tools/install.py "$@"
