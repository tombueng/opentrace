// Turn WebUSB failures into text the user can act on. Pure functions (platform passed in), tested in Node.

export function detectPlatform(ua = '', platform = '') {
  const s = `${ua} ${platform}`;
  if (/android/i.test(s)) return 'android';
  if (/win/i.test(s)) return 'windows';
  if (/mac|iphone|ipad/i.test(s)) return 'macos';
  if (/linux|x11|cros/i.test(s)) return 'linux';
  return 'unknown';
}

export function browserSupport(ua = '', hasUsb = false, secure = true) {
  if (hasUsb && secure) return { ok: true };
  if (hasUsb && !secure) {
    return { ok: false, title: 'This page is not in a secure context',
      text: 'WebUSB only works on https:// pages or on http://localhost. Open the page through one of these (see web/README.md).' };
  }
  if (/firefox/i.test(ua)) return { ok: false, title: 'Firefox has no WebUSB', text: 'Use Chrome, Edge or Opera, or collect the report on the command line: `python3 -m opentrace diag` (the viewer on this page can open the resulting .json).' };
  if (/safari/i.test(ua) && !/chrome|chromium|edg/i.test(ua)) return { ok: false, title: 'Safari has no WebUSB', text: 'Use Chrome, Edge or Opera, or collect the report on the command line: `python3 -m opentrace diag`.' };
  return { ok: false, title: 'This browser has no WebUSB', text: 'Use Chrome, Edge or Opera (desktop). Without WebUSB, run `python3 -m opentrace diag` instead; this page can still open and show the .json it writes.' };
}

const USB_NAME = /(NotFound|Security|Network|InvalidState|Abort|NotSupported|Timeout)Error$/;      // WebUSB (DOMException) names; every other Error is the page's own

/** "js/widgets/vertical.js:88:17" from the first frame of a stack (Chrome "at f (url:l:c)" or Firefox "f@url:l:c"); host and query are left out. Null without a stack. */
export function stackLocation(stack) {
  const m = /(?:\(|@|\s)((?:https?|file|blob):\/\/[^\s)]+?):(\d+):(\d+)\)?(?:\s|$)/m.exec(String(stack || ''));
  if (!m) return null;
  const path = m[1].replace(/^[a-z]+:\/\/[^/]*/i, '').replace(/[?#].*$/, '').replace(/^\/+/, '');
  return `${path || m[1]}:${m[2]}:${m[3]}`;
}

/** A fault of the page itself (a JavaScript error that is not a link or USB error). Same shape as the other explanations. */
export function explainProgramError(err) {
  const name = (err && err.name) || 'Error', msg = String((err && err.message) || err || 'unknown error'), where = stackLocation(err && err.stack);
  return { kind: 'program', title: 'Program error in the page', steps: [
    `${name}: ${msg}`,
    where ? `Where: ${where} (the browser console shows the whole stack)` : 'Where: location unknown (the error carries no stack)',
    'This is a fault in the page itself, not in the USB connection or the scope. First reload the page without its cache (Ctrl+Shift+R, on macOS Cmd+Shift+R): an old copy of one file next to a new one is the usual cause.',
    'If it comes back, copy this text (title, message and location) into a report (the Report tab, or an issue) so that it can be fixed.'] };
}

/**
 * kind: 'cancelled' | 'no-device' | 'claim' | 'access' | 'open' | 'timeout' | 'program' | 'refused' | 'vertical' | 'other'
 * Returns { kind, title, steps[] }. Only link and WebUSB errors are explained as USB problems; a JavaScript fault of the page is a 'program' error.
 */
export function explainUsbError(err, platform = 'unknown') {
  if (err && typeof err === 'object' && err.name !== 'LinkError') {
    if (/^refused:/.test(String(err.message))) {
      return { kind: 'refused', title: 'The page tried to send a command this app does not send', steps: [String(err.message), 'Nothing was sent. This is one of the two commands js/protocol.js still refuses on purpose (the AFE cold-start ops, or a SHELL line outside its narrow read-only list) or an unknown command; reload with Ctrl+Shift+R and copy this text into a report if it comes back.'] };
    }
    if (err.name === 'VerticalError') return { kind: 'vertical', title: 'The scope did not accept the change', steps: [String(err.message), ...(err.hint ? [err.hint] : [])] };
    if (err instanceof Error && !USB_NAME.test(err.name)) return explainProgramError(err);
  }
  const name = err && err.cause && err.cause.name ? err.cause.name : (err && err.name) || '';
  const msg = String((err && err.message) || err || '');
  const step = err && err.kind;
  if (name === 'NotFoundError' && /no device selected/i.test(msg)) {
    return { kind: 'cancelled', title: 'No device was selected', steps: ['Click "Connect" again and pick the Hantek scope (049f:505a) in the browser dialog. If the list is empty, the scope is not visible to the browser: check the cable (rear USB-B port) and that the scope is on.'] };
  }
  if (name === 'NotFoundError' || /device (was )?disconnected|no longer|not found/i.test(msg)) {
    return { kind: 'no-device', title: 'The scope is not connected (any more)', steps: ['Check the USB cable (rear USB-B "device" port) and the power, then click "Connect" again.'] };
  }
  if (step === 'timeout' || /no reply/i.test(msg)) {
    return { kind: 'timeout', title: 'The scope does not answer',
      steps: ['Is OpenTrace (otd) running on the scope? Only the OpenTrace service speaks this protocol; the vendor program alone does not answer the link commands used here.',
        'Wait a minute after power-on (otd starts after the vendor program).', 'Unplug and re-plug the USB cable, then reconnect.'] };
  }
  if (step === 'claim' || /claim|unable to claim|interface.*(busy|in use)/i.test(msg) || name === 'NetworkError') {
    const steps = [];
    if (platform === 'linux') {
      steps.push('The Linux kernel driver "cdc_subset" has taken the interface (it treats the scope as a USB network card).',
        'Fix once: run `./install.sh` (it installs the udev rule 70-hantek-dso.rules and releases the driver), or by hand: `sudo cp tools/70-hantek-dso.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger`, then unplug and re-plug the scope.',
        'Quick fix without replugging: `ls /sys/bus/usb/drivers/cdc_subset/` shows the interface (for example 1-4:1.0); release it with `echo 1-4:1.0 | sudo tee /sys/bus/usb/drivers/cdc_subset/unbind` (use the name from your list).');
    } else if (platform === 'windows') {
      steps.push('Windows has bound another driver (the Hantek driver, or none usable by the browser). WebUSB needs the WinUSB driver.',
        'Install WinUSB for 049f:505a once with Zadig (https://zadig.akeo.ie): Options > List all devices, choose the scope, driver "WinUSB", Replace Driver. The Hantek PC software will not find the scope afterwards; Zadig can restore the old driver.',
        'Close every other program that uses the scope (Hantek software, python tools).');
    } else if (platform === 'macos') {
      steps.push('Close every program that uses the scope (python tools, other browser tabs) and re-plug the cable. macOS normally needs no driver.');
    } else {
      steps.push('Another driver or program holds the interface. Close other programs that use the scope and re-plug it.');
    }
    return { kind: 'claim', title: 'The browser cannot claim the USB interface', steps };
  }
  if (name === 'SecurityError' || /access denied|permission|not allowed/i.test(msg)) {
    const steps = platform === 'linux'
      ? ['The user has no permission for the device node. Run ./install.sh or install tools/70-hantek-dso.rules (see web/README.md), reload udev and re-plug the scope.']
      : ['The browser or the system refused access. Re-plug the scope and choose it again in the dialog; on Windows install WinUSB with Zadig (see web/README.md).'];
    return { kind: 'access', title: 'Access to the USB device was denied', steps };
  }
  if (step === 'open' || name === 'InvalidStateError') {
    return { kind: 'open', title: 'The device could not be opened', steps: ['Close other tabs or programs that use the scope and re-plug the cable.'] };
  }
  return { kind: 'other', title: 'Unexpected USB error', steps: [msg || 'unknown error', 'Re-plug the scope and try again. Include this message in a report.'] };
}
