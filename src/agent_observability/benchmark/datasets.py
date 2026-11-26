"""Deterministic dataset generation with split isolation.

Layout per split (``datasets/<split>/``):
  samples.jsonl  -- task inputs + fault-agnostic expectations (used by runtime & evaluators)
  faults.jsonl   -- fault plans keyed by sample_id (used ONLY by the injector / GT scorer)
  manifest.json  -- counts, sha256 hashes, generator version

Splits use disjoint destination cities and disjoint request templates so that the
test split cannot be "learned" from dev/calibration material (see leakage audit).
The expected outcome is fault-agnostic: what a correct system should deliver to the
user for this request. Fault labels never appear in samples.jsonl.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from pathlib import Path
from typing import Any

from ..config import PROJECT_ROOT
from ..tools import travel

GENERATOR_VERSION = "datasets-v1"
SPLIT_SEEDS = {"dev": 101, "calibration": 202, "test": 303, "stress": 404}
SPLIT_CITIES = {
    "dev": ["Kyoto", "Osaka", "Paris", "Rome", "Barcelona", "Bangkok", "Seoul", "Sydney"],
    "calibration": ["Kyoto", "Paris", "Bangkok", "Seoul"],
    "test": ["Lisbon", "Prague", "Istanbul", "Hanoi", "Vienna", "Chiang Mai", "Kuala Lumpur", "Cape Town"],
    "stress": ["Lisbon", "Prague", "Istanbul", "Hanoi", "Vienna", "Chiang Mai", "Kuala Lumpur", "Cape Town"],
}
NO_RESULT_CITY = {"dev": "Reykjavik", "calibration": "Reykjavik", "test": "Ushuaia", "stress": "Ushuaia"}
ORIGINS = {"dev": ["Shanghai", "Tokyo", "London"], "calibration": ["Beijing", "Singapore"],
           "test": ["Beijing", "Singapore", "New York"], "stress": ["Beijing", "Singapore", "New York"]}
TEMPLATES = {
    "dev": [
        "Plan a {days}-day trip from {origin} to {dest} for {travelers} travelers with a total budget of {budget} USD. "
        "Interests: {interests}. Hotel at least {stars} stars.",
        "I want to visit {dest} for {days} days, departing {origin}. {travelers} people, budget of ${budget}. "
        "We like {interests}.",
    ],
    "calibration": [
        "Help me organise {days} days in {dest} from {origin}: {travelers} travellers, max ${budget}, "
        "interested in {interests}, {stars}-star hotel minimum.",
    ],
    "stress": [
        "We are {travelers} people flying out of {origin}; we'd like {days} days in {dest}, spending no more than "
        "${budget} in total. We love {interests}, {stars}-star hotels or better.",
    ],
    "test": [
        "We are {travelers} people flying out of {origin}; we'd like {days} days in {dest}, spending no more than "
        "${budget} in total. We love {interests}, {stars}-star hotels or better.",
        "{days} days in {dest} please, leaving from {origin}. Group of {travelers} adults, budget cap at {budget} USD, "
        "interests: {interests}.",
    ],
}
# scenario -> (count per split dev/calibration/test, fault plan builder)
SCENARIOS = [
    ("normal", (5, 6, 8)),
    ("budget_conflict", (2, 2, 3)),
    ("missing_constraints", (2, 2, 3)),
    ("no_results", (1, 1, 2)),
    ("tool_timeout_transient", (2, 1, 3)),
    ("tool_timeout_persistent", (1, 0, 2)),
    ("tool_error_transient", (1, 1, 2)),
    ("tool_error_persistent", (1, 0, 2)),
    ("invalid_args", (2, 1, 3)),
    ("wrong_fact", (2, 1, 3)),
    ("wrong_fact_persistent", (1, 0, 2)),
    ("duplicate_call", (1, 0, 2)),
    ("corrupt_message", (2, 1, 3)),
    ("multi_fault", (1, 0, 2)),
]
SPLIT_INDEX = {"dev": 0, "calibration": 1, "test": 2}
INTEREST_SETS = [["food", "culture"], ["nature"], ["history", "art"], ["shopping", "food"], ["family"], ["nightlife", "food"]]


def _min_total(origin: str, dest: str, days: int, travelers: int, stars: int) -> float | None:
    flights = travel.search_flights(origin, dest)["flights"]
    hotels = travel.search_hotels(dest, min_stars=stars)["hotels"]
    if not flights or not hotels:
        return None
    nights = max(days - 1, 1)
    b = travel.calc_budget(flights[0]["price"], travelers, hotels[0]["price_per_night"], nights,
                           math.ceil(travelers / 2), [], 35.0)
    return b["total"]


def _full_total(origin, dest, days, travelers, stars, interests) -> float:
    flights = travel.search_flights(origin, dest)["flights"]
    hotels = travel.search_hotels(dest, min_stars=stars)["hotels"]
    atts = travel.search_attractions(dest, interests)["attractions"][: 2 * days]
    nights = max(days - 1, 1)
    return travel.calc_budget(flights[0]["price"], travelers, hotels[0]["price_per_night"], nights,
                              math.ceil(travelers / 2), [a["price"] for a in atts], 35.0)["total"]


FAULT_PLANS: dict[str, list[dict[str, Any]]] = {
    "tool_timeout_transient": [{"fault_type": "timeout", "target_agent": "researcher", "target": "search_hotels"},
                               {"fault_type": "timeout", "target_agent": "researcher", "target": "search_flights"}],
    "tool_timeout_persistent": [{"fault_type": "timeout", "target_agent": "researcher", "target": "search_flights",
                                 "persistent": True}],
    "tool_error_transient": [{"fault_type": "tool_error", "target_agent": "researcher", "target": "search_attractions"},
                             {"fault_type": "tool_error", "target_agent": "reviewer", "target": "verify_fact"}],
    "tool_error_persistent": [{"fault_type": "tool_error", "target_agent": "researcher", "target": "search_hotels",
                               "persistent": True}],
    "invalid_args": [{"fault_type": "invalid_args", "target_agent": "budget", "target": "calc_budget"},
                     {"fault_type": "invalid_args", "target_agent": "researcher", "target": "search_hotels"}],
    "wrong_fact": [{"fault_type": "wrong_fact", "target_agent": "researcher", "target": "search_hotels"},
                   {"fault_type": "wrong_fact", "target_agent": "researcher", "target": "search_flights"}],
    "wrong_fact_persistent": [{"fault_type": "wrong_fact", "target_agent": "researcher", "target": "search_hotels",
                               "persistent": True}],
    "duplicate_call": [{"fault_type": "duplicate_call", "target_agent": "researcher", "target": "search_attractions"},
                       {"fault_type": "duplicate_call", "target_agent": "budget", "target": "calc_budget"}],
    "corrupt_message": [{"fault_type": "corrupt_message", "target_agent": "researcher", "target": "budget_request"},
                        {"fault_type": "corrupt_message", "target_agent": "budget", "target": "plan_request"},
                        {"fault_type": "corrupt_message", "target_agent": "planner", "target": "review_request"}],
}


# Stress split (created AFTER the attribution method and gates were frozen): fault injection
# points never used in dev/calibration/test. Used once, for an honest out-of-distribution probe.
STRESS_PLANS: dict[str, list[dict[str, Any]]] = {
    "stress_wrong_fact_attraction": [{"fault_type": "wrong_fact", "target_agent": "researcher",
                                      "target": "search_attractions"}],
    "stress_timeout_verify": [{"fault_type": "timeout", "target_agent": "reviewer", "target": "verify_fact"}],
    "stress_tool_error_calc": [{"fault_type": "tool_error", "target_agent": "budget", "target": "calc_budget"}],
    "stress_invalid_args_check": [{"fault_type": "invalid_args", "target_agent": "reviewer",
                                   "target": "check_constraints"}],
    "stress_duplicate_verify": [{"fault_type": "duplicate_call", "target_agent": "reviewer", "target": "verify_fact"}],
    "stress_timeout_persistent_calc": [{"fault_type": "timeout", "target_agent": "budget", "target": "calc_budget",
                                        "persistent": True}],
    "stress_multi3": [{"fault_type": "timeout", "target_agent": "researcher", "target": "search_attractions"},
                      {"fault_type": "wrong_fact", "target_agent": "researcher", "target": "search_flights"},
                      {"fault_type": "duplicate_call", "target_agent": "budget", "target": "calc_budget"}],
}
STRESS_COUNTS = {"normal": 4, "stress_wrong_fact_attraction": 4, "stress_timeout_verify": 3,
                 "stress_tool_error_calc": 3, "stress_invalid_args_check": 3, "stress_duplicate_verify": 3,
                 "stress_timeout_persistent_calc": 2, "stress_multi3": 3}


def _fault_plan(scenario: str, rng: random.Random, sample_id: str) -> list[dict[str, Any]]:
    if scenario in STRESS_PLANS:
        specs = [dict(x) for x in STRESS_PLANS[scenario]]
    elif scenario == "multi_fault":
        a = rng.choice(FAULT_PLANS["tool_timeout_transient"] + FAULT_PLANS["invalid_args"])
        b = rng.choice(FAULT_PLANS["wrong_fact"] + FAULT_PLANS["corrupt_message"])
        specs = [dict(a), dict(b)]
    elif scenario in FAULT_PLANS:
        specs = [dict(rng.choice(FAULT_PLANS[scenario]))]
    else:
        specs = []
    for i, s in enumerate(specs):
        s["fault_id"] = f"{sample_id}-f{i + 1}"
    return specs


def generate_split(split: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rng = random.Random(SPLIT_SEEDS[split])
    samples, faults = [], []
    idx = 0
    plan = list(STRESS_COUNTS.items()) if split == "stress" else [(sc, c[SPLIT_INDEX[split]]) for sc, c in SCENARIOS]
    for scenario, count in plan:
        for _ in range(count):
            idx += 1
            sample_id = f"{split}-{idx:03d}"
            origin = rng.choice(ORIGINS[split])
            dest = NO_RESULT_CITY[split] if scenario == "no_results" else rng.choice(SPLIT_CITIES[split])
            days = rng.randint(2, 5)
            travelers = rng.randint(1, 4)
            stars = rng.choice([0, 3, 3, 4])
            interests = rng.choice(INTEREST_SETS)
            template_id = rng.randrange(len(TEMPLATES[split]))
            template = TEMPLATES[split][template_id]
            if scenario == "no_results":
                budget = 6000
            else:
                base = _full_total(origin, dest, days, travelers, stars, interests)
                if scenario == "budget_conflict":
                    budget = int(_min_total(origin, dest, days, travelers, stars) * rng.uniform(0.45, 0.7))
                else:
                    budget = int(math.ceil(base * rng.uniform(1.25, 1.6) / 50) * 50)
            fields = {"days": days, "origin": origin, "dest": dest, "travelers": travelers, "budget": budget,
                      "interests": " and ".join(interests), "stars": stars}
            if "{stars}" not in template:
                stars_effective = 0
            else:
                stars_effective = stars
            request = template.format(**fields)
            expected_constraints = {"origin": origin, "destination": dest, "days": days, "travelers": travelers,
                                    "budget": float(budget), "interests": interests, "min_stars": stars_effective}
            missing: list[str] = []
            if scenario == "missing_constraints":
                drop = rng.choice([["budget"], ["origin"], ["days", "budget"]])
                request = _drop(request, drop, fields, split, template_id)
                for d in drop:
                    expected_constraints[d] = None
                missing = sorted(drop)
            expected_outcome = {
                "budget_conflict": "budget_conflict",
                "missing_constraints": "clarification",
                "no_results": "no_feasible_plan",
            }.get(scenario, "plan")
            samples.append({
                "sample_id": sample_id,
                "split": split,
                "scenario_id": scenario,
                "template_id": f"{split}-t{template_id}",
                "request": request,
                "expected": {"outcome": expected_outcome, "constraints": expected_constraints,
                             "missing_fields": missing},
            })
            faults.append({"sample_id": sample_id, "faults": _fault_plan(scenario, rng, sample_id)})
    return samples, faults


_DROP_PHRASES = {
    "budget": [" with a total budget of {budget} USD", ", budget of ${budget}", ", max ${budget}",
               ", spending no more than ${budget} in total", ", budget cap at {budget} USD"],
    "origin": [" from {origin}", ", departing {origin}", " flying out of {origin}", ", leaving from {origin}"],
    "days": ["{days}-day ", " for {days} days", "{days} days in", "; we'd like {days} days in"],
}
_DROP_REPLACEMENTS = {"{days} days in": "Some days in", "; we'd like {days} days in": "; we'd like to visit"}


def _drop(request: str, drop: list[str], fields: dict[str, Any], split: str, template_id: int) -> str:
    for d in drop:
        for phrase in _DROP_PHRASES[d]:
            concrete = phrase.format(**fields)
            if concrete in request:
                repl = _DROP_REPLACEMENTS.get(phrase, "")
                request = request.replace(concrete, repl.format(**fields) if repl else "", 1)
                break
    return request


def dataset_dir(split: str) -> Path:
    return PROJECT_ROOT / "datasets" / split


def _sha(path: Path) -> str:
    # newline-normalised so the hash is identical on Windows and Linux checkouts
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def write_split(split: str) -> dict[str, Any]:
    samples, faults = generate_split(split)
    d = dataset_dir(split)
    d.mkdir(parents=True, exist_ok=True)
    sp, fp = d / "samples.jsonl", d / "faults.jsonl"
    sp.write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in samples), encoding="utf-8", newline="\n")
    fp.write_text("".join(json.dumps(f, ensure_ascii=False) + "\n" for f in faults), encoding="utf-8", newline="\n")
    manifest = {
        "split": split,
        "generator_version": GENERATOR_VERSION,
        "catalog_version": travel.load_catalog()["version"],
        "seed": SPLIT_SEEDS[split],
        "samples": len(samples),
        "samples_sha256": _sha(sp),
        "faults_sha256": _sha(fp),
        "scenarios": {sc: sum(1 for s in samples if s["scenario_id"] == sc) for sc in sorted({x["scenario_id"] for x in samples})},
        "note": "Synthetic development data. Not statistically representative of real travel requests.",
    }
    (d / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8", newline="\n")
    return manifest


def load_samples(split: str) -> list[dict[str, Any]]:
    p = dataset_dir(split) / "samples.jsonl"
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_fault_plans(split: str) -> dict[str, list[dict[str, Any]]]:
    p = dataset_dir(split) / "faults.jsonl"
    return {r["sample_id"]: r["faults"] for r in (json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip())}


def dataset_version(split: str) -> str:
    m = json.loads((dataset_dir(split) / "manifest.json").read_text(encoding="utf-8"))
    return f"{split}@{m['samples_sha256'][:12]}+{m['faults_sha256'][:12]}"


def main() -> None:
    for split in SPLIT_SEEDS:
        m = write_split(split)
        print(split, m["samples"], m["samples_sha256"][:12])


if __name__ == "__main__":
    main()
