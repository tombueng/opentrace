// Browser-side history of the last N records (frames), shared by the widgets: the History widget, the event table and the session recorder read it.
// Pure (no DOM). Pinned records are never dropped.

export const HISTORY_SIZES = [25, 50, 100, 200, 500, 1000];
export const HISTORY_DEFAULT = 100;

export class HistoryStore {
  constructor(capacity = HISTORY_DEFAULT) { this.capacity = capacity; this.items = []; this.nextId = 1; this.listeners = new Set(); }
  onChange(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }
  _emit() { for (const f of this.listeners) f(this); }
  get length() { return this.items.length; }
  /** Adds a frame; returns the item {id, frame, pinned, time, label}. The oldest unpinned item goes when the capacity is exceeded. */
  add(frame, { label = '' } = {}) {
    const item = { id: this.nextId++, frame, pinned: false, time: frame.time ?? Date.now(), label };
    this.items.push(item);
    this._trim();
    this._emit();
    return item;
  }
  _trim() {
    while (this.items.length > this.capacity) {
      const i = this.items.findIndex((x) => !x.pinned);
      if (i < 0) break;
      this.items.splice(i, 1);
    }
  }
  setCapacity(n) { this.capacity = Math.max(1, Math.min(5000, Math.floor(n))); this._trim(); this._emit(); }
  get(id) { return this.items.find((x) => x.id === id) || null; }
  index(id) { return this.items.findIndex((x) => x.id === id); }
  pin(id, on = true) { const it = this.get(id); if (it) { it.pinned = on; this._trim(); this._emit(); } return !!it; }
  get pinned() { return this.items.filter((x) => x.pinned); }
  clear({ keepPinned = true } = {}) { this.items = keepPinned ? this.items.filter((x) => x.pinned) : []; this._emit(); }
  frames() { return this.items.map((x) => x.frame); }
}
