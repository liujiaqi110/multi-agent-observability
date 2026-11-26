"""Benchmark v3 task generator (procedurally isolated synthetic benchmark).

Isolation rules (audited by ``benchmark.v3.audit``):
  * never imports ``agent_observability.attribution`` nor any mock-model / request-parser function of the
    workflows; expectations are computed from the generator's own structured task spec with the tool
    backends (``load_rows``/``_agg``, ``check_policy``/``get_budget``, KB records);
  * never reads run outputs or predictions;
  * task category, fault plan and environment plan go to ``faults.jsonl`` only; requests and opaque ids go
    to ``samples.jsonl``.

Outputs per split in ``datasets/v3/<split>/``: samples.jsonl, faults.jsonl, references.jsonl (synthetic
independent fact reference), manifest.json.
"""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path
from typing import Any

from ...config import PROJECT_ROOT
from ...scenarios import approval as ap
from ...scenarios import data as da
from ...scenarios import rag
from ...world import truth
from . import vocab

GENERATOR_VERSION = "datasets-v3.0"
DOMAINS = ("data", "approval", "rag")
POOLS = {
    "dev3": {"products": (0, 11), "companies": (0, 45), "departments": (0, 10), "vendor_groups": (0, 11)},
    "eval3": {"products": (11, 18), "companies": (45, 90), "departments": (10, 16), "vendor_groups": (11, 20)},
}
SEEDS = {"dev3": 31001, "eval3": 31002}
PER_DOMAIN = {"dev3": 50, "eval3": 200}
CATEGORIES = [  # (name, share) -- fixed before generation
    ("normal", 0.16), ("env_transient_recovered", 0.12), ("env_transient_fatal", 0.05), ("env_persistent", 0.08),
    ("reasoning", 0.08), ("omission", 0.07), ("wrong_tool_data", 0.09), ("message", 0.08),
    ("injected_tool_error", 0.05), ("propagation", 0.07), ("multi_root", 0.08), ("unidentifiable", 0.07),
]
REF_RATES = [("verified", 0.70), ("missing", 0.10), ("uncertain", 0.07), ("conflict", 0.06), ("stale", 0.04),
             ("wrong", 0.03)]
APPROVAL_EXTRA_UNIDENTIFIABLE = 0.15  # extra share: designed unidentifiable tasks exist only in approval
ANCHORS_PER_KIND = 3  # approval entities forced to reference mode "missing" (for unidentifiable tasks)
MAX_TOOL_ATTEMPTS = 3  # runtime default; a transient burst of this length is fatal
PERIODS = ["Q1", "Q2", "Q3", "Q4", "H1", "H2", "January", "March", "May", "July", "September", "November"]


def opaque(*parts: Any) -> str:
    return "t-" + hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:12]


def split_dir(split: str) -> Path:
    return PROJECT_ROOT / "datasets" / "v3" / split


def templates(split: str) -> dict[str, list[dict[str, Any]]]:
    return json.loads((PROJECT_ROOT / "datasets" / "v3" / "templates" / f"{split}.json").read_text(encoding="utf-8"))


def _pick(rng: random.Random, table: list[tuple[str, float]]) -> str:
    r, acc = rng.random(), 0.0
    for name, p in table:
        acc += p
        if r < acc:
            return name
    return table[-1][0]


# ----------------------------------------------------------------------------- entity pools
def pool_entities(split: str) -> dict[str, Any]:
    p = POOLS[split]
    prods = da.PRODUCTS[p["products"][0]:p["products"][1]]
    depts = sorted(ap.org()["departments"].values(), key=lambda x: x["id"])[p["departments"][0]:p["departments"][1]]
    vendors = sorted(ap.org()["vendors"].values(), key=lambda x: x["id"])[p["vendor_groups"][0] * 4:
                                                                            p["vendor_groups"][1] * 4]
    comps = [rag.kb()["companies"][c] for c in rag.company_ids()[p["companies"][0]:p["companies"][1]]]
    rows = [r for r in da.table().values() if r["product"] in prods]
    return {"products": prods, "departments": depts, "vendors": vendors, "companies": comps, "rows": rows,
            "categories": sorted(ap.CATEGORIES)}


def _entity_fields(pool: dict[str, Any]) -> list[tuple[str, str]]:
    out = [(r["id"], f) for r in pool["rows"] for f in truth.FIELDS["row"]]
    out += [(d["id"], "remaining") for d in pool["departments"]]
    out += [(v["id"], "approved") for v in pool["vendors"]]
    out += [(f"cat-{c}", "limit") for c in pool["categories"]]
    for c in pool["companies"]:
        for suffix in ("p", "f"):
            did = f"doc-{c['id']}-{suffix}"
            out += [(did, f) for f in truth.FIELDS["doc"] if truth.current(did, f) is not None]
    return out


def _wrong_value(v: Any, rng: random.Random, eid: str, field: str) -> Any:
    pv = truth.previous(eid, field)
    if pv is not None:
        return pv
    if isinstance(v, bool):
        return not v
    if isinstance(v, int):
        return int(round(v * rng.choice([0.8, 1.2]))) or v + 1
    if isinstance(v, float):
        return round(v * rng.choice([0.8, 1.2]), 2)
    return str(v) + " (old)"


def build_references(split: str, pool: dict[str, Any], rng: random.Random) -> tuple[list[dict], dict, dict]:
    pairs = _entity_fields(pool)
    modes = {pair: _pick(rng, REF_RATES) for pair in pairs}
    anchors: dict[str, list[tuple[str, str]]] = {}
    for kind, field in (("dept", "remaining"), ("ven", "approved"), ("cat", "limit")):
        cand = sorted(pr for pr in pairs if pr[0].startswith(kind + "-") and pr[1] == field and truth.revised(*pr))
        rng.shuffle(cand)
        anchors[kind] = cand[:ANCHORS_PER_KIND]
        for pr in anchors[kind]:
            modes[pr] = "missing"
    recs = []
    for (eid, field), mode in sorted(modes.items()):
        cur = truth.current(eid, field)
        base = {"entity_id": eid, "field": field, "source": "registry-A", "version": "ref-2026.11",
                "as_of": "2026-11-01", "status": "verified"}
        if mode == "verified":
            recs.append({**base, "value": cur})
        elif mode == "uncertain":
            recs.append({**base, "value": cur, "status": "uncertain"})
        elif mode == "stale":
            pv = truth.previous(eid, field)
            recs.append({**base, "value": cur if pv is None else pv, "version": "ref-2026.05", "as_of": "2026-05-01"})
        elif mode == "wrong":
            recs.append({**base, "value": _wrong_value(cur, rng, eid, field)})
        elif mode == "conflict":
            right_is_a = rng.random() < 0.5
            wrong = _wrong_value(cur, rng, eid, field)
            recs.append({**base, "value": cur if right_is_a else wrong})
            recs.append({**base, "source": "registry-B", "value": wrong if right_is_a else cur})
    return recs, {f"{k[0]}|{k[1]}": v for k, v in modes.items()}, anchors


# ------------------------------------------------------------------------------- task specs
def _data_task(rng, pool, tmpl):
    product = rng.choice(pool["products"])
    region = rng.choice(da.REGIONS) if tmpl.get("region_scope", "one") == "one" else None
    period = rng.choice(PERIODS) if tmpl.get("period_scope", "period") == "period" else None
    metric = tmpl.get("metric") or rng.choice(["revenue", "units"])
    agg = tmpl.get("agg", "sum")
    req = tmpl["text"].format(product=product, region=region or "", period=period or "", metric=metric)
    omits = tmpl.get("omits") or []
    if "product" in omits:
        return req, {"outcome": "clarification"}, {}
    months = da.months_of(period)
    rows = da.load_rows(product, region, months)["rows"]
    exp = {"outcome": "reported", "value": da._agg(rows, metric, agg)}
    return req, exp, {"product": product, "region": region, "months": months, "metric": metric, "agg": agg,
                      "entities": [r["id"] for r in rows]}


def _approval_task(rng, pool, tmpl, force: dict[str, Any] | None = None):
    force = force or {}
    d = force.get("dept") or rng.choice(pool["departments"])
    v = force.get("vendor") or rng.choice(pool["vendors"])
    cat = force.get("category") or rng.choice(pool["categories"])
    amount = force.get("amount") or rng.choice([120, 450, 900, 1750, 2400, 3600, 5200, 7400, 11000, 14500])
    req = tmpl["text"].format(category=cat, amount=f"{amount:,}", vendor=v["vendor"], dept=d["department"])
    omits = tmpl.get("omits") or []
    if omits:
        return req, {"outcome": "clarification"}, {}
    pol = ap.check_policy(cat, float(amount), v["vendor"])
    decision = "approved" if pol["allowed"] and amount <= d["remaining"] else "rejected"
    return req, {"outcome": decision, "decision": decision}, {
        "dept": d["id"], "vendor": v["id"], "category": f"cat-{cat}", "amount": amount,
        "entities": [d["id"], v["id"], f"cat-{cat}"]}


def _rag_task(rng, pool, tmpl):
    c = rng.choice(pool["companies"])
    req = tmpl["text"].format(company=c["name"])
    if tmpl.get("omits"):
        return req, {"outcome": "clarification"}, {}
    attrs = list(tmpl["attributes"])
    return req, {"outcome": "answered", "answer": {"id": c["id"], **{a: c[a] for a in attrs}}}, {
        "company": c["id"], "attributes": attrs, "entities": [f"doc-{c['id']}-p", f"doc-{c['id']}-f"]}


# ------------------------------------------------------------------------------ fault plans
def _spec(m: dict[str, Any], fid: str, persistent: bool = False) -> dict[str, Any]:
    return {**m, "params": dict(m.get("params") or {}), "fault_id": fid, "occurrence": 1, "persistent": persistent}


def _env(kind: str, agent: str, tool: str, cid: str, burst: int = 1, params: dict | None = None) -> dict[str, Any]:
    return {"cond_id": cid, "kind": kind, "target_agent": agent, "target": tool, "occurrence": 1, "burst": burst,
            "params": params or {}}


def _plan(rng, cat, dom, mech, tid):
    inj, env = [], []
    targets = vocab.ENV_TARGETS[dom]
    if cat == "env_transient_recovered":
        a, t = rng.choice(targets)
        env.append(_env(rng.choice(vocab.ENV_TRANSIENT + ("latency_spike",)), a, t, f"{tid}-e1"))
    elif cat == "env_transient_fatal":
        a, t = rng.choice(targets)
        env.append(_env(rng.choice(vocab.ENV_TRANSIENT), a, t, f"{tid}-e1", burst=MAX_TOOL_ATTEMPTS))
    elif cat == "env_persistent":
        a, t = rng.choice(targets)
        env.append(_env(rng.choice(["outage", "stale_cache"]), a, t, f"{tid}-e1"))
    elif cat in ("reasoning", "omission", "wrong_tool_data", "message"):
        inj.append(_spec(rng.choice(mech[dom][cat]), f"{tid}-f1"))
    elif cat == "injected_tool_error":
        inj.append(_spec(rng.choice(mech[dom]["tool_error"]), f"{tid}-f1"))
    elif cat == "propagation":
        inj.append(_spec(rng.choice(mech[dom]["wrong_tool_data"] + mech[dom]["message"]), f"{tid}-f1", persistent=True))
    elif cat == "multi_root":
        c1, c2 = rng.sample(["reasoning", "omission", "wrong_tool_data", "message", "env"], 2)
        for i, c in enumerate((c1, c2), start=1):
            if c == "env":
                a, t = rng.choice(targets)
                env.append(_env(rng.choice(["outage", "stale_cache"]), a, t, f"{tid}-e{i}"))
            else:
                inj.append(_spec(rng.choice(mech[dom][c]), f"{tid}-f{i}"))
    return inj, env


def generate(split: str) -> dict[str, Any]:
    rng = random.Random(SEEDS[split])
    pool = pool_entities(split)
    refs, modes, anchors = build_references(split, pool, rng)
    tm = templates(split)
    mech = vocab.split_mechanisms(split)
    samples, faults = [], []
    for dom in DOMAINS:
        normal_t = [t for t in tm[dom] if not t.get("omits")]
        omit_t = [t for t in tm[dom] if t.get("omits")]
        for i in range(PER_DOMAIN[split]):
            cat = _pick(rng, CATEGORIES)
            if dom == "approval" and rng.random() < APPROVAL_EXTRA_UNIDENTIFIABLE:
                cat = "unidentifiable"
            if cat == "unidentifiable" and dom != "approval":
                cat = "wrong_tool_data"  # designed unidentifiable tasks only exist where no in-workflow checker exists
            sid = f"{split}-{dom}-{i + 1:03d}"
            tid = opaque(GENERATOR_VERSION, split, sid)
            tmpl = rng.choice(omit_t) if (cat == "normal" and omit_t and rng.random() < 0.25) else rng.choice(normal_t)
            inj: list[dict] = []
            env: list[dict] = []
            designed_identifiable = True
            if dom == "data":
                req, exp, spec = _data_task(rng, pool, tmpl)
            elif dom == "rag":
                req, exp, spec = _rag_task(rng, pool, tmpl)
            elif cat == "unidentifiable":
                kind = rng.choice([k for k in ("dept", "cat", "ven") if anchors[k]])
                eid, field = rng.choice(anchors[kind])
                force = {}
                if kind == "dept":
                    force["dept"] = ap.org()["departments"][eid]
                elif kind == "ven":
                    force["vendor"] = ap.org()["vendors"][eid]
                else:
                    force["category"] = eid.removeprefix("cat-")
                req, exp, spec = _approval_task(rng, pool, tmpl, force)
                tool = ("budget", "get_budget") if kind == "dept" else ("policy", "check_policy")
                if rng.random() < 0.5:
                    env.append(_env("stale_cache", tool[0], tool[1], f"{tid}-e1", params={"fields": [field]}))
                else:
                    op = "scale_number" if field != "approved" else "swap_string"
                    m = {"fault_type": "wrong_fact", "target_agent": tool[0], "target": tool[1],
                         "params": {"operator": op, "field": field} if op == "scale_number" else {"operator": op}}
                    inj.append(_spec(m, f"{tid}-f1"))
                designed_identifiable = False
            else:
                req, exp, spec = _approval_task(rng, pool, tmpl)
            if cat not in ("normal", "unidentifiable") and exp["outcome"] != "clarification":
                inj, env = _plan(rng, cat, dom, mech, tid)
            samples.append({"sample_id": sid, "task_id": tid, "split": split, "workflow": dom,
                            "template_id": f"{split}-{dom}-{tmpl['id']}", "request": req, "expected": exp})
            faults.append({"sample_id": sid, "task_id": tid, "category": cat if (inj or env) else "normal",
                           "designed_identifiable": designed_identifiable, "injected": inj, "environment": env,
                           "mechanisms": [vocab.mechanism_id(f) for f in inj],
                           "entities": spec.get("entities", [])})
    return write(split, samples, faults, refs, modes)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _jsonl(p: Path, rows: list[dict]) -> None:
    p.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows), encoding="utf-8",
                 newline="\n")


def write(split, samples, faults, refs, modes) -> dict[str, Any]:
    d = split_dir(split)
    d.mkdir(parents=True, exist_ok=True)
    _jsonl(d / "samples.jsonl", samples)
    _jsonl(d / "faults.jsonl", faults)
    _jsonl(d / "references.jsonl", refs)
    from collections import Counter
    m = {"split": split, "generator_version": GENERATOR_VERSION, "world_version": truth.WORLD_VERSION,
         "n_tasks": len(samples), "per_domain": dict(Counter(s["workflow"] for s in samples)),
         "categories": dict(Counter(f["category"] for f in faults)),
         "reference_modes": dict(Counter(modes.values())),
         "samples_sha256": _sha(d / "samples.jsonl"), "faults_sha256": _sha(d / "faults.jsonl"),
         "references_sha256": _sha(d / "references.jsonl"),
         "templates_sha256": _sha(PROJECT_ROOT / "datasets" / "v3" / "templates" / f"{split}.json"),
         "note": "procedurally isolated SYNTHETIC benchmark; references are a synthetic fact source; "
                 "one record per task, seeds are not tasks"}
    (d / "manifest.json").write_text(json.dumps(m, indent=2), encoding="utf-8", newline="\n")
    return m


def load(split: str) -> tuple[list[dict], dict[str, dict]]:
    d = split_dir(split)
    samples = [json.loads(x) for x in (d / "samples.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    faults = {f["sample_id"]: f for f in (json.loads(x) for x in
                                          (d / "faults.jsonl").read_text(encoding="utf-8").splitlines() if x.strip())}
    return samples, faults


def version(split: str) -> str:
    m = json.loads((split_dir(split) / "manifest.json").read_text(encoding="utf-8"))
    return f"v3/{split}@{m['samples_sha256'][:12]}+{m['faults_sha256'][:12]}+{m['references_sha256'][:12]}"


if __name__ == "__main__":
    import sys

    print(json.dumps(generate(sys.argv[1] if len(sys.argv) > 1 else "dev3"), indent=1))
