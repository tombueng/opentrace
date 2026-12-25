// Plain-words, action-oriented explanations for installer failures (every message says what to do next). USB-level failures go through js/errors.js;
// this module adds the installer-specific ones (InstallError, InstallProtocolError, a StepError wrapping either).
import { explainUsbError } from '../errors.js';
import { StepError } from './steps.js';
import { isPairingError, explainPairingError } from '../pairing.js';

const BY_KIND = {
  'no-reply': () => ({
    title: 'The scope does not answer',
    steps: ['Neither the vendor program nor ownd/otd answered the echo probe.',
      'Wait a bit (the vendor program needs about 45 s after power-on before otd takes over) and click "Check" again.',
      'Unplug and re-plug the USB cable, then retry. If this keeps happening, use `python3 tools/install.py --check` on the command line for a second opinion.'],
  }),
  state: (e) => ({ title: 'Not safe to continue from this state', steps: [e.message,
    'Nothing was changed. This page never guesses at an unknown or unexpected state.',
    'Click "Check" to re-read the device. If it still says "unknown", use `python3 tools/install.py --check` on the command line for a closer look (it can read more than this page shows).'] }),
  md5: (e) => ({
    title: 'A transfer was corrupted (harmless: nothing was changed)', steps: [e.message,
      'The half-written file was removed on the device under its temporary name; the final file was never touched (the installer always writes "<name>.new" first, checks its md5, and only then renames it).',
      'Click "Install / Update" again. If it keeps failing, try another USB cable or port.'],
  }),
  write: (e) => ({
    title: 'A file transfer failed', steps: [e.message,
      'Nothing was renamed onto its final name; the device is in the same state as before this step.',
      'Click "Check" to confirm the device state, then try the transfer again.'],
  }),
  missing: (e) => ({ title: 'A required file is missing on the device', steps: [e.message, 'Upload the bridge files (ownd, otdog) first, then retry.'] }),
  timeout: (e) => ({
    title: 'The device did not come back in time', steps: [e.message,
      'This can happen on a slow USB hub or a scope that needed longer to start a program.',
      'Click "Check" in a moment: if the device answers again, the operation likely finished anyway (a missing reply, not necessarily a missing effect). If it still does not answer, power-cycle the scope.'],
  }),
  inconsistent: (e) => ({
    title: 'The way back looks broken: stopping here', steps: [e.message,
      'This installer never writes /dso/run.sh without first confirming /dso/run.sh.orig exists and matches, so this should not happen from a clean run; it usually means a previous attempt was interrupted or the device was changed by hand.',
      'Use the serial console (3.3 V pads next to the USB-B socket, 115200 8N1, see docs/INSTALL.md section 6) or `python3 tools/install.py --check` to look closer before doing anything else.'],
  }),
  'unknown-vendor': (e) => ({
    title: 'run.sh is not the vendor script this project was built against', steps: [e.message,
      'This is a safety stop, not a bug: installing the boot chain over an unknown run.sh would make an unverified file the fallback.',
      'This page does not offer a way to override that check. Compare /dso/run.sh by hand first (the command-line tool, or the serial console); ' +
        'if you are sure it is safe to adopt as the fallback, use `python3 tools/install.py --install-boot --force` instead.'],
  }),
  'unknown-model': (e) => ({
    title: 'This scope is not a model OpenTrace knows: nothing was changed', steps: [e.message,
      'Before it writes anything this page reads which scope it is talking to (read only) and compares that with the device profiles. A scope without a matching profile is not touched, and the original program keeps running.',
      e.forceOk ? 'The board is a known one, only this variant has no profile. "Install anyway" below puts OpenTrace on it; the firmware then starts read-only and writes nothing to the hardware.'
        : 'An unknown board is never released: there is no way to force it from this page or from the command line.',
      'To get your model supported, send a report: docs/CONTRIBUTING-DEVICES.md (the command `python3 -m opentrace dump-system` only reads).'],
  }),
  'copy-failed': (e) => ({ title: 'Saving the fallback script failed', steps: [e.message, 'run.sh was not touched (it is only replaced after the copy is confirmed). Click "Check" and try again.'] }),
  'restore-failed': (e) => ({ title: 'Restoring the vendor program failed', steps: [e.message, 'Use the serial console (docs/INSTALL.md section 6) to copy /dso/run.sh.orig over /dso/run.sh by hand.'] }),
};

/** err: whatever runInstall()/installBoot()/uninstall() threw (InstallError, InstallProtocolError, a StepError
 * wrapping either, or a plain USB/LinkError from js/usb.js). platform: 'linux'|'windows'|'macos'|'android'|'unknown'. */
export function explainInstallError(err, platform = 'unknown') {
  const stepName = err instanceof StepError ? err.step.name : null;
  const cause = err instanceof StepError ? err.cause : err;
  const kind = cause && cause.kind;
  if (isPairingError(cause)) {                     // the shell lock of otd (docs/host_api.md section 11): its own wording, and the page offers the pairing
    const ex = explainPairingError(cause);
    return { kind: `pairing-${kind}`, title: ex.title, steps: [...ex.steps, 'Nothing was changed by the step that was refused; the step log above shows what was done before.'], stepName,
      needsPairing: ['not-authorized', 'revoked', 'no-token', 'timeout', 'denied', 'unknown-request'].includes(kind) };
  }
  if (kind && BY_KIND[kind]) {
    const r = BY_KIND[kind](cause);
    return { kind: `install-${kind}`, title: r.title, steps: r.steps, stepName };
  }
  // not an installer-domain error: fall back to the app's USB/link explainer (claim conflicts, permissions, disconnects, program faults)
  const ex = explainUsbError(cause, platform);
  return { ...ex, stepName, technicalDetail: String((cause && cause.message) || cause) };
}
