"""Independent fact reference (``FactProvider``) — SYNTHETIC.

A reference snapshot is a JSONL file of records ``{entity_id, field, value, source, version, as_of,
status}`` produced by the benchmark generator from the world definition with its own perturbations
(missing, stale, uncertain, conflicting second source, wrong). It never contains a tool response and
never contains fault-injection ground truth. Attributors receive a FactProvider object; they cannot
see how the snapshot was perturbed.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

STATUSES = ("verified", "uncertain")


@dataclass(frozen=True)
class FactRecord:
    entity_id: str
    field: str
    value: Any
    source: str
    version: str
    as_of: str
    status: str  # verified | uncertain | conflict (merged view only)
    alternatives: tuple = field(default_factory=tuple)  # other (value, source) pairs on conflict

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class FactProvider(Protocol):
    def get(self, entity_id: str, field: str) -> FactRecord | None: ...

    def info(self) -> dict[str, Any]: ...


class NullFactProvider:
    """Tier T0: no reference at all."""

    def get(self, entity_id: str, field: str) -> FactRecord | None:
        return None

    def info(self) -> dict[str, Any]:
        return {"provider": "none", "synthetic": None}


class SnapshotFactProvider:
    def __init__(self, path: Path):
        self.path = Path(path)
        raw = self.path.read_bytes().replace(b"\r\n", b"\n")
        self.sha256 = hashlib.sha256(raw).hexdigest()
        self._recs: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for line in raw.decode("utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                self._recs[(r["entity_id"], r["field"])].append(r)

    def get(self, entity_id: str, field: str) -> FactRecord | None:
        rs = self._recs.get((entity_id, field))
        if not rs:
            return None
        values = {json.dumps(r["value"], sort_keys=True) for r in rs}
        best = sorted(rs, key=lambda r: (r["status"] != "verified", r["source"]))[0]
        if len(values) > 1:
            alts = tuple((r["value"], r["source"]) for r in rs if r is not best)
            return FactRecord(entity_id, field, best["value"], best["source"], best["version"], best["as_of"],
                              "conflict", alts)
        return FactRecord(entity_id, field, best["value"], best["source"], best["version"], best["as_of"],
                          best["status"])

    def info(self) -> dict[str, Any]:
        return {"provider": "snapshot", "path": self.path.as_posix(), "sha256": self.sha256, "synthetic": True,
                "n_keys": len(self._recs)}
