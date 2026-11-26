"""Deterministic travel tools backed by the fixed catalog fixture."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from .catalog_gen import catalog_path


class ToolArgumentError(ValueError):
    """Raised when a tool receives invalid arguments."""


class ToolUpstreamError(RuntimeError):
    """Raised when the (simulated) upstream service fails."""


class ToolRateLimited(ToolUpstreamError):
    """HTTP 429 from the (simulated) upstream; retryable."""


class DatabaseUnavailable(ToolUpstreamError):
    """Transient database connection failure behind a tool; retryable."""


@lru_cache(maxsize=1)
def load_catalog() -> dict[str, Any]:
    return json.loads(catalog_path().read_text(encoding="utf-8"))


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise ToolArgumentError(msg)


def search_flights(origin: str, destination: str) -> dict[str, Any]:
    _require(isinstance(origin, str) and origin, "origin must be a non-empty string")
    _require(isinstance(destination, str) and destination, "destination must be a non-empty string")
    cat = load_catalog()
    found = [f for f in cat["flights"] if f["origin"].lower() == origin.lower() and f["destination"].lower() == destination.lower()]
    return {"flights": sorted(found, key=lambda f: (f["price"], f["id"]))}


def search_hotels(city: str, min_stars: int = 0, max_price_per_night: float | None = None) -> dict[str, Any]:
    _require(isinstance(city, str) and city, "city must be a non-empty string")
    _require(isinstance(min_stars, int) and 0 <= min_stars <= 5, "min_stars must be an int in [0, 5]")
    if max_price_per_night is not None:
        _require(isinstance(max_price_per_night, (int, float)) and max_price_per_night > 0, "max_price_per_night must be > 0")
    entry = load_catalog()["cities"].get(_canon_city(city))
    hotels = entry["hotels"] if entry else []
    out = [h for h in hotels if h["stars"] >= min_stars and (max_price_per_night is None or h["price_per_night"] <= max_price_per_night)]
    return {"hotels": sorted(out, key=lambda h: (h["price_per_night"], h["id"]))}


def search_attractions(city: str, interests: list[str] | None = None) -> dict[str, Any]:
    _require(isinstance(city, str) and city, "city must be a non-empty string")
    interests = [i.lower() for i in (interests or [])]
    entry = load_catalog()["cities"].get(_canon_city(city))
    items = entry["attractions"] if entry else []
    if interests:
        preferred = [a for a in items if a["category"] in interests]
        others = [a for a in items if a["category"] not in interests]
        items = preferred + others
    return {"attractions": items}


def calc_budget(
    flight_price: float,
    travelers: int,
    hotel_price_per_night: float,
    nights: int,
    rooms: int,
    attraction_prices: list[float],
    daily_food_per_person: float = 35.0,
) -> dict[str, Any]:
    _require(isinstance(travelers, int) and travelers >= 1, "travelers must be an int >= 1")
    _require(isinstance(nights, int) and nights >= 1, "nights must be an int >= 1")
    _require(isinstance(rooms, int) and rooms >= 1, "rooms must be an int >= 1")
    _require(isinstance(flight_price, (int, float)) and flight_price >= 0, "flight_price must be >= 0")
    _require(isinstance(hotel_price_per_night, (int, float)) and hotel_price_per_night >= 0, "hotel price must be >= 0")
    _require(all(isinstance(p, (int, float)) and p >= 0 for p in attraction_prices), "attraction prices must be >= 0")
    flights = flight_price * travelers
    lodging = hotel_price_per_night * nights * rooms
    activities = sum(attraction_prices) * travelers
    food = daily_food_per_person * (nights + 1) * travelers
    total = round(flights + lodging + activities + food, 2)
    return {
        "flights": round(flights, 2),
        "lodging": round(lodging, 2),
        "activities": round(activities, 2),
        "food": round(food, 2),
        "total": total,
    }


def check_constraints(plan: dict[str, Any], constraints: dict[str, Any]) -> dict[str, Any]:
    _require(isinstance(plan, dict) and isinstance(constraints, dict), "plan and constraints must be objects")
    violations = []
    total = (plan.get("budget") or {}).get("total")
    if constraints.get("budget") is not None and total is not None and total > constraints["budget"]:
        violations.append({"code": "over_budget", "detail": f"total {total} > budget {constraints['budget']}"})
    hotel = plan.get("hotel") or {}
    if constraints.get("min_stars") and hotel.get("stars", 0) < constraints["min_stars"]:
        violations.append({"code": "hotel_stars", "detail": f"{hotel.get('stars')} < {constraints['min_stars']}"})
    days = plan.get("days") or []
    if constraints.get("days") and len(days) != constraints["days"]:
        violations.append({"code": "day_count", "detail": f"{len(days)} != {constraints['days']}"})
    if plan.get("destination") and constraints.get("destination") and _canon_city(plan["destination"]) != _canon_city(constraints["destination"]):
        violations.append({"code": "destination", "detail": "plan destination differs from request"})
    return {"violations": violations, "ok": not violations}


def verify_fact(kind: str, item_id: str) -> dict[str, Any]:
    """Independent lookup against the canonical catalog (used for fact checking)."""
    _require(kind in {"hotel", "flight", "attraction"}, "kind must be hotel|flight|attraction")
    cat = load_catalog()
    if kind == "flight":
        rec = next((f for f in cat["flights"] if f["id"] == item_id), None)
    else:
        key = "hotels" if kind == "hotel" else "attractions"
        rec = next((x for c in cat["cities"].values() for x in c[key] if x["id"] == item_id), None)
    return {"found": rec is not None, "record": rec}


def _canon_city(city: str) -> str:
    cities = load_catalog()["cities"]
    for name in cities:
        if name.lower() == city.strip().lower():
            return name
    return city.strip()


def known_cities() -> list[str]:
    return list(load_catalog()["cities"].keys())
