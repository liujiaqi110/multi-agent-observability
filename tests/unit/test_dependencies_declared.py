"""D-042: every third-party module imported by the platform package must be a declared runtime dependency
(the container image only installs pyproject dependencies; a package present only in a developer venv broke the
v1.6 image at import time)."""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# import name -> distribution name, where they differ
ALIASES = {"yaml": "pyyaml", "jwt": "pyjwt", "opentelemetry": "opentelemetry-sdk", "psycopg": "psycopg",
           "prometheus_client": "prometheus-client", "sqlalchemy": "sqlalchemy", "pydantic": "pydantic",
           "cryptography": "pyjwt", "google": "opentelemetry-proto", "uvicorn": "uvicorn", "starlette": "fastapi"}
OPTIONAL_IMPORTS = {"playwright"}  # only under tests / extras


def declared() -> set[str]:
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    return {re.split(r"[<>=\[ ;]", d, maxsplit=1)[0].lower() for d in deps}


def imported_top_level() -> set[str]:
    out = set()
    for p in (ROOT / "src" / "agent_observability").rglob("*.py"):
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Import):
                out |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                out.add(n.module.split(".")[0])
    return out - set(sys.stdlib_module_names) - {"agent_observability", "__future__"}


def test_all_third_party_imports_are_declared():
    deps = declared()
    missing = sorted(m for m in imported_top_level() - OPTIONAL_IMPORTS if ALIASES.get(m, m).lower() not in deps)
    assert missing == [], f"imported but not declared in pyproject dependencies: {missing}"
