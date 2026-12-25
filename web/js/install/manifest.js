// Same remote paths and file list as tools/install.py (collect(), collect_bridge()). Pure data: no I/O here.
// Keep this in step with tools/install.py by hand; tests/install_tests.js checks the two agree on the paths.

export const REMOTE_OWN = '/own';
export const REMOTE_UI = '/own/ui';
export const REMOTE_RUN = '/dso/run.sh';
export const REMOTE_RUN_ORIG = '/dso/run.sh.orig';
export const REMOTE_BOOT = '/own/boot.sh';
export const DISABLE_FILE = '/own/disable';
export const REMOTE_PROFILE = '/own/profile.json';       // the profile of this scope: the firmware compares the live device with it before it writes anything
export const OTD_ARGS = '-t 14 -L';                 // same as boot.sh without the splash

// md5 of the vendor's own /dso/run.sh, firmware 3.40.0 (tools/install.py VENDOR_RUN_MD5)
export const VENDOR_RUN_MD5 = 'd780a04d0869377da57cd3cf2167fe45';

/**
 * Every file the installer knows about, keyed by `slot` (the id of its file-picker input in the Install tab).
 * `remote` and `mode` mirror tools/install.py's Item exactly.
 */
export const FILE_BY_SLOT = {
  otd: { slot: 'otd', label: 'otd', hint: 'target/otd/otd', remote: `${REMOTE_OWN}/otd`, mode: '755' },
  otdog: { slot: 'otdog', label: 'otdog', hint: 'target/otdog', remote: `${REMOTE_OWN}/otdog`, mode: '755' },
  bootsh: { slot: 'bootsh', label: 'boot.sh', hint: 'target/boot/boot.sh', remote: REMOTE_BOOT, mode: '755' },
  bgraw: { slot: 'bgraw', label: 'bg.raw', hint: 'ui_build/bg.raw', remote: `${REMOTE_UI}/bg.raw`, mode: '644' },
  fontbin: { slot: 'fontbin', label: 'font.bin', hint: 'ui_build/font.bin', remote: `${REMOTE_UI}/font.bin`, mode: '644' },
  ownd: { slot: 'ownd', label: 'ownd (bridge)', hint: 'target/ownd', remote: `${REMOTE_OWN}/ownd`, mode: '755' },
  runsh: { slot: 'runsh', label: 'run.sh', hint: 'target/boot/run.sh', remote: REMOTE_RUN, mode: '755' },
};

// Upload order while the Hantek program still runs (tools/install.py collect_bridge()): the small bridge only.
export const BRIDGE_SLOTS = ['ownd', 'otdog'];
// Upload order once ownd or otd answers (tools/install.py collect()), run.sh excluded (separate, confirmed step).
export const FAST_SLOTS = ['otd', 'otdog', 'bootsh', 'bgraw', 'fontbin'];
// Every slot the file picker offers, bridge files first (they are the ones that matter on a fresh scope).
export const ALL_SLOTS = ['ownd', 'otdog', 'otd', 'bootsh', 'bgraw', 'fontbin'];
