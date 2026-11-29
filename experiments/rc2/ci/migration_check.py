"""CI migration check (rc.2, referenced by .github/workflows/ci.yml job ``migrations``).

  1. empty schema -> head with the current code; ledger at head, checksums recorded
  2. second run is a no-op (idempotent: no migration applied, ledger unchanged)
  3. upgrade path: empty schema -> head with the code of ``--from-ref`` (default bce6473 = v2.0-rc.1, extracted with
     ``git archive`` into a temporary directory and run in a subprocess), one row per core table written with that
     code, then the current code migrates: ledger at head, the old rows are still there, checksums of the migrations
     both versions know are identical (a changed checksum = an edited, already-released migration -> FAIL)
The database at ``--url`` is DROPPED and recreated (schema public): use a throw-away instance only.

    python experiments/rc2/ci/migration_check.py --url postgresql+psycopg://mao:pw@127.0.0.1:55433/mao --from-ref bce6473
Exit 0 = all checks pass; the JSON result is printed (and written to --out when given).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

OLD_SCRIPT = r"""
import json, sys, time
from agent_observability.storage.store import Store
from agent_observability.storage import migrations
from agent_observability.security.context import tenant_scope
st = Store(sys.argv[1])
now = time.time_ns()
with tenant_scope("*"):
    st.create_trace({"trace_id": "c" * 32, "task_id": "t", "session_id": "s", "run_id": "r", "scenario_id": "x",
                     "status": "completed", "start_ns": now, "config_version": "v"})
    st.insert_span({"span_id": "c" * 16, "trace_id": "c" * 32, "name": "n", "started_at": "x", "start_ns": now,
                    "status": "ok"})
print(json.dumps({"applied": migrations.applied(st.engine), "status": migrations.status(st.engine)}, default=str))
"""


def reset(url: str) -> None:
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    eng.dispose()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--from-ref", default="bce6473")
    ap.add_argument("--out")
    a = ap.parse_args()
    from agent_observability.storage import migrations
    from agent_observability.storage.store import make_engine

    res: dict = {"from_ref": a.from_ref, "head": migrations.HEAD, "checks": {}}
    # 1 + 2: fresh install and idempotency
    reset(a.url)
    eng = make_engine(a.url)
    first = migrations.migrate(eng, locked=True)
    led1 = migrations.applied(eng)
    second = migrations.migrate(eng, locked=True)
    led2 = migrations.applied(eng)
    st = migrations.status(eng)
    eng.dispose()
    res["checks"]["fresh_to_head"] = {"applied": first, "at_head": st["at_head"], "pass": bool(st["at_head"])}
    res["checks"]["idempotent"] = {"second_run_applied": second, "ledger_unchanged": led1 == led2,
                                   "pass": second == [] and led1 == led2}
    # 3: upgrade from the old release
    reset(a.url)
    with tempfile.TemporaryDirectory(prefix="mao-mig-") as tmp:
        arc = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", a.from_ref, "src"],
                             capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(arc)) as tf:
            tf.extractall(tmp, filter="data")
        r = subprocess.run([sys.executable, "-c", OLD_SCRIPT, a.url], capture_output=True, text=True,
                           env={**os.environ, "PYTHONPATH": str(Path(tmp) / "src")}, cwd=tmp)
    if r.returncode != 0:
        res["checks"]["upgrade"] = {"pass": False, "error": r.stderr[-2000:]}
    else:
        old = json.loads(r.stdout.strip().splitlines()[-1])
        eng = make_engine(a.url)
        applied_now = migrations.migrate(eng, locked=True)
        led = migrations.applied(eng)
        st = migrations.status(eng)
        with eng.connect() as c:
            kept = (c.execute(text("SELECT count(*) FROM traces WHERE trace_id = :t"), {"t": "c" * 32}).scalar(),
                    c.execute(text("SELECT count(*) FROM spans WHERE span_id = :s"), {"s": "c" * 16}).scalar())
        eng.dispose()
        old_ledger = {int(k): v for k, v in old["applied"].items()}
        changed = [v for v in old_ledger if v in led and old_ledger[v].get("checksum") != led[v].get("checksum")]
        res["checks"]["upgrade"] = {"old_head": old["status"].get("current") or max(old_ledger or [0]),
                                    "applied_by_new_code": applied_now, "at_head": st["at_head"],
                                    "old_rows_kept": {"traces": kept[0], "spans": kept[1]},
                                    "checksum_changed_versions": changed,
                                    "pass": bool(st["at_head"]) and kept == (1, 1) and not changed}
    res["pass"] = all(c["pass"] for c in res["checks"].values())
    s = json.dumps(res, indent=1, default=str)
    print(s)
    if a.out:
        Path(a.out).write_text(s, encoding="utf-8")
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
