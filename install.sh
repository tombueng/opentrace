#!/usr/bin/env bash
# OpenTrace installer for a Hantek DSO5072P on Linux and macOS.
#   ./install.sh                install: check the PC, show the plan, ask, install
#   ./install.sh --yes          no questions (the way back to the original program is kept, md5 checks stay on)
#   ./install.sh --dry-run      check the PC and show the plan, never touches the scope or the system
#   ./install.sh --check        additionally read the scope (changes nothing) and compare it with this package
#   ./install.sh --autostart    also start OpenTrace at every power-up (default: ask; --no-autostart: never)
#   ./install.sh --uninstall    go back to the original program (add --yes to skip the question, --purge to also delete our files on the scope)
# Needs: the scope switched on, its rear USB-B port connected to this computer. Guide: docs/INSTALL.md
# From a release archive the firmware is already built. From a source checkout it is built here (needs the ARM compiler).
set -euo pipefail
cd "$(dirname "$0")"

YES=0; DRY=0; CHECK=0; UNINSTALL=0; PURGE=0; AUTOSTART=ask
for a in "$@"; do
  case "$a" in
    --yes|-y) YES=1;;
    --dry-run) DRY=1;;
    --check) CHECK=1;;
    --uninstall) UNINSTALL=1;;
    --purge) PURGE=1;;
    --autostart) AUTOSTART=yes;;
    --no-autostart) AUTOSTART=no;;
    -h|--help) sed -n 2,9p "$0" | sed 's/^# \{0,1\}//'; exit 0;;
    *) echo "unknown option: $a (try --help)"; exit 2;;
  esac
done

OS=$(uname -s)
case "$OS" in Linux|Darwin) ;; *) echo "This script is for Linux and macOS. On Windows use install.ps1."; exit 1;; esac

say()  { printf '\n== %s\n' "$*"; }
note() { printf '   %s\n' "$*"; }
ask()  { [ "$YES" = 1 ] && return 0; local r; read -r -p "$1 [y/N] " r || return 1; [[ "$r" =~ ^[yY] ]]; }
# run a system-changing command, or only say what would run (--dry-run)
doit() { if [ "$DRY" = 1 ]; then note "(dry run) would run: $*"; else "$@"; fi; }

PY=python3
VENV=.venv

# ------------------------------------------------------------------------------------------ 1 PC tools
printf '\nOpenTrace is experimental software, tested on one DSO5072P. The original program stays as the way back; use this at your own risk.\n'
say "1/5 This computer: Python, pyusb, libusb"
command -v python3 >/dev/null || {
  echo "python3 is missing."
  if [ "$OS" = Darwin ]; then echo "Install it with:  brew install python    (or from https://www.python.org/downloads/)"
  else echo "Install it with:  sudo apt install python3 python3-venv python3-pip    (Fedora: sudo dnf install python3)"; fi
  exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "Python 3.10 or newer is needed (found: $(python3 -V 2>&1))."; exit 1; }
note "$(python3 -V 2>&1)"

have_modules() { "$1" -c 'import usb.core, numpy' 2>/dev/null; }
if [ -x "$VENV/bin/python" ] && have_modules "$VENV/bin/python"; then
  PY="$VENV/bin/python"; note "using the Python environment in ./$VENV"
elif have_modules python3; then
  note "pyusb and numpy are already available"
elif [ "$DRY" = 1 ]; then
  note "(dry run) pyusb and numpy are missing: a Python environment ./$VENV would be created and tools/requirements.txt installed"
else
  note "pyusb and numpy are missing. They are installed into a private environment ./$VENV (nothing system-wide)."
  if ask "Create ./$VENV and install tools/requirements.txt?"; then
    if python3 -m venv "$VENV" 2>/dev/null; then
      "$VENV/bin/python" -m pip install --quiet --upgrade pip || true
      "$VENV/bin/python" -m pip install -r tools/requirements.txt
      PY="$VENV/bin/python"
    else
      rm -rf "$VENV"
      note "python3 -m venv is not available here (Debian/Ubuntu: sudo apt install python3-venv); trying pip --user"
      python3 -m pip install --user -r tools/requirements.txt \
        || python3 -m pip install --user --break-system-packages -r tools/requirements.txt \
        || { echo "pip failed. Install the modules by hand:  pip install -r tools/requirements.txt"; exit 1; }
    fi
  else
    echo "Stopped: install the modules yourself (pip install -r tools/requirements.txt) and run this script again."; exit 1
  fi
fi

if [ "$OS" = Darwin ]; then
  if "$PY" -c 'import libusb_package' 2>/dev/null || [ -e /opt/homebrew/lib/libusb-1.0.dylib ] || [ -e /usr/local/lib/libusb-1.0.dylib ]; then
    note "libusb found"
  elif command -v brew >/dev/null; then
    note "libusb is missing."
    if [ "$DRY" = 1 ]; then note "(dry run) would run: brew install libusb"
    elif ask "Run  brew install libusb ?"; then brew install libusb; else note "skipped: the scope cannot be opened without libusb"; fi
  else
    note "libusb is missing. Install Homebrew (https://brew.sh) and run  brew install libusb  (pip install libusb-package also works)."
  fi
else
  if ldconfig -p 2>/dev/null | grep -q 'libusb-1.0' || "$PY" -c 'import ctypes.util, sys; sys.exit(0 if ctypes.util.find_library("usb-1.0") else 1)' 2>/dev/null; then
    note "libusb-1.0 found"
  else
    note "libusb-1.0 is missing. Install it with:  sudo apt install libusb-1.0-0    (Fedora: sudo dnf install libusb1)"
  fi
fi

# ------------------------------------------------------------------------------------------ uninstall: short path
if [ "$UNINSTALL" = 1 ]; then
  say "Going back to the original program"
  cat <<'T'
What this does (on the scope, over USB):
  - /dso/run.sh is restored from /dso/run.sh.orig, the optional early-boot hook and our boot logo are removed
  - OpenTrace stops starting at power-up; after the next power-cycle the scope runs the original program again
  - without --purge our files in /own stay on the scope (harmless, and a later install is faster)
T
  ARGS=(--uninstall); [ "$PURGE" = 1 ] && ARGS+=(--purge)
  if [ "$DRY" = 1 ]; then "$PY" tools/install.py "${ARGS[@]}" --dry-run; exit 0; fi
  ask "Restore the original program now?" || { echo "stopped, nothing changed"; exit 0; }
  "$PY" tools/install.py "${ARGS[@]}"
  cat <<'T'

Done. Power-cycle the scope: it starts the original program.
Removing this computer's side is optional: delete this folder (and ./.venv inside it)
T
  [ "$OS" = Linux ] && echo "and, if you installed it, /etc/udev/rules.d/70-hantek-dso.rules (sudo rm it, then: sudo udevadm control --reload)."
  exit 0
fi

# ------------------------------------------------------------------------------------------ 2 firmware
say "2/5 Firmware and UI assets"
if [ -x target/otd/otd ] && [ -x target/otdog ] && [ -x target/ownd ] && [ -f ui_build/bg.raw ] && [ -f ui_build/font.bin ]; then
  note "prebuilt firmware and UI assets found"
else
  note "no prebuilt firmware here: building from source"
  command -v arm-linux-gnueabi-gcc >/dev/null || {
    echo "The ARM compiler is missing. Either use a release archive (it contains the built firmware) or install it:"
    if [ "$OS" = Darwin ]; then echo "  there is no simple macOS package; use a release archive instead"
    else echo "  sudo apt install gcc-arm-linux-gnueabi binutils-arm-linux-gnueabi make"; fi
    exit 1; }
  doit make -C target/otd arm
  doit make -C target otdog ownd
  doit "$PY" tools/ui_assets.py
fi

# ------------------------------------------------------------------------------------------ 3 USB permission
say "3/5 USB access"
if [ "$OS" = Darwin ]; then
  note "macOS needs no driver or permission rule. Close other programs that use the scope."
else
  RULE=tools/70-hantek-dso.rules
  DEST=/etc/udev/rules.d/70-hantek-dso.rules
  # the rule gives access without root AND releases the kernel driver cdc_subset (it takes the scope for a USB network card and would block the web app)
  if [ -e "$DEST" ] && cmp -s "$RULE" "$DEST"; then note "udev rule already installed"
  elif [ "$DRY" = 1 ]; then note "(dry run) would install $RULE into /etc/udev/rules.d (needs sudo): access without root, and the kernel driver cdc_subset is released for the web app"
  elif ask "Install/update the udev rule (needs sudo): access without root and no kernel driver in the way of the web app?"; then
    sudo cp "$RULE" "$DEST" && sudo udevadm control --reload && sudo udevadm trigger
    # release the driver that is bound right now, so no replug is needed
    for d in /sys/bus/usb/drivers/cdc_subset/[0-9]*:*; do
      [ -e "$d" ] || continue
      dev=$(dirname "$(readlink -f "$d")")
      if [ "$(cat "$dev/idVendor" 2>/dev/null)" = 049f ] && [ "$(cat "$dev/idProduct" 2>/dev/null)" = 505a ]; then
        echo -n "$(basename "$d")" | sudo tee /sys/bus/usb/drivers/cdc_subset/unbind >/dev/null && note "released kernel driver cdc_subset from $(basename "$d")"
      fi
    done
    note "done (if the scope is not found, unplug and replug the USB cable once)"
  else note "skipped: install $RULE into /etc/udev/rules.d yourself"; fi
fi

# ------------------------------------------------------------------------------------------ 4 probe
say "4/5 Plan and probe"
"$PY" tools/install.py --dry-run | tail -25
if [ "$DRY" = 1 ] && [ "$CHECK" = 0 ]; then echo; echo "dry run: nothing was written to the scope or the system"; exit 0; fi
echo; echo "Reading the scope (changes nothing):"
RC=0; "$PY" tools/install.py --check || RC=$?
if [ "$RC" = 3 ]; then
  echo; echo "Stopped: this scope is not a model OpenTrace knows (see above). Nothing was written, the original program keeps running."
  echo "How to help with a profile for your model: docs/CONTRIBUTING-DEVICES.md"; exit 3
fi
[ "$RC" = 0 ] || note "(differences or no connection: see the messages above)"
[ "$CHECK" = 1 ] && exit 0
[ "$DRY" = 1 ] && { echo; echo "dry run: nothing was written to the scope or the system"; exit 0; }

# ------------------------------------------------------------------------------------------ 5 install
say "5/5 Install"
cat <<'T'
First time on a scope that still runs the original program:
  - the installer uploads a small bridge, hands over to it (RAM only), uploads OpenTrace, and starts it
  - the start script /dso/run.sh is replaced only with autostart (the original is kept as run.sh.orig)
  - without autostart a power-cycle brings the original program back: a safe first try
T
ask "Install OpenTrace now?" || { echo "stopped, nothing installed"; exit 0; }
"$PY" tools/install.py
echo
case "$AUTOSTART" in
  yes) "$PY" tools/install.py --install-boot;;
  no) ;;
  *) if [ "$YES" = 0 ] && ask "Start OpenTrace by itself at every power-up (the original program stays as the fallback)?"; then "$PY" tools/install.py --install-boot; fi;;
esac
echo; echo "Done. Back to the original program any time:  ./install.sh --uninstall   (details: docs/INSTALL.md)"
