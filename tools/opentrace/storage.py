"""Recording files: .npz (arrays + JSON meta) and .jsonl (one JSON object per record)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from ._json import to_jsonable
from .record import Record


def save(records, path, samples="full", meta=None):
    """Write records to ``path`` (.npz or .jsonl).  ``samples`` only matters for jsonl (see Record.to_dict)."""
    path = Path(path)
    meta = dict(meta or {})
    if not records:
        raise ValueError("nothing to save")
    if path.suffix == ".npz":
        ch1 = np.stack([r.ch1 if r.ch1 is not None else np.zeros(r.n, np.int8) for r in records])
        ch2 = np.stack([r.ch2 if r.ch2 is not None else np.zeros(r.n, np.int8) for r in records])
        per = [{k: v for k, v in r.to_dict("none").items()} for r in records]
        np.savez_compressed(path, ch1=ch1, ch2=ch2, meta=json.dumps(to_jsonable({"meta": meta, "records": per})))
    elif path.suffix == ".jsonl":
        with open(path, "w") as f:
            f.write(json.dumps({"opentrace": 1, "meta": to_jsonable(meta), "records": len(records)}) + "\n")
            for r in records:
                f.write(json.dumps(to_jsonable(r.to_dict(samples))) + "\n")
    else:
        raise ValueError("file extension must be .npz or .jsonl")
    return path


def load(path):
    """-> (list of Record, meta dict).  Only full-sample files can be loaded."""
    path = Path(path)
    if path.suffix == ".npz":
        z = np.load(path, allow_pickle=False)
        d = json.loads(str(z["meta"]))
        recs = []
        for i, info in enumerate(d["records"]):
            recs.append(Record(z["ch1"][i], z["ch2"][i], info["timebase"], info["period_ns"], info["trigger_index"],
                               info["triggered"], info["timestamp_s"], {}, vdiv=tuple(info.get("vdiv", (1.0, 1.0))), index=info["index"]))
        return recs, d["meta"]
    recs, meta = [], {}
    with open(path) as f:
        for k, line in enumerate(f):
            o = json.loads(line)
            if k == 0 and "opentrace" in o:
                meta = o["meta"]
                continue
            if "ch1" not in o:
                raise ValueError("this jsonl file was written without full samples; cannot rebuild records")
            recs.append(Record(np.array(o["ch1"], np.int8), np.array(o["ch2"], np.int8) if "ch2" in o else None,
                               o["timebase"], o["period_ns"], o["trigger_index"], o["triggered"], o["timestamp_s"],
                               {}, vdiv=tuple(o.get("vdiv", (1.0, 1.0))), index=o["index"]))
    return recs, meta
