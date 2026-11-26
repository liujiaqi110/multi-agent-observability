"""Repository hygiene. D-025 and D-031: regexes written through shell heredocs ended up containing a literal
backspace (0x08) instead of ``\\b``, silently disabling a check. No source file may contain control characters."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLOWED = {9, 10, 13}  # tab, LF, CR


def test_no_control_characters_in_python_sources():
    bad = []
    for sub in ("src", "tests", "experiments"):
        for p in (ROOT / sub).rglob("*.py"):
            data = p.read_bytes()
            hits = sorted({b for b in data if b < 32 and b not in ALLOWED})
            if hits:
                bad.append((p.relative_to(ROOT).as_posix(), hits))
    assert bad == []


def test_marker_regex_positive_control():
    import re

    blob = '{"fault_type": "x", "tenant_id": "default"}'
    assert re.search(r"\bfault", blob)  # real marker found
    assert not re.search(r"\bfault", '{"tenant_id": "default"}')  # "default" is not a marker
