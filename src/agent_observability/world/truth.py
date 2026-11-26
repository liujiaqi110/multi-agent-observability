"""World definition for benchmark v3: current entity values and their *previous versions*.

The tool backends of the data / approval / rag workflows read the current values. The world also has a
history: a deterministic subset of (entity, field) pairs was revised recently and has a previous value.
A stale cache serves the previous value; a stale reference snapshot records the previous value too.
This module only reads the workflow data tables; it never imports attribution code or mock parsers.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from typing import Any

from ..scenarios import approval as _ap
from ..scenarios import data as _da
from ..scenarios import rag as _rag

WORLD_VERSION = "world-v3.0"
WORLD_SEED = 31
REVISION_RATE = 0.25  # share of (entity, field) pairs with a recent revision
DOMAINS = ("data", "approval", "rag")

# fields that a reference / stale cache can cover, per entity kind
FIELDS = {
    "row": ("units", "revenue"),
    "dept": ("remaining",),
    "ven": ("approved",),
    "cat": ("limit",),
    "doc": ("founded", "hq", "employees", "revenue", "ceo", "sector"),
}


def _u(*parts: Any) -> float:
    h = hashlib.sha256("|".join(map(str, (WORLD_SEED, *parts))).encode()).hexdigest()
    return int(h[:12], 16) / 16 ** 12


def kind_of(entity_id: str) -> str:
    return entity_id.split("-", 1)[0]


@lru_cache(maxsize=1)
def entities() -> dict[str, dict[str, Any]]:
    """entity_id -> current record (only fields listed in FIELDS + id)."""
    out: dict[str, dict[str, Any]] = {}
    for rid, r in _da.table().items():
        out[rid] = {"id": rid, "units": r["units"], "revenue": r["revenue"]}
    org = _ap.org()
    for d in org["departments"].values():
        out[d["id"]] = {"id": d["id"], "remaining": d["remaining"]}
    for v in org["vendors"].values():
        out[v["id"]] = {"id": v["id"], "approved": v["approved"]}
    for c in org["categories"].values():
        out[c["id"]] = {"id": c["id"], "limit": c["limit"]}
    for did, d in _rag.kb()["docs"].items():
        out[did] = {"id": did, **{k: d[k] for k in FIELDS["doc"] if k in d}}
    return out


def current(entity_id: str, field: str) -> Any:
    rec = entities().get(entity_id)
    return None if rec is None else rec.get(field)


def revised(entity_id: str, field: str) -> bool:
    return current(entity_id, field) is not None and _u("rev", entity_id, field) < REVISION_RATE


def previous(entity_id: str, field: str) -> Any:
    """Deterministic previous version of a revised value (None if the pair was not revised)."""
    if not revised(entity_id, field):
        return None
    v = current(entity_id, field)
    u = _u("prev", entity_id, field)
    if isinstance(v, bool):
        return not v
    if isinstance(v, int):
        f = 0.75 + 0.2 * u if u < 0.5 else 1.08 + 0.3 * u
        nv = int(round(v * f))
        return nv if nv != v else v + 1
    if isinstance(v, float):
        f = 0.75 + 0.2 * u if u < 0.5 else 1.08 + 0.3 * u
        return round(v * f, 2)
    if isinstance(v, str):
        pool = sorted({str(r[field]) for r in entities().values() if field in r and r[field] != v})
        return pool[int(u * len(pool))] if pool else v + "*"
    return None
