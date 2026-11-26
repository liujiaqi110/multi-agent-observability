"""Scenario-agnostic corruption operators applied to JSON payloads or model text.

A *fault mechanism* is (fault_type, target, operator). Operators pick a leaf with a seeded
RNG among eligible data fields (never identifiers) and alter it. The returned ``detail``
goes to the ground-truth store only.
"""

from __future__ import annotations

import copy
import random
import re
from typing import Any

ID_KEYS = re.compile(r"(^id$|_id$|^call_key$|^idempotency_key$)")
NUM_RE = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?![\w])")
OPERATORS = ("scale_number", "offset_number", "swap_string", "drop_field", "drop_list_item", "null_field",
             "text_number")


def _leaves(obj: Any, path: tuple = ()) -> list[tuple[tuple, Any]]:
    out: list[tuple[tuple, Any]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if ID_KEYS.search(str(k)):
                continue
            out.extend(_leaves(v, path + (k,)))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.extend(_leaves(v, path + (i,)))
    else:
        out.append((path, obj))
    return out


def _containers(obj: Any, path: tuple = ()) -> list[tuple[tuple, Any]]:
    out: list[tuple[tuple, Any]] = []
    if isinstance(obj, dict):
        out.append((path, obj))
        for k, v in obj.items():
            out.extend(_containers(v, path + (k,)))
    elif isinstance(obj, list):
        out.append((path, obj))
        for i, v in enumerate(obj):
            out.extend(_containers(v, path + (i,)))
    return out


def _get(obj: Any, path: tuple) -> Any:
    for p in path:
        obj = obj[p]
    return obj


def _set(obj: Any, path: tuple, value: Any) -> None:
    _get(obj, path[:-1])[path[-1]] = value


def _last_key(path: tuple) -> str:
    keys = [p for p in path if isinstance(p, str)]
    return keys[-1] if keys else ""


def apply_operator(obj: Any, operator: str, rng: random.Random, *, field: str | None = None,
                   factor: float | None = None) -> tuple[Any, dict[str, Any] | None]:
    """Return (new_obj, detail) or (obj, None) when no eligible location exists."""
    new = copy.deepcopy(obj)
    if operator in ("scale_number", "offset_number"):
        cands = [(p, v) for p, v in _leaves(new) if isinstance(v, (int, float)) and not isinstance(v, bool)
                 and v != 0 and (field is None or _last_key(p) == field)]
        if not cands:
            return obj, None
        p, v = cands[rng.randrange(len(cands))]
        if operator == "scale_number":
            f = factor or rng.choice([0.5, 0.6, 1.5, 2.0])
            nv = round(v * f, 2) if isinstance(v, float) else int(round(v * f)) or v + 1
        else:
            nv = v + rng.choice([-1, 1]) * max(1, int(abs(v) * 0.1) or 1)
        _set(new, p, nv)
        return new, {"operator": operator, "path": list(p), "field": _last_key(p), "old": v, "new": nv}
    if operator == "swap_string":
        cands = [(p, v) for p, v in _leaves(new) if isinstance(v, str) and len(v) > 1
                 and (field is None or _last_key(p) == field)]
        if not cands:
            return obj, None
        p, v = cands[rng.randrange(len(cands))]
        pool = sorted({x for q, x in cands if isinstance(x, str) and x != v and _last_key(q) == _last_key(p)})
        nv = rng.choice(pool) if pool else v[::-1]
        _set(new, p, nv)
        return new, {"operator": operator, "path": list(p), "field": _last_key(p), "old": v, "new": nv}
    if operator in ("drop_field", "null_field"):
        cands = [(p, c) for p, c in _containers(new) if isinstance(c, dict)]
        keys = [(p, k) for p, c in cands for k in c if not ID_KEYS.search(str(k))
                and (field is None or k == field) and c[k] not in (None, [], {}, "")]
        if not keys:
            return obj, None
        p, k = keys[rng.randrange(len(keys))]
        container = _get(new, p)
        old = container[k]
        if operator == "drop_field":
            del container[k]
        else:
            container[k] = None
        return new, {"operator": operator, "path": list(p) + [k], "field": k, "old": old, "new": None}
    if operator == "drop_list_item":
        cands = [(p, c) for p, c in _containers(new) if isinstance(c, list) and len(c) >= 2
                 and (field is None or _last_key(p) == field)]
        if not cands:
            return obj, None
        p, c = cands[rng.randrange(len(cands))]
        i = rng.randrange(len(c))
        old = c.pop(i)
        return new, {"operator": operator, "path": list(p) + [i], "field": _last_key(p), "old": old, "new": None}
    raise ValueError(f"unknown operator {operator}")


def corrupt_text_number(text: str, rng: random.Random, factor: float | None = None,
                        min_value: float = 12) -> tuple[str, dict | None]:
    """Model-style error in free text: change one number above ``min_value`` (skips small ordinals)."""
    ms = [m for m in NUM_RE.finditer(text) if float(m.group(1).replace(",", "") + (m.group(2) or "")) > min_value]
    if not ms:
        return text, None
    m = ms[rng.randrange(len(ms))]
    old = float(m.group(1).replace(",", "") + (m.group(2) or ""))
    f = factor or rng.choice([0.5, 0.7, 1.3, 2.0])
    nv = round(old * f, 2) if m.group(2) else int(round(old * f))
    new_text = text[:m.start()] + str(nv) + text[m.end():]
    return new_text, {"operator": "text_number", "old": old, "new": nv, "position": m.start()}
