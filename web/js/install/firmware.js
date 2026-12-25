// Turns the files the user picked (or an injected test double) into upload items (bytes, size, md5) matched to the manifest slots (js/install/manifest.js).
// No network access: sibling folders of a source checkout are not reachable from a page served as `cd web && python3 -m http.server` (web/README.md),
// so the firmware bytes always come from files the user selects.
import { md5hex } from './md5.js';
import { FILE_BY_SLOT } from './manifest.js';

/** One ready-to-upload item: { slot, label, remote, mode, name, size, md5, data }. */
export async function itemFromFile(slot, file) {
  const meta = FILE_BY_SLOT[slot];
  if (!meta) throw new Error(`unknown firmware slot ${slot}`);
  const data = new Uint8Array(await file.arrayBuffer());
  return { ...meta, name: file.name, size: data.length, md5: md5hex(data), data };
}

/**
 * files: { slot: File }. Returns { items: {slot: item}, missing: [slot, ...] } for the slots in `wanted`
 * that have no file. Never throws on a missing file: the caller decides what is required for the action at hand
 * (e.g. an update of an otd that is already installed does not need ownd).
 */
export async function loadFirmware(files, wanted) {
  const items = {}, missing = [];
  for (const slot of wanted) {
    const f = files[slot];
    if (!f) { missing.push(slot); continue; }
    items[slot] = await itemFromFile(slot, f);
  }
  return { items, missing };
}
