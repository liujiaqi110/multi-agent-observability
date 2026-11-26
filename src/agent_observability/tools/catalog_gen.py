"""Deterministic generator for the fixed travel catalog fixture.

Run: ``python -m agent_observability.tools.catalog_gen`` (writes datasets/fixtures/travel_catalog.json).
The catalog is synthetic; prices are not real-world prices.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

from ..config import PROJECT_ROOT

CATALOG_VERSION = "catalog-v1"
SEED = 20261126

ORIGINS = ["Shanghai", "Beijing", "Tokyo", "Singapore", "London", "New York"]
CITIES = {
    # city: (country, base hotel price, flight base, attraction count)
    "Kyoto": ("Japan", 120, 320, 8),
    "Osaka": ("Japan", 105, 300, 7),
    "Paris": ("France", 180, 650, 9),
    "Rome": ("Italy", 150, 620, 8),
    "Barcelona": ("Spain", 140, 600, 8),
    "Bangkok": ("Thailand", 60, 280, 8),
    "Seoul": ("South Korea", 110, 260, 7),
    "Sydney": ("Australia", 170, 900, 7),
    "Lisbon": ("Portugal", 115, 640, 7),
    "Prague": ("Czechia", 95, 610, 7),
    "Istanbul": ("Turkey", 90, 540, 8),
    "Hanoi": ("Vietnam", 55, 240, 7),
    "Vienna": ("Austria", 140, 630, 7),
    "Chiang Mai": ("Thailand", 45, 300, 6),
    "Kuala Lumpur": ("Malaysia", 65, 230, 6),
    "Cape Town": ("South Africa", 100, 980, 6),
    "Reykjavik": ("Iceland", 0, 820, 5),  # no hotels => "no results" scenarios
    "Ushuaia": ("Argentina", 130, 0, 4),  # no flights => "no results" scenarios
}
CATEGORIES = ["culture", "food", "nature", "history", "art", "shopping", "nightlife", "family"]
HOTEL_WORDS = ["Grand", "Garden", "Central", "Harbor", "Old Town", "Riverside", "Skyline", "Budget", "Lotus", "Park"]
AIRLINES = ["Skyways", "Blue Air", "Orient Express Air", "Polar Wings", "Coastal Jet"]


def generate(seed: int = SEED) -> dict:
    rng = random.Random(seed)
    cities = {}
    flights = []
    fcount = 0
    for city, (country, hbase, fbase, acount) in CITIES.items():
        slug = city.lower().replace(" ", "-")
        hotels = []
        if hbase:
            for i in range(6):
                stars = [2, 3, 3, 4, 4, 5][i]
                price = round(hbase * (0.45 + 0.28 * stars) * rng.uniform(0.85, 1.15))
                hotels.append(
                    {
                        "id": f"h-{slug}-{i + 1}",
                        "name": f"{rng.choice(HOTEL_WORDS)} {city} {['Inn', 'Hotel', 'Suites', 'Lodge'][i % 4]}",
                        "city": city,
                        "stars": stars,
                        "price_per_night": price,
                        "rating": round(rng.uniform(3.4, 4.9), 1),
                    }
                )
        attractions = []
        for i in range(acount):
            cat = CATEGORIES[(i + len(city)) % len(CATEGORIES)]
            price = 0 if i % 3 == 0 else round(rng.uniform(8, 60))
            attractions.append(
                {
                    "id": f"a-{slug}-{i + 1}",
                    "name": f"{city} {cat.title()} Spot {i + 1}",
                    "city": city,
                    "category": cat,
                    "price": price,
                    "duration_h": rng.choice([1.5, 2, 2.5, 3, 4]),
                }
            )
        cities[city] = {"country": country, "hotels": hotels, "attractions": attractions}
        if fbase:
            for origin in ORIGINS:
                for j in range(3):
                    fcount += 1
                    flights.append(
                        {
                            "id": f"f-{fcount:04d}",
                            "origin": origin,
                            "destination": city,
                            "airline": rng.choice(AIRLINES),
                            "price": round(fbase * rng.uniform(0.8, 1.35) * (1 + 0.25 * j)),
                            "duration_h": round(rng.uniform(2, 14), 1),
                        }
                    )
    return {"version": CATALOG_VERSION, "seed": seed, "currency": "USD", "synthetic": True, "cities": cities, "flights": flights}


def catalog_path() -> Path:
    return PROJECT_ROOT / "datasets" / "fixtures" / "travel_catalog.json"


def main() -> None:
    path = catalog_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(generate(), indent=1, ensure_ascii=False), encoding="utf-8", newline="\n")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
