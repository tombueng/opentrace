"""JSON conversion for numpy values, dataclasses and decoder results."""
from __future__ import annotations

import dataclasses
import json
import math

import numpy as np


def to_jsonable(o, depth=0):
    if depth > 8:
        return repr(o)
    if o is None or isinstance(o, (bool, str)):
        return o
    if isinstance(o, (int, np.integer)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        f = float(o)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(o, np.ndarray):
        return to_jsonable(o.tolist(), depth + 1)
    if isinstance(o, (bytes, bytearray)):
        return bytes(o).hex()
    if isinstance(o, dict):
        return {str(k): to_jsonable(v, depth + 1) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [to_jsonable(v, depth + 1) for v in o]
    if hasattr(o, "to_dict"):
        return to_jsonable(o.to_dict(), depth + 1)
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return {f.name: to_jsonable(getattr(o, f.name), depth + 1) for f in dataclasses.fields(o)}
    if hasattr(o, "__dict__"):
        return {k: to_jsonable(v, depth + 1) for k, v in vars(o).items() if not k.startswith("_")}
    return repr(o)


def dumps(o, **kw):
    return json.dumps(to_jsonable(o), **kw)
