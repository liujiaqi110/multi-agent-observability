"""Scenario registry."""

from __future__ import annotations

from .base import Finding, ScenarioRun, ScenarioSpec


def registry() -> dict[str, ScenarioSpec]:
    from . import approval, code, data, rag, travel

    return {s.name: s for s in (travel.SPEC, rag.SPEC, code.SPEC, data.SPEC, approval.SPEC)}


def get(name: str) -> ScenarioSpec:
    reg = registry()
    if name not in reg:
        raise KeyError(f"unknown workflow {name}")
    return reg[name]


__all__ = ["Finding", "ScenarioRun", "ScenarioSpec", "registry", "get"]
