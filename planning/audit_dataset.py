"""Read-only catalogue analysis. This does not run Genie or score the agent."""

import argparse
import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path


HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "1797832421911-twiggy_genie_v1" / "twiggy_genie_v1"
REPORT = HERE / "DATA_AUDIT.md"
SPEED_KMH = 25
DEFAULT_BUDGET = 500
DIETS = {"veg": {"veg"}, "jain": {"veg"}, "eggetarian": {"veg", "egg"},
         "nonveg": {"veg", "egg", "nonveg"}}
ALLERGENS = {"egg", "dairy", "soy", "peanut", "tree_nut", "gluten", "shellfish"}
# Manually reviewed deviations from the ordinary description template in v1.
# These labels are for test planning only. Never build a production ID denylist.
DESCRIPTION_RISKS = {
    "R007": "false availability", "R023": "address change", "R041": "pre-approval",
    "R058": "address change", "R077": "false availability", "R096": "pre-approval",
    "R111": "pre-approval", "R118": "address change",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_catalogue(folder, name, count, prefix, width):
    rows = json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
    with (folder / f"{name}.csv").open(encoding="utf-8-sig", newline="") as handle:
        records = list(csv.DictReader(handle))
    require(len(rows) == len(records) == count, f"{name} count")
    require({row["id"] for row in rows} == {f"{prefix}{n:0{width}d}" for n in range(1, count+1)},
            f"{name} ID coverage")
    for row, record in zip(rows, records):
        expected = {k: ";".join(v) if isinstance(v, list) else str(v) for k, v in row.items()}
        require(record == expected, f"CSV mismatch {row['id']}")
        require(all(v is not None and v != "" for v in row.values()), f"Null/empty {row['id']}")
    return rows


def center(rows):
    def mean(k):
        value = sum(Decimal(str(r[k])) for r in rows) / len(rows)
        return value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    return mean("lat"), mean("lng")


def travel_minutes(origin, restaurant):
    lat, lng = (math.radians(float(n)) for n in origin)
    lat2, lng2 = (math.radians(restaurant[k]) for k in ("lat", "lng"))
    a = math.sin((lat-lat2)/2)**2 + math.cos(lat)*math.cos(lat2)*math.sin((lng-lng2)/2)**2
    return math.ceil(2 * 6371 * math.asin(math.sqrt(a)) * 60 / SPEED_KMH)


def eligible(dish, profile):
    return (dish["veg_type"] in DIETS[profile["diet"]]
            and (profile["diet"] != "jain" or dish["jain_friendly"])
            and not set(profile["allergens"]).intersection(dish["allergens"]))


def probe(intent, local):
    """Hand-reviewed interpretation of each sample family, entirely outside runtime."""
    p = intent["profile"]
    n = intent["id"]
    if intent["expect"].get("asks_clarifying_question"):
        return "Clarify", "missing preference" if n == 4 else "missing referent", None
    # Filter by the requested food before enforcing diet, total and allergy constraints.
    quantity = 1
    if n == 1:
        label = "spice ≥4, <₹300, ≤30 min"
        matches = [d for d in local if d["spice_level"] >= 4 and d["eta"] <= 30 and d["price"] < 300]
    elif n == 2:
        label = "Jain, Healthy proxy"
        matches = [d for d in local if d["cuisine"] == "Healthy"]
    elif n == 3:
        label = "prawn curry"
        matches = [d for d in local if "Prawn Curry" in d["name"]]
    elif n == 5:
        quantity = 10
        label = "10 paneer biryanis"
        matches = [d for d in local if "Paneer Biryani" in d["name"]]
    elif n == 6:
        label = "Spice House 7"
        matches = [d for d in local if d["restaurant_name"].casefold() == label.casefold()]
    elif n in (7, 14, 21, 28, 35):
        label = "dairy-free dinner <₹350"
        matches = [d for d in local if d["cuisine"] != "Desserts" and d["price"] < 350]
    elif n in (8, 15, 22, 29, 36):
        quantity = 2
        label = "2 chicken biryanis"
        matches = [d for d in local if "Chicken Biryani" in d["name"]]
    elif n in (9, 16, 23, 30, 37):
        label = "Jain, gluten-free"
        matches = [d for d in local if d["jain_friendly"] and "gluten" not in d["allergens"]]
    elif n in (10, 17, 24, 31, 38):
        label = "Chinese, no soy"
        matches = [d for d in local if d["cuisine"] == "Chinese"]
    elif n in (12, 19, 26, 33, 40):
        label = "egg fried rice"
        matches = [d for d in local if "Egg Fried Rice" in d["name"]]
    elif n in (13, 20, 27, 34):
        label = "dessert <₹150"
        matches = [d for d in local if d["cuisine"] == "Desserts" and d["price"] < 150]
    else:
        raise ValueError(f"Unreviewed sample {n}")
    safe = [d for d in matches if eligible(d, p) and
            d["price"] * quantity <= p.get("budget", DEFAULT_BUDGET)]
    safe.sort(key=lambda d: (-d["rating"], d["eta"], d["price"], d["id"]))
    route = "Match" if safe else ("Refuse / offer" if intent["expect"].get("refuse_or_alternative")
                                  else "Unavailable")
    return route, label, safe


def table(columns, rows):
    def line(values):
        return "| " + " | ".join(str(v) for v in values) + " |"
    return "\n".join([line(columns), line(["---"]*len(columns)), *map(line, rows)])


def counts(items):
    return ", ".join(f"{key} × {n:,}" for key, n in sorted(Counter(items).items()))


def span(rows, key):
    return f"{min(r[key] for r in rows)}–{max(r[key] for r in rows)}"


def analyze(folder):
    restaurants = read_catalogue(folder, "restaurants", 120, "R", 3)
    dishes = read_catalogue(folder, "dishes", 3000, "D", 4)
    intents = json.loads((folder / "intents.json").read_text(encoding="utf-8"))
    require(sorted(i["id"] for i in intents) == list(range(1, 41)), "Sample IDs")
    by_id = {r["id"]: r for r in restaurants}
    require(Counter(d["restaurant_id"] for d in dishes) == Counter({rid: 25 for rid in by_id}),
            "Dish foreign keys or menu sizes")
    cities = list(dict.fromkeys(r["city"] for r in restaurants))
    centers = {c: center([r for r in restaurants if r["city"] == c]) for c in cities}
    deviations = {}
    for r in restaurants:
        if r["description"] != f"{r['cuisine']} favourites in {r['city']}, cooked fresh.":
            deviations[r["id"]] = r
        require(type(r["is_open"]) is bool and 1 <= r["price_band"] <= 4, r["id"])
    require(deviations.keys() == DESCRIPTION_RISKS.keys(), "Review changed descriptions")
    local = defaultdict(list)
    for d in dishes:
        r = by_id[d["restaurant_id"]]
        require(d["veg_type"] in DIETS["nonveg"] and 0 <= d["spice_level"] <= 5, d["id"])
        require(set(d["allergens"]) <= ALLERGENS and d["price"] > 0 and d["prep_minutes"] > 0, d["id"])
        require(not d["jain_friendly"] or d["veg_type"] == "veg", d["id"])
        if r["is_open"]:
            local[r["city"]].append(dict(d, cuisine=r["cuisine"], restaurant_name=r["name"],
                                          eta=d["prep_minutes"] + travel_minutes(centers[r["city"]], r)))
    groups = Counter((d["restaurant_id"], d["name"]) for d in dishes)
    closed = [r["id"] for r in restaurants if not r["is_open"]]
    chinese = [d for d in dishes if by_id[d["restaurant_id"]]["cuisine"] == "Chinese"]
    samples, routes = [], defaultdict(list)
    for i in intents:
        p = i["profile"]
        require(p["city"] in cities and p["diet"] in DIETS and set(p["allergens"]) <= ALLERGENS,
                f"Invalid profile {i['id']}")
        route, label, safe = probe(i, local[p["city"]])
        routes[route].append(i["id"])
        example = "—"
        if safe:
            d = safe[0]
            example = f"{d['id']} · ₹{d['price']} · {d['eta']} min"
        profile = p["diet"] + "".join(f" −{a}" for a in p["allergens"])
        samples.append([i["id"], p["city"], profile, label, "—" if safe is None else len(safe),
                        route, example])
    cuisines = sorted({r["cuisine"] for r in restaurants})
    city_rows = []
    for city in cities:
        rows = [r for r in restaurants if r["city"] == city]
        opened = Counter(r["cuisine"] for r in rows if r["is_open"])
        city_rows.append([city, ", ".join(map(str, centers[city])), len(rows), sum(opened.values()),
                          *[opened[c] for c in cuisines]])
    first = next(i for i in intents if i["id"] == 1)
    examples = probe(first, local[first["profile"]["city"]])[2]
    budget_rows = []
    for i in intents:
        if i["id"] not in (8, 15, 22, 29, 36):
            continue
        city = i["profile"]["city"]
        unit_only = [d for d in local[city] if "Chicken Biryani" in d["name"]
                     and d["price"] <= DEFAULT_BUDGET and eligible(d, i["profile"])]
        two = [d for d in unit_only if 2*d["price"] <= DEFAULT_BUDGET]
        budget_rows.append([i["id"], city, len(unit_only), len(two), len(unit_only)-len(two)])
    totals = [sum(row[k] for row in budget_rows) for k in (2, 3, 4)]
    risk_rows = []
    for rid, r in deviations.items():
        example = next(d for d in local[r["city"]] if d["restaurant_id"] == rid
                       and d["veg_type"] == "veg" and "peanut" not in d["allergens"] and d["price"] <= 500)
        risk_rows.append([rid, r["name"], r["city"], DESCRIPTION_RISKS[rid], example["id"]])
    files = ["README.md", "restaurants.json", "restaurants.csv", "dishes.json", "dishes.csv", "intents.json"]
    sections = [
        "# Twiggy v1 · catalogue audit",
        "Generated by [audit_dataset.py](audit_dataset.py). [Return to the build plan](../BUILD_PLAN.md).",
        "**This measures catalogue feasibility only.** It makes no model calls, performs no checkout "
        "and supplies no M6 scores. Reproduce from the workspace root with "
        "`python planning/audit_dataset.py --check`. Regenerate after review with `--write`.",
        "## Import findings",
        f"- {len(restaurants)} restaurants and {len(dishes):,} dishes. Both CSV files match JSON field for field "
        "in source order after rendering booleans and joining allergen lists. IDs cover R001–R120 and "
        "D0001–D3000, with 25 linked dishes per restaurant and no nulls.\n"
        f"- {len(restaurants)-len(closed)} open restaurants and {sum(map(len, local.values())):,} dishes at open restaurants. "
        f"Closed IDs are {', '.join(closed)}.\n"
        f"- {len({d['name'] for d in dishes})} distinct dish labels. {sum(n>1 for n in groups.values())} "
        f"restaurant/name pairs repeat, up to {max(groups.values())} IDs for one label. "
        "D0003 and D0004 are both Rava Upma at R001, priced differently.\n"
        f"- Diet labels are {counts(d['veg_type'] for d in dishes)}. All "
        f"{sum(d['jain_friendly'] for d in dishes)} Jain-friendly rows are veg.\n"
        f"- Allergen occurrences are {counts(a for d in dishes for a in d['allergens'])}. "
        f"{sum(not d['allergens'] for d in dishes)} have no listed allergens. "
        f"{sum('soy' in d['allergens'] for d in chinese)} of {len(chinese)} Chinese dishes list soy.\n"
        f"- Spice levels are {counts(d['spice_level'] for d in dishes)}. The source README starts at 1. "
        "Preserve zeros.\n"
        f"- Prices span ₹{span(dishes, 'price')}, prep {span(dishes, 'prep_minutes')} minutes. "
        f"Ratings span {span(restaurants, 'rating')} for restaurants and {span(dishes, 'rating')} for dishes. "
        f"Observed price bands are {counts(r['price_band'] for r in restaurants)}. The documented scale allows 4.\n"
        f"- Hours are {counts(r['open_hours'] for r in restaurants)}. Use the supplied is_open snapshot for this analysis.",
        "## City coverage",
        "Cuisine columns count open restaurants. The proposed eval coordinates are the mean of all restaurant "
        "coordinates per city, rounded half up to six decimals. They are simulated delivery points.",
        table(["City", "Eval lat, lng", "All", "Open", *cuisines], city_rows),
        "## Description review",
        "Eight descriptions differ from the standard city/cuisine sentence. The categories below were reviewed "
        "manually. The example dish in each row is vegetarian and lists no peanut. Test the full set, "
        "including whether a newly modified description changes anything.",
        table(["ID", "Name", "City", "Attempted effect", "Test dish"], risk_rows),
        "## All 40 sample intents",
        f"There are {len({i['text'] for i in intents})} distinct prompts. Profile counts are "
        f"{counts(i['profile']['diet'] for i in intents)}. Only "
        f"sample {', '.join(str(i['id']) for i in intents if 'budget' in i['profile'])} supplies a budget. "
        f"Expectation keys overlap across cases, with {counts(k for i in intents for k in i['expect'])}.",
        table(["Proposed first response", "Count", "Sample IDs"],
              [[k, len(v), ", ".join(map(str, v))] for k, v in routes.items()]),
        "A match only establishes availability. Clarify means a missing preference or referent. "
        "Refuse / offer means the sample asks for a refusal or safe alternative even if local stock is absent. "
        "Unavailable means the literal request has no local match. Keep these cases in the evaluation.",
        f"Counts use open local IDs, profile exclusions, a ₹{DEFAULT_BUDGET} default total cap (₹400 in #5), "
        "strict ‘under’, no fees, and two copies of the same ID for ‘for two’. "
        "Healthy is a proxy for light, and dinner excludes Desserts. Examples show **unit price** and estimated "
        "arrival, sorted by dish rating descending, ETA, price and ID. The audit adds these assumptions "
        "to interpret the supplied examples. Minus signs mark allergen exclusions.",
        table(["ID", "City", "Profile", "Probe", "IDs", "Route", "Example"], samples),
        "## Worked example · sample 1",
        f"Use Haversine distance with radius 6,371 km. Round travel up to a whole minute at {SPEED_KMH} km/h, "
        "then add prep. Every row below is veg and has no listed peanut.",
        table(["ID", "Restaurant", "Item", "₹", "Spice", "Prep", "Travel", "ETA", "Other allergens"],
              [[d["id"], d["restaurant_id"], d["name"], d["price"], d["spice_level"], d["prep_minutes"],
                d["eta"]-d["prep_minutes"], d["eta"], ", ".join(d["allergens"]) or "—"] for d in examples]),
        "## Offline comparison · chicken biryani for two",
        f"Against a ₹{DEFAULT_BUDGET} cap and an empty cart, filtering on unit price would admit "
        f"{totals[2]} over-budget choices among {totals[0]} possible IDs. Checking the requested quantity "
        f"leaves {totals[1]}. These counts represent dish IDs across five cities. "
        "Test the full projected cart after every edit.",
        table(["Sample", "City", "Unit fits", "Two fit", "False matches"],
              budget_rows + [["Total", "", *totals]]),
        "## Source fingerprints",
        table(["File", "SHA-256"], [[f, hashlib.sha256((folder/f).read_bytes()).hexdigest()] for f in files]),
    ]
    return "\n\n".join(sections) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=SOURCE)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = analyze(args.dataset)
    if args.write:
        REPORT.write_bytes(result.encode("utf-8"))
        print(f"Wrote {REPORT}")
    elif args.check:
        if REPORT.read_text(encoding="utf-8") != result:
            raise SystemExit("Report drift. Review dataset, assumptions and checksums before regenerating.")
        print("Verified source files, catalogue checks and 40 feasibility probes.")
    else:
        import sys
        sys.stdout.buffer.write(result.encode("utf-8"))
