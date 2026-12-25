"""Install OpenTrace on the scope: otd, otdog, boot script and UI assets, with md5 verification.

    python3 tools/install.py --dry-run          # show what would happen, never touches USB
    python3 tools/install.py --check            # read-only: compare the device with this package
    python3 tools/install.py --identify         # read-only: which scope is this? (exit 0 known model, 3 not)
    python3 tools/install.py                    # install / update
    python3 tools/install.py --install-boot     # additionally replace /dso/run.sh (first time only)
    python3 tools/install.py --disable          # additionally create /own/disable (next boot: Hantek program only)
    python3 tools/install.py --background BILD  # additionally upload a custom background (.raw from tools/make_bg.py, or a PNG/JPG that is converted)

What runs on the scope: /own/otd (display, acquisition, USB link, sleep mode in one program) and
/own/otdog (hardware watchdog supervisor). /own/boot.sh starts them at boot; the original program only runs for the
first ~45 s because it initialises the analog front end.

How it works
  * Hantek program running (dso.exe in ps): otd is 50 KB and the shell of the original program does about 150 B/s (~10 min), so only the
    bridge goes up slowly: ownd (6 KB) and otdog (1.4 KB). Then the handover (wdg -> otdog in one
    command, original program stopped, ownd started; RAM only). Everything else goes up fast (about 790 KB/s). At the end
    ownd is stopped and otd is started.
  * otd (or the ownd bridge) running: every file goes up fast, always to "<name>.new", md5 checked, then moved into
    place. A failed transfer never leaves a half-written file at the final name. A running otd keeps running its old
    binary until the next start (reboot the scope); the installer never kills a running otd (boot.sh would start the
    Hantek program).
  * The way back is never weakened: /dso/run.sh.orig must exist before /dso/run.sh is touched; /own/disable is never
    created or removed unless you ask (--disable; `tools/ownctl.py enable` removes it).

Model check (experimental): before anything is written the installer reads which scope this is (CPU board, kernel, vendor program and
version, type name, FPGA design, FPGA file size and md5, EEPROM options, calibration file size, display) and compares it with the profiles in
profiles/. A scope that matches no profile is not touched: the installer stops with a message, the original program keeps running, and
nothing is uploaded. `--force` releases only the case "known board, unknown variant"; an unknown board is never released. See
docs/CONTRIBUTING-DEVICES.md.

Works from a source checkout (target/, ui_build/) and from the release package (same layout).
"""
import argparse
import hashlib
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXIT_REFUSED = 3                                 # the scope is not a known model: nothing was changed

REMOTE_OWN = "/own"
REMOTE_UI = "/own/ui"
REMOTE_RUN = "/dso/run.sh"
REMOTE_RUN_ORIG = "/dso/run.sh.orig"
REMOTE_BOOT = "/own/boot.sh"
REMOTE_PROFILE = "/own/profile.json"             # the profile of this scope: the firmware compares the live device with it before it writes anything
DISABLE_FILE = "/own/disable"
NOVENDOR_FILE = "/own/novendor"
REMOTE_RCS = "/etc/init.d/rcS"
REMOTE_RCS_ORIG = "/own/rcS.orig"                # the original init script, saved before the hook is added, never overwritten
RCS_HOOK = "[ -x /own/bootfill ] && /own/bootfill dump"
VENDOR_RCS_MD5 = "c3d061352923ace7160a85ad53dc7ef7"            # md5 of the init script (rcS) of firmware 3.40.0
VENDOR_RUN_MD5 = "d780a04d0869377da57cd3cf2167fe45"            # md5 of the original /dso/run.sh of firmware 3.40.0
VENDOR_KERNEL_MD5 = "ab9bd6e289df1b25836e91daab734d1b"         # md5 of the kernel partition of firmware 3.40.0
LOGO_MD5_FILE = "/own/boot_logo.md5"             # md5 of the picture we wrote to the LOGO partition: uninstall erases the partition only if it still holds exactly this
LOGO_SIZE = 768000                               # 800 x 480 RGB565
BG_SIZE = 768000                                 # a custom background is a screen: 800 x 480 RGB565
REMOTE_BG_DIR = REMOTE_UI + "/bg"                # /own/ui/bg/<name>.raw, chosen in the menu (System: BACKGROUND)
BG_NAME_MAX = 23
OTD_ARGS = "-t 14 -L"                  # same as boot.sh without the splash


class InstallError(Exception):
    pass


class ModelRefused(InstallError):
    """The scope is not a model with a profile: nothing may be written."""


def _profile_module():
    """tools/opentrace/profile.py. Imported as part of the package; if the package cannot be imported (numpy missing), the module is loaded
    without the package __init__ (profile.py and variant.py need nothing but the standard library)."""
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        from opentrace import profile as P
        return P
    except ImportError:
        import types
        pkg = types.ModuleType("opentrace")
        pkg.__path__ = [str(ROOT / "tools" / "opentrace")]
        sys.modules["opentrace"] = pkg
        from opentrace import profile as P
        return P


def md5(data):
    return hashlib.md5(data).hexdigest()


def classify_ps(ps):
    """Who runs on the scope, from its `ps` output: 'hantek' (dso.exe), 'otd' (/own/otd -t ...), 'ownd', 'unknown'.
    The logic lives in tools/ownctl.py (one place); imported lazily so that this module stays importable alone."""
    sys.path.insert(0, str(ROOT / "tools"))
    import ownctl
    return ownctl.classify_ps(ps)


@dataclass
class Item:
    local: Path
    remote: str
    mode: str                  # "755" or "644"

    @property
    def data(self):
        return self.local.read_bytes()


def _check_files(items, hint):
    missing = [str(i.local) for i in items if not i.local.is_file()]
    if missing:
        raise InstallError("missing files: " + ", ".join(missing) + f"  ({hint})")


def collect(root=ROOT, with_boot=False):
    """The files of this package, in upload order (otd, otdog, boot.sh, UI assets, optionally run.sh).
    Raises InstallError if something is missing."""
    root = Path(root)
    items = [Item(root / "target" / "otd" / "otd", f"{REMOTE_OWN}/otd", "755"),
             Item(root / "target" / "otdog", f"{REMOTE_OWN}/otdog", "755"),
             Item(root / "target" / "boot" / "boot.sh", REMOTE_BOOT, "755")]
    ui = [root / "ui_build" / n for n in ("bg.raw", "font.bin")]          # the splash is vector code in otd
    if not all(p.is_file() for p in ui):
        raise InstallError("ui_build/bg.raw or font.bin missing: run  python3 tools/ui_assets.py  first")
    items += [Item(p, f"{REMOTE_UI}/{p.name}", "644") for p in ui]
    if with_boot:
        items.append(Item(root / "target" / "boot" / "run.sh", REMOTE_RUN, "755"))
    _check_files(items, "build with: make -C target/otd arm; make -C target otdog")
    return items


class BlobItem(Item):
    """An item whose bytes are made in memory (a converted picture)."""

    def __init__(self, blob, remote, mode="644"):
        self.local, self.remote, self.mode, self._blob = Path(remote), remote, mode, blob

    @property
    def data(self):
        return self._blob


def background_item(src, name=None, root=ROOT):
    """The upload item of a custom background. `src` is a finished .raw (exactly 800x480 RGB565) or a picture (PNG/JPG: converted with tools/make_bg.py
    against the packaged chrome). The name becomes a file name on the scope and is never given to a shell unchecked: letters, digits, - and _ only."""
    src = Path(src)
    if not src.is_file():
        raise InstallError(f"background not found: {src}")
    name = src.stem if name is None else name
    if not name or len(name) > BG_NAME_MAX or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in name):
        raise InstallError(f"background name {name!r}: 1..{BG_NAME_MAX} characters, letters, digits, - and _ only (use --background-name)")
    if src.suffix.lower() == ".raw":
        blob = src.read_bytes()
        if len(blob) != BG_SIZE:
            raise InstallError(f"{src} is {len(blob)} bytes, a background has {BG_SIZE} (800 x 480 RGB565): make it with tools/make_bg.py")
    else:
        sys.path.insert(0, str(ROOT / "tools"))
        import make_bg
        try:
            blob = make_bg.convert(src, Path(root) / "ui_build" / "bg.raw")
        except (OSError, ValueError) as e:
            raise InstallError(f"cannot convert {src}: {e}")
    return BlobItem(blob, f"{REMOTE_BG_DIR}/{name}.raw")


def install_background(dev, item, out=print):
    """Upload one custom background: the same verified path as every file (<name>.new, md5, mv). Needs the fast link (otd or ownd), never the slow shell of the original program."""
    require_identity(dev)
    if dev.kind not in ("ownd", "otd"):
        raise InstallError("a background is 768 KB: it needs the fast link (otd or ownd), not the vendor shell")
    dev.sh(f"mkdir -p {REMOTE_BG_DIR}")
    put_verified(dev, item, out)


def collect_bridge(root=ROOT):
    """What goes through the slow shell when the original program runs: ownd (bridge) and otdog (watchdog)."""
    root = Path(root)
    items = [Item(root / "target" / "ownd", f"{REMOTE_OWN}/ownd", "755"),
             Item(root / "target" / "otdog", f"{REMOTE_OWN}/otdog", "755")]
    _check_files(items, "build with: make -C target ownd otdog")
    return items


# Device access. The interface is small on purpose so that tests can use a fake.

class Device:
    """What the installer needs from the scope. `kind` is 'hantek', 'ownd', 'otd' or 'unknown'."""
    kind = "otd"
    identity = None                         # result of identify(): every write function of this module asks for it (require_identity)

    def sh(self, cmd):                      # run a shell command, return its output
        raise NotImplementedError

    def put(self, remote, data):            # verified upload of one file to exactly this path
        raise NotImplementedError

    def handover(self):                     # Hantek program -> ownd, RAM only (wdg -> otdog included)
        raise NotImplementedError

    def start_otd(self):                    # ownd -> otd, RAM only
        raise NotImplementedError

    # helpers built on sh()
    def md5(self, path):
        words = self.sh(f"md5sum {path} 2>&1").split()
        return words[0] if words and len(words[0]) == 32 and all(c in "0123456789abcdef" for c in words[0]) else None

    def exists(self, path):
        return self.sh(f"[ -e {path} ] && echo yes || echo no").strip() == "yes"

    def read(self, path):
        return self.sh(f"cat {path} 2>&1")


class RealDevice(Device):
    """USB. Imports the hardware modules lazily, so --dry-run and the tests never need libusb."""

    def __init__(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import ownctl
        self._ownctl = ownctl
        self.dso, self.kind = ownctl.connect()
        self._tune()

    def _tune(self):
        import hantek
        fast = self.kind in ("ownd", "otd")
        hantek.KICK = fast
        hantek.MIN_COMMAND_GAP = 0.0 if fast else 0.1
        if fast:
            self._sync()

    def _sync(self, tries=6):
        """Replies of otd/ownd come one request late unless every request is followed by a kick frame. Probing the
        connection without the kick can leave one reply behind, which shifts every later answer by one. Send
        commands with a unique marker until the answer is the marker: then request and reply are in step."""
        import ownd_client as oc
        for i in range(tries):
            marker = f"sync{os.getpid()}x{i}"
            try:
                self.dso._flush()
                if oc.shell(self.dso, f"echo {marker}").strip() == marker:
                    return
            except oc.NotAuthorized:                      # otd with a locked shell: this PC is not paired (an update of an installed firmware needs it once; the first installation does not)
                self._pair()
                continue
            except Exception:
                pass
        raise InstallError("cannot get request and reply of the device service in step (try again)")

    def _pair(self):
        """otd runs shell commands and file transfers only for a paired PC (docs/host_api.md section 11): offer the pairing, then go on. One press of the MATH key at the scope."""
        import ownd_client as oc
        from opentrace.pairing import Pairing, PairingError

        def request(cmd, payload, token=None):
            return oc._request(self.dso, cmd, payload, retries=2, timeout=3000, token=token)
        print("The scope needs your OK: press the blinking MATH key on the scope (any other key denies; the question stays 30 s).", flush=True)
        try:
            Pairing(request).pair("OpenTrace installer", timeout=45, progress=lambda secs, text: print(f"  waiting for the key at the scope ... {secs} s", flush=True))
        except PairingError as e:
            raise InstallError(f"the scope was not paired: {e}") from None
        self.dso._otd_token = None                          # the new token is in the store: oc picks it up
        print("Paired: this PC may update the firmware on the scope (the token is kept in ~/.config/opentrace/tokens.json).", flush=True)

    def _gated(self, fn):
        import ownd_client as oc
        try:
            return fn()
        except oc.NotAuthorized:
            self._pair()
            return fn()

    def sh(self, cmd):
        if self.kind in ("ownd", "otd"):
            import ownd_client as oc
            return self._gated(lambda: oc.shell(self.dso, cmd))
        if len(cmd) > 90:
            raise InstallError(f"shell command too long for the vendor shell: {cmd}")
        return self.dso.shell(f"sh -c '{cmd}'")

    def put(self, remote, data):
        if self.kind in ("ownd", "otd"):
            import ownd_client as oc
            self._gated(lambda: oc.write_file(self.dso, remote, data))
        else:
            import run_on_scope
            run_on_scope.upload(self.dso, data, remote)     # slow, small files only

    def _reconnect(self, want, seconds=40):
        import usb.util
        deadline = time.time() + seconds
        time.sleep(5)
        while time.time() < deadline:
            try:
                usb.util.dispose_resources(self.dso.dev)        # needed before every second HantekDSO()
            except Exception:
                pass
            try:
                self.dso, self.kind = self._ownctl.connect()
                if self.kind == want:
                    self._tune()
                    return
            except SystemExit:
                pass
            time.sleep(2)
        raise InstallError(f"{want} did not come up (reboot the scope: the Hantek program returns)")

    def handover(self):
        import takeover
        import hantek
        hantek.KICK = False
        self.dso = takeover.switch_to_ownd(self.dso)        # includes the reconnect (KICK on)
        self.kind = "ownd"
        self._tune()

    def start_otd(self):
        # one command: stop the bridge, start otd (never a `sleep` above 5 s in a device shell command)
        self.sh(f"sh -c '(kill -9 $(pidof ownd); sleep 1; /own/otd {OTD_ARGS} </dev/null >/tmp/otd.out 2>&1) "
                f"</dev/null >/dev/null 2>&1 &'")
        self._reconnect("otd")


# Which scope is this? (read only, before anything is written)

def identify(dev, out=print, profiles_dir=None, force=False):
    """Reads what the scope says about itself with the fixed read-only commands of opentrace/profile.py and compares it with the profiles.
    Stores the result in dev.identity (every write function checks it) and returns it. Never writes to the scope.
    `force` releases only the verdict "variant" (known board, unknown variant), never "platform" (unknown board)."""
    P = _profile_module()
    try:
        profiles = P.load_profiles(profiles_dir)
    except P.ProfileError as e:
        raise InstallError(f"device profiles are not usable ({e}): reinstall the package (profiles/ must be next to tools/)")
    detected = P.detect(P.read_detect_texts(dev.sh))
    res = P.classify(detected, profiles)
    res["detected"] = detected
    res["forced"] = bool(force and res["force_ok"])
    res["allowed_effective"] = bool(res["allowed"] or res["forced"])
    res["profile_file"] = res["profile"] and f"{res['profile']}.json"
    dev.identity = res
    say("Identification (read only):", out)
    for line in P.summary_lines(detected):
        say("  " + line, out)
    say(f"  verdict: {res['verdict']}" + (f" ({res['name']})" if res["name"] else ""), out)
    return res


def require_identity(dev):
    """Every function that writes to the scope calls this first: no identification that allows it, no write."""
    r = getattr(dev, "identity", None)
    if not r or not r.get("allowed_effective"):
        raise ModelRefused("the scope was not identified as a model with a profile: nothing is written (python3 tools/install.py --identify shows why)")


def refusal_text(res, dev_kind):
    msg = res["message"]
    tail = " The original program keeps running." if dev_kind == "hantek" else ""
    force = (" To install anyway (the firmware then starts read-only) add --force." if res["force_ok"] else " This cannot be forced.")
    return msg + tail + force


def profile_item(res, root):
    """The profile file that goes to /own/profile.json: the one that matched, or with --force the nearest one (the firmware compares again at its start)."""
    f = Path(root) / "profiles" / res["profile_file"]
    if not f.is_file():
        raise InstallError(f"missing file: {f} (profiles/ of the package)")
    return Item(f, REMOTE_PROFILE, "644")


# The installation itself

def say(msg, out):
    out(msg)


def put_verified(dev, item, out):
    """Upload to <remote>.new, check md5, move into place. Skips files that are already identical."""
    require_identity(dev)
    data = item.data
    want = md5(data)
    if dev.md5(item.remote) == want:
        say(f"  = {item.remote} (already current)", out)
        return False
    tmp = item.remote + ".new"
    dev.sh(f"rm -f {tmp}")
    dev.put(tmp, data)
    got = dev.md5(tmp)
    if got != want:
        dev.sh(f"rm -f {tmp}")
        raise InstallError(f"md5 mismatch for {item.remote}: device {got}, expected {want}")
    dev.sh(f"chmod {item.mode} {tmp}; mv {tmp} {item.remote}; sync")
    say(f"  + {item.remote} ({len(data)} B, md5 {want[:8]})", out)
    return True


def check(dev, items, out=print):
    """Read-only comparison. Returns a list of problems (empty = device matches this package)."""
    problems = []
    say(f"  running   {dev.kind}", out)
    for it in items:
        have = dev.md5(it.remote)
        want = md5(it.data)
        state = "ok" if have == want else ("missing" if have is None else "DIFFERENT")
        say(f"  {state:9} {it.remote}", out)
        if have != want:
            problems.append(f"{it.remote}: {state}")
    problems += check_way_back(dev, out)
    return problems


def check_way_back(dev, out=print):
    """The rollback chain: run.sh -> boot.sh -> run.sh.orig, and what the next boot will do."""
    problems = []
    run = dev.read(REMOTE_RUN)
    chain = REMOTE_BOOT in run
    if chain and not dev.exists(REMOTE_RUN_ORIG):
        problems.append(f"{REMOTE_RUN_ORIG} missing: no vendor start script to fall back to")
    say(f"  {'ok' if chain else 'note':9} {REMOTE_RUN} {'calls /own/boot.sh' if chain else 'is still the vendor script (our boot chain is not installed)'}", out)
    if chain and not dev.exists(REMOTE_BOOT):
        problems.append("/own/boot.sh missing although run.sh calls it")
    disabled = dev.exists(DISABLE_FILE)
    say(f"  {'ok' if disabled else 'note':9} {DISABLE_FILE} " +
        ("present: next boot starts the vendor program only" if disabled else
         "absent: next boot starts OpenTrace (otd) after the vendor program has set up the analog stage"), out)
    return problems


def install(dev, items, bridge, out=print, with_boot=False, disable=False):
    """Returns the steps taken: "handover", "start_otd", "otd_changed"."""
    require_identity(dev)
    steps = []
    if dev.kind not in ("hantek", "ownd", "otd"):
        raise InstallError(f"cannot tell what runs on the scope (kind {dev.kind!r}); power-cycle it and retry")
    if dev.kind == "hantek":
        say("Hantek program is running. Only the bridge (ownd, otdog) goes through the slow vendor shell ...", out)
        dev.sh(f"mkdir -p {REMOTE_OWN}")
        for it in bridge:
            put_verified(dev, it, out)
        say("Handing over to ownd (watchdog to otdog, vendor program stops, RAM only) ...", out)
        dev.handover()
        steps.append("handover")
    if dev.kind not in ("ownd", "otd"):
        raise InstallError("scope is not talking to ownd or otd; cannot continue")
    say(f"{dev.kind} is running. Uploading files (fast) ...", out)
    dev.sh(f"mkdir -p {REMOTE_OWN} {REMOTE_UI}")
    boot_items = [i for i in items if i.remote == REMOTE_RUN]
    otd_changed = False
    for it in items:
        if it in boot_items:
            continue
        changed = put_verified(dev, it, out)
        if it.remote == f"{REMOTE_OWN}/otd":
            otd_changed = changed
    if with_boot:                       # the boot chain comes last
        install_boot(dev, boot_items[0], out)
    if disable and not dev.exists(DISABLE_FILE):
        dev.sh(f"touch {DISABLE_FILE}; sync")
        say(f"  + {DISABLE_FILE} created (next boot starts only the Hantek program)", out)
    if dev.kind == "ownd":
        say("Stopping ownd and starting otd ...", out)
        dev.start_otd()
        steps.append("start_otd")
    elif otd_changed:
        say("Note: the running otd is still the old binary. The new one starts at the next boot (power-cycle the scope).", out)
        steps.append("otd_changed")
    say("Checking the way back ...", out)
    problems = check_way_back(dev, out)
    if problems:
        raise InstallError("; ".join(problems))
    say("Done.", out)
    return steps


def install_boot(dev, run_item, out=print, vendor_copy=None, force=False):
    """Replace /dso/run.sh by our script. The original is copied to run.sh.orig first and never overwritten."""
    require_identity(dev)
    vendor_md5 = md5(Path(vendor_copy).read_bytes()) if vendor_copy else VENDOR_RUN_MD5
    if REMOTE_BOOT in dev.read(REMOTE_RUN):
        say(f"  = {REMOTE_RUN} already calls /own/boot.sh", out)
        if not dev.exists(REMOTE_RUN_ORIG):
            raise InstallError(f"{REMOTE_RUN_ORIG} is missing but run.sh was already replaced: restore it by hand first")
        return
    if not dev.exists(REMOTE_RUN_ORIG):
        current = dev.md5(REMOTE_RUN)
        if current != vendor_md5 and not force:
            raise InstallError(f"{REMOTE_RUN} is not the vendor script we know (md5 {current}, expected {vendor_md5}); "
                               "refusing to copy it as the fallback (use --force if you checked it)")
        dev.sh(f"cp {REMOTE_RUN} {REMOTE_RUN_ORIG}; chmod 755 {REMOTE_RUN_ORIG}; sync")
        if dev.md5(REMOTE_RUN_ORIG) != current:
            raise InstallError("copy of the vendor start script failed")
        say(f"  + {REMOTE_RUN_ORIG} saved (md5 {current[:8]})", out)
    put_verified(dev, run_item, out)


# Optional boot extras and the uninstaller: everything the installer changes outside /own is undone by uninstall().

def install_early(dev, bootfill_item, out=print, force=False):
    """Fill the screen with our background at the very top of rcS (the kernel has drawn its own picture before). One line is added after "mdev -s";
    the original rcS is saved as /own/rcS.orig first and never overwritten. An rcS we do not know is refused (--force accepts it)."""
    require_identity(dev)
    put_verified(dev, bootfill_item, out)
    cur = dev.read(REMOTE_RCS)
    if RCS_HOOK in cur:
        say(f"  = {REMOTE_RCS} already calls /own/bootfill", out)
        return
    cur_md5 = dev.md5(REMOTE_RCS)
    if not dev.exists(REMOTE_RCS_ORIG):
        if cur_md5 != VENDOR_RCS_MD5 and not force:
            raise InstallError(f"{REMOTE_RCS} is not the vendor script we know (md5 {cur_md5}, expected {VENDOR_RCS_MD5}); refusing (use --force if you checked it)")
        dev.sh(f"cp {REMOTE_RCS} {REMOTE_RCS_ORIG}; chmod 755 {REMOTE_RCS_ORIG}; sync")
        if dev.md5(REMOTE_RCS_ORIG) != cur_md5:
            raise InstallError("copy of the vendor rcS failed")
        say(f"  + {REMOTE_RCS_ORIG} saved (md5 {cur_md5[:8]})", out)
    if "mdev -s\n" not in cur:
        raise InstallError(f"{REMOTE_RCS} has no 'mdev -s' line to anchor the hook")
    new = cur.replace("mdev -s\n", "mdev -s\n" + RCS_HOOK + "\n", 1).encode()
    dev.put(REMOTE_RCS + ".new", new)
    dev.sh(f"chmod 755 {REMOTE_RCS}.new; mv {REMOTE_RCS}.new {REMOTE_RCS}; sync")
    if RCS_HOOK not in dev.read(REMOTE_RCS):
        raise InstallError("the hook is not in rcS after writing it")
    say(f"  + {REMOTE_RCS}: one line added (the screen is filled at the top of the boot)", out)


def _logo_partition_ok(dev):
    mtd = dev.read("/proc/mtd")
    return any(l.startswith("mtd1:") and '"LOGO"' in l and "00200000" in l for l in mtd.splitlines())


def _logo_flash_md5(dev, size=LOGO_SIZE):
    dev.sh(f"dd if=/dev/mtd1ro bs=1000 count={size // 1000} 2>/dev/null | md5sum > /tmp/logo_md5.txt")
    words = dev.read("/tmp/logo_md5.txt").split()
    return words[0] if words else None


def install_logo(dev, data, out=print):
    """Write our picture (raw RGB565, 768000 bytes) to the LOGO partition, which the bootloader shows before the kernel. The partition is not needed for booting."""
    require_identity(dev)
    if len(data) != LOGO_SIZE:
        raise InstallError(f"the boot logo must be {LOGO_SIZE} bytes (800 x 480 RGB565), got {len(data)}")
    if not _logo_partition_ok(dev):
        raise InstallError("mtd1 is not the 2 MiB LOGO partition: not touching it")
    want = md5(data)
    if dev.exists(LOGO_MD5_FILE) and dev.read(LOGO_MD5_FILE).strip() == want and _logo_flash_md5(dev) == want:
        say("  = boot logo already in the LOGO partition", out)
        return
    dev.put("/tmp/boot_logo.bin", data)
    dev.sh("flash_eraseall /dev/mtd1; nandwrite -p /dev/mtd1 /tmp/boot_logo.bin; sync")
    if _logo_flash_md5(dev) != want:
        raise InstallError("the LOGO partition does not read back identical after writing; erase it with --uninstall")
    dev.sh("rm -f /tmp/boot_logo.bin")
    dev.put(LOGO_MD5_FILE, (want + "\n").encode())
    say("  + boot logo written to the LOGO partition (read back identical)", out)


def uninstall(dev, out=print, purge=False):
    """Undo what the installer changed outside /own, restore the original boot chain, and (with purge) remove /own. Returns the list of things done.
    The kernel is never touched; a modified kernel is reported (restore: tools/flash_kernel.py restore, developers only)."""
    done = []
    if dev.kind not in ("hantek", "ownd", "otd"):
        raise InstallError(f"cannot tell what runs on the scope (kind {dev.kind!r}); power-cycle it and retry")
    if dev.exists(REMOTE_RUN_ORIG):
        if REMOTE_BOOT in dev.read(REMOTE_RUN):
            dev.sh(f"cp {REMOTE_RUN_ORIG} {REMOTE_RUN}; chmod 755 {REMOTE_RUN}; sync")
            if dev.md5(REMOTE_RUN) != dev.md5(REMOTE_RUN_ORIG):
                raise InstallError("restoring /dso/run.sh failed")
            say(f"  - {REMOTE_RUN} restored from {REMOTE_RUN_ORIG} (the next boot starts only the Hantek program)", out)
            done.append("run.sh")
    elif REMOTE_BOOT in dev.read(REMOTE_RUN):
        raise InstallError(f"{REMOTE_RUN_ORIG} is missing but run.sh calls /own/boot.sh: refusing to continue, restore it by hand")
    if RCS_HOOK in dev.read(REMOTE_RCS):
        if not dev.exists(REMOTE_RCS_ORIG) or dev.md5(REMOTE_RCS_ORIG) != VENDOR_RCS_MD5:
            raise InstallError(f"{REMOTE_RCS} has our hook but {REMOTE_RCS_ORIG} is missing or not the vendor script: restore it by hand")
        dev.sh(f"cp {REMOTE_RCS_ORIG} {REMOTE_RCS}; chmod 755 {REMOTE_RCS}; sync")
        if dev.md5(REMOTE_RCS) != VENDOR_RCS_MD5:
            raise InstallError("restoring rcS failed")
        say(f"  - {REMOTE_RCS} restored (md5 {VENDOR_RCS_MD5[:8]})", out)
        done.append("rcS")
    if dev.exists(NOVENDOR_FILE):
        dev.sh(f"rm -f {NOVENDOR_FILE}")
        say(f"  - {NOVENDOR_FILE} removed (the Hantek program initialises the analog stage again)", out)
        done.append("novendor")
    if dev.exists(LOGO_MD5_FILE):
        ours = dev.read(LOGO_MD5_FILE).strip()
        if _logo_partition_ok(dev) and _logo_flash_md5(dev) == ours:
            dev.sh("flash_eraseall /dev/mtd1; sync")
            say("  - LOGO partition erased (it held exactly our picture)", out)
            done.append("logo")
        else:
            say("  = LOGO partition differs from what we wrote: left alone", out)
        dev.sh(f"rm -f {LOGO_MD5_FILE}")
    kmd5 = None
    try:
        dev.sh("dd if=/dev/mtd2ro bs=131072 count=32 2>/dev/null | md5sum > /tmp/k_md5.txt")
        w = dev.read("/tmp/k_md5.txt").split()
        kmd5 = w[0] if w else None
    except Exception:
        pass
    if kmd5 and kmd5 != VENDOR_KERNEL_MD5:
        say("  ! the kernel partition is not the vendor kernel (modified by a developer tool). Not touched here: restore it with tools/flash_kernel.py restore.", out)
    dev.sh(f"rm -f {REMOTE_OWN}/bootfill")
    if purge:
        dev.sh(f"rm -rf {REMOTE_OWN}/ui; rm -f {REMOTE_OWN}/otd {REMOTE_OWN}/otd.prev {REMOTE_OWN}/otdog {REMOTE_OWN}/boot.sh {REMOTE_OWN}/count {REMOTE_OWN}/disable {REMOTE_OWN}/rcS.orig")
        say(f"  - our files in {REMOTE_OWN} removed (--purge)", out)
        done.append("purge")
    say("Done. Power-cycle the scope: it starts the Hantek program only.", out)
    return done


def plan(items, bridge, out, with_boot=False, disable=False):
    out("Dry run, no device access. Plan:")
    out("  0. Which scope is this? Read only, before anything is written: board, kernel, vendor program version, type name, FPGA design, FPGA file")
    out("     size and md5, EEPROM options, calibration file size, display. Compared with profiles/*.json: a scope without a profile is not touched")
    out(f"     (the original program keeps running). Then the matching profile goes to {REMOTE_PROFILE} first (the firmware checks it at every start).")
    out("  Connect and look at `ps`: dso.exe = Hantek program, '/own/otd -t' = otd, '/own/ownd' = bridge.")
    out("  A. Hantek program running (slow vendor shell, about 150 B/s): only the bridge goes up")
    for it in bridge:
        out(f"       {it.remote:20} <- {it.local.name:8} {len(it.data):>8} B  md5 {md5(it.data)}")
    out("       then handover: wdg -> otdog in one command, vendor program stopped, ownd started (RAM only)")
    out("  B. ownd or otd running (fast, about 790 KB/s): every file as <name>.new, md5 check, mv")
    for it in items:
        out(f"       {it.remote:20} <- {it.local.name:8} {len(it.data):>8} B  md5 {md5(it.data)}")
    out("  C. from ownd: stop ownd, start otd; from otd: a changed otd binary runs after the next boot")
    if with_boot:
        out("  D. /dso/run.sh: save the vendor script as run.sh.orig first (never overwritten), replace run.sh last")
    out("  " + (f"{DISABLE_FILE} will be created (next boot: Hantek program only)" if disable
               else f"{DISABLE_FILE} is not touched (create it with --disable, remove it with tools/ownctl.py enable)"))
    out("  Verify that /dso/run.sh.orig exists whenever run.sh calls /own/boot.sh. The fallback is never removed.")


def usb_hint():
    """What to check when the scope cannot be opened, per platform."""
    if sys.platform.startswith("win"):
        return ("Windows: the scope needs the WinUSB driver (install it once with Zadig: select the Hantek device, USB ID 049F 505A, "
                "driver WinUSB) and the USB cable must be in the rear USB-B port. See install.ps1 / docs/INSTALL.md.")
    if sys.platform == "darwin":
        return "macOS: install libusb (brew install libusb), connect the rear USB-B port and close other programs that use the scope."
    return "Linux: is the udev rule installed (tools/70-hantek-dso.rules, then replug)? Or run the installer as root."


def _utf8_console():
    """Windows consoles default to a legacy code page: never fail on a character."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv=None, device_factory=RealDevice, out=print):
    _utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="list the plan, do not touch USB")
    ap.add_argument("--check", action="store_true", help="read-only: compare the device with this package")
    ap.add_argument("--identify", action="store_true", help="read-only: which scope is this, is it a model with a profile? (exit 0 yes, 3 no; nothing is written)")
    ap.add_argument("--install-boot", action="store_true", help="also replace /dso/run.sh (keeps run.sh.orig)")
    ap.add_argument("--disable", action="store_true", help="also create /own/disable (next boot starts the Hantek program only)")
    ap.add_argument("--install-early", action="store_true", help="also fill the screen at the very top of the boot (/own/bootfill + one line in rcS, keeps /own/rcS.orig)")
    ap.add_argument("--background", metavar="BILD", help="also upload a custom background to /own/ui/bg (a .raw from tools/make_bg.py or a PNG/JPG; md5 checked). Choose it in the menu: System, BACKGROUND")
    ap.add_argument("--background-name", metavar="NAME", help="name of the background on the scope (default: the file name without extension)")
    ap.add_argument("--install-logo", action="store_true", help="also write our boot logo to the LOGO partition (the bootloader shows it before the kernel; read back and checked)")
    ap.add_argument("--uninstall", action="store_true", help="undo the boot chain: restore run.sh and rcS, remove /own/novendor, erase our logo; with --purge also our files in /own")
    ap.add_argument("--purge", action="store_true", help="with --uninstall: also remove our files in /own")
    ap.add_argument("--force", action="store_true", help="accept an unknown run.sh / rcS as the fallback (with --install-boot / --install-early); "
                    "also installs on a known board whose variant has no profile (the firmware then runs read-only). Never releases an unknown board")
    ap.add_argument("--root", default=str(ROOT), help="package or source directory (default: this checkout)")
    args = ap.parse_args(argv)
    try:
        if args.uninstall and args.dry_run:
            out("Dry run, no device access. --uninstall would: restore /dso/run.sh from run.sh.orig, restore /etc/init.d/rcS from /own/rcS.orig, remove /own/novendor, "
                "erase the LOGO partition if it still holds exactly our picture, remove /own/bootfill" + (", remove our files in /own (--purge)" if args.purge else "") + ".")
            return 0
        items = collect(args.root, with_boot=args.install_boot) if not (args.uninstall or args.identify) else []
        bridge = [] if (args.check or args.uninstall or args.identify) else collect_bridge(args.root)
        bg_item = background_item(args.background, args.background_name, args.root) if args.background else None
        if args.dry_run:
            plan(items, bridge, out, args.install_boot, args.disable)
            if bg_item:
                out(f"  E. custom background: {bg_item.remote} <- {len(bg_item.data)} B  md5 {md5(bg_item.data)}  (after the files above, same verified upload)")
            return 0
        try:
            dev = device_factory()
        except (InstallError, KeyboardInterrupt):
            raise
        except (OSError, ValueError, SystemExit, ImportError) as e:        # no device, no libusb backend, no permission
            raise InstallError(f"cannot open the scope: {e}. {usb_hint()}")
        names = {"otd": "OpenTrace (otd)", "ownd": "bridge (ownd)", "hantek": "Hantek vendor program"}
        out(f"Connected: {names.get(dev.kind, 'unknown program')}")
        if args.uninstall:                                  # takes back what we installed: no model check needed (it only restores the saved originals)
            uninstall(dev, out, purge=args.purge)
            return 0
        res = identify(dev, out, Path(args.root) / "profiles", force=args.force and not args.check and not args.identify)
        if not res["allowed_effective"]:
            out("Not a scope OpenTrace may be installed on:")
            out(refusal_text(res, dev.kind))
            return EXIT_REFUSED
        if res["forced"]:
            out(f"--force: installing on a variant without a profile ({res['name']} board). The firmware starts read-only on it and writes nothing to the hardware.")
        if args.identify:
            out("Known model: " + (f"{res['name']} ({res['support']})" if res.get("support") else res["name"]))
            return 0
        pitem = profile_item(res, args.root)
        items = [pitem] + items                              # the profile first: a new otd must never find the old or no profile
        if args.check:
            problems = check(dev, items + ([bg_item] if bg_item else []), out)
            out("Device matches this package." if not problems else "Differences: " + "; ".join(problems))
            return 0 if not problems else 1
        install(dev, items, bridge, out, with_boot=args.install_boot, disable=args.disable)
        if bg_item:
            install_background(dev, bg_item, out)
        if args.install_early:
            install_early(dev, Item(Path(args.root) / "target" / "bootfill", f"{REMOTE_OWN}/bootfill", "755"), out, force=args.force)
        if args.install_logo:
            logo = Path(args.root) / "ui_build" / "boot_logo.rgb565"
            if not logo.is_file():
                raise InstallError("ui_build/boot_logo.rgb565 missing: run  python3 tools/make_boot_logo.py  first")
            install_logo(dev, logo.read_bytes(), out)
        return 0
    except ModelRefused as e:
        out(f"ERROR: {e}")
        return EXIT_REFUSED
    except InstallError as e:
        out(f"ERROR: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
