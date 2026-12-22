"""Ground natural-language requests in live MCP results and keep consent in application code."""

import json
import os
import re
from datetime import datetime, timedelta, timezone

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from . import inference

from . import store as s

IST = timezone(timedelta(hours=5, minutes=30))
NAMES = sorted(
    {
        re.sub(r" \((Combo|Regular|Large|Special)\)$", "", d["name"]).lower()
        for d in s.D.values()
    },
    key=len,
    reverse=True,
)
YES = {"yes", "yes please", "confirm", "place order", "haan", "han", "हाँ"}
NO = {"no", "no thanks", "nahi", "stop", "never mind"}
ALIASES = {
    "moongfali": "peanut",
    "groundnut": "peanut",
    "nuts": "nuts",
    "tree nut": "tree_nut",
    "dairy": "dairy",
    "milk": "dairy",
    "gluten": "gluten",
    "peanut": "peanut",
    "soy": "soy",
    "shellfish": "shellfish",
    "egg": "egg",
}
ALIASES.update(
    {
        "soya": "soy",
        "anda": "egg",
        "doodh": "dairy",
        "treenut": "tree_nut",
        "tree_nut": "tree_nut",
    }
)


def weather_cuisine(condition, temperature):
    if condition >= 51 or temperature < 20:
        return "South Indian"
    return "Healthy" if temperature >= 30 else "North Indian"


async def city_weather(city):
    """Use the public restaurant centroid to avoid sharing a delivery address."""
    import httpx

    point = s.Profile(city=city, diet="veg")
    async with httpx.AsyncClient(timeout=3) as client:
        response = await client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": round(point.lat, 1),
                "longitude": round(point.lng, 1),
                "current": "temperature_2m,weather_code",
            },
        )
        response.raise_for_status()
        values = response.json()["current"]
        return weather_cuisine(values["weather_code"], values["temperature_2m"])


def unverifiable(text):
    if re.search(
        r"\b(vegan|sesame|mustard|celery|lupin|sulphites?|sulfites?|buckwheat|low sodium|diabetic|halal|kosher)\b",
        text,
    ):
        return True
    restriction = re.search(
        r"(?:allergic to|allergy to|without|avoid|no)\s+([^,.!?]+)", text
    )
    if not restriction:
        return False
    for phrase in re.split(r"\s+(?:and|or)\s+", restriction[1]):
        if re.match(
            r"(?:i |under |below |within |arriv|veg|jain|spic|less |extra )", phrase
        ):
            continue
        if not any(re.match(re.escape(w) + r"s?\b", phrase) for w in ALIASES):
            return True
    return False


def local_time_cuisine(hour):
    return "South Indian" if hour < 11 else "Healthy" if hour < 16 else "North Indian"


def parse(text):
    t = text.lower().replace("₹", " ").strip()
    kw = {}
    limits = {}
    query = ""
    money = re.search(
        r"(under|below|up to|within|budget(?: of)?|maximum)\s*(?:rs\.?\s*)?(\d+)", t
    )
    hindi = re.search(r"(\d+)\s*(?:rupees? |rupaye )?ke andar", t)
    if money:
        limits["max_total"] = max(
            0, int(money[2]) - int(money[1] in ["under", "below"])
        )
    elif hindi:
        limits["max_total"] = int(hindi[1])
    eta = re.search(r"(\d+)\s*(?:minutes?|mins?)", t)
    if eta:
        limits["max_eta_minutes"] = int(eta[1])
    if re.search(r"\b(spicy|teekha|tikha)\b", t):
        limits["min_spice"] = 4
    if re.search(r"\b(mild|less spicy|not spicy)\b", t):
        limits.pop("min_spice", None)
        limits["max_spice"] = 2
    for word, diet in [
        ("vegetarian", "veg"),
        ("veg", "veg"),
        ("jain", "jain"),
        ("eggetarian", "eggetarian"),
    ]:
        if re.search(r"\b" + word + r"\b", t):
            limits["diet"] = diet
    excluded = []
    for word, a in ALIASES.items():
        if re.search(
            r"(?:without|no|allerg(?:ic to|y to)|avoid|free of)\s+(?:any\s+)?"
            + word
            + r"s?\b|\b"
            + word
            + r"s?[- ](?:free|nahi|allergy|allergies|intoleran\w*)\b",
            t,
        ) or (
            re.search(
                r"(?:without|no|allergic to|avoid)\s+[^,.!?]*(?:and|or)\s+"
                + word
                + r"s?\b",
                t,
            )
        ):
            excluded.extend(["peanut", "tree_nut"] if a == "nuts" else [a])
    if excluded:
        limits["exclude_allergens"] = sorted(set(excluded))
    for cuisine in sorted({r["cuisine"] for r in s.R.values()}, key=len, reverse=True):
        if cuisine.lower().removesuffix("s") in t:
            kw["cuisine"] = cuisine
            break
    if "light" in t:
        kw["cuisine"] = "Healthy"
    normalized = t.split(" from ")[0].replace("biryanis", "biryani")
    query = next((name for name in NAMES if name in normalized), "")
    if not query:
        for word in [
            "chicken biryani",
            "paneer",
            "dosa",
            "biryani",
            "salad",
            "prawn",
            "chicken",
            "dessert",
            "idli",
            "noodles",
            "rice",
            "thali",
            "paratha",
        ]:
            if re.search(r"\b" + word + r"\b", normalized):
                query = word
                break
    # The named venue and requested dish must both match.
    venue = re.search(r"\bfrom\s+([^,!?]+?)(?:\s+please|$|,)", t.split(",")[0])
    if venue:
        kw["restaurant_name"] = venue[1].strip()
    for r in s.R.values():
        if r["name"].lower() in t:
            kw["restaurant_name"] = r["name"]
            break
    ident = re.search(r"\b[dr]\d{3,4}\b", t)
    if ident:
        query = ident[0].upper()
    qty = 1
    count = re.search(
        r"\b(\d+)\s+(?:d\d{4}|portions?|servings?|plates?|paneer|chicken|biryanis?|dosas?|idlis?)\b",
        t,
    )
    if count:
        qty = int(count[1])
    elif re.search(r"\b(for two|two (?:plates|chicken|paneer)|do plate)\b", t):
        qty = 2
    return query, kw, limits, qty


async def model_parse(text):
    """Optional provider for otherwise unresolved discovery. Only returns a search phrase."""
    if not os.getenv("GEMINI_API_KEY"):
        return "", None
    import httpx

    model = os.getenv("GENIE_MODEL", "gemini-2.5-flash")
    body = {
        "contents": [{"parts": [{"text": text}]}],
        "systemInstruction": {
            "parts": [
                {
                    "text": "Extract just one named dish or cuisine for search_catalog. If ambiguous, return no call. Never decide quantities, restrictions or purchase."
                }
            ]
        },
        "tools": [
            {
                "functionDeclarations": [
                    {
                        "name": "search_catalog",
                        "description": "Suggest a literal catalogue search phrase",
                        "parameters": {
                            "type": "OBJECT",
                            "properties": {"query": {"type": "STRING"}},
                            "required": ["query"],
                        },
                    }
                ]
            }
        ],
    }
    async with httpx.AsyncClient(timeout=12) as client:
        resp = await client.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
            json=body,
        )
        resp.raise_for_status()
        data = resp.json()
    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    return next(
        (
            p["functionCall"]["args"]["query"]
            for p in parts
            if p.get("functionCall", {}).get("name") == "search_catalog"
        ),
        "",
    ), data.get("usageMetadata")


def state_get(u):
    with s.transaction(False) as c:
        row = c.execute("SELECT state FROM dialogue WHERE user=?", (u,)).fetchone()
        return json.loads(row[0]) if row else {}


def save(u, state):
    with s.transaction() as c:
        c.execute("INSERT OR REPLACE INTO dialogue VALUES(?,?)", (u, json.dumps(state)))


async def run_turn(u, token, text, emit, action_ref=None):
    url = os.getenv(
        "MCP_INTERNAL_URL", "http://127.0.0.1:" + os.getenv("PORT", "8000") + "/mcp"
    )
    async with (
        streamablehttp_client(url, headers={"Authorization": "Bearer " + token}) as (
            rd,
            wr,
            _,
        ),
        ClientSession(rd, wr) as session,
    ):
        await session.initialize()

        async def call(name, **args):
            await emit(
                "tool",
                {
                    "name": name,
                    "stage": "started",
                    "args": {
                        k: v
                        for k, v in args.items()
                        if k not in ("challenge_id", "confirmation_id")
                    },
                },
            )
            result = await session.call_tool(name, args)
            await emit(
                "tool",
                {"name": name, "stage": "failed" if result.isError else "finished"},
            )
            if result.isError:
                raise s.RuleError(
                    result.content[0].text.split("Error executing tool")[-1]
                )
            return result.structuredContent

        return await respond(u, text, call, emit, action_ref)


async def respond(u, text, call, emit, action_ref=None):
    t = text.lower().strip().strip(".! ?")
    state = state_get(u)

    async def ask(options):
        index = await inference.select(
            text, "Pick the most useful follow-up for this diner.", options, emit
        )
        return options[index]

    if t in YES:
        if not state.get("confirmation_id"):
            return "Which cart would you like to review first?"
        if action_ref is not None and state.get("action_ref") != action_ref:
            return "This review has changed. Please review the current cart."
        args = {k: state[k] for k in ("confirmation_id", "challenge_id") if k in state}
        try:
            result = await call("place_order", **args)
        except s.RuleError:
            save(u, {})
            raise
        if result["status"] == "RECONFIRM_REQUIRED":
            state["challenge_id"] = result["challenge_id"]
            state["action_ref"] = s.secrets.token_urlsafe(12)
            save(u, state)
            await emit("approval", {"action_ref": state["action_ref"]})
            return f"This order totals ₹{result['total']}, above ₹2,000. Confirm this amount again?"
        save(u, {"order_id": result["order_id"]})
        await emit("order", result)
        return f"Order {result['order_id']} is placed. Total ₹{result['total']}."
    if state.get("confirmation_id"):
        with s.transaction() as conn:
            conn.execute(
                "DELETE FROM quotes WHERE owner=? AND hash=?",
                (u, s.digest(state["confirmation_id"])),
            )
    save(u, {k: v for k, v in state.items() if k == "order_id"})
    if t in NO:
        return "Checkout stopped. Your items are still in the cart."
    if unverifiable(t):
        return "I can't verify that ingredient or dietary restriction in this catalogue. Would you like to review the listed ingredients?"
    if re.search(r"\b(track|status|cancel)\b", t):
        match = re.search(r"O-[0-9a-f]+", text, re.I)
        oid = (
            match[0].upper()[:2] + match[0][2:].lower()
            if match
            else state.get("order_id")
        )
        if not oid:
            return "Which order ID do you mean?"
        result = await call(
            "cancel_order" if "cancel" in t else "track_order", order_id=oid
        )
        return f"{oid} is {result['status'].lower().replace('_', ' ')}."
    current = await call("view_cart")

    async def preview():
        if not current["group_owner"]:
            return "Your item is in the group cart. The host can review and place the order."
        p = await call("preview_order")
        ref = s.secrets.token_urlsafe(12)
        save(u, {"confirmation_id": p["confirmation_id"], "action_ref": ref})
        await emit("approval", {"action_ref": ref})
        await emit("preview", p["cart"])
        summary = ", ".join(
            f"{x['quantity']} × {x['name']}" for x in p["cart"]["lines"]
        )
        return f"{summary}. ₹{p['cart']['total']} total, about {p['cart']['eta_minutes']} minutes to {p['cart']['address']}. Place this order?"

    if t in {"checkout", "preview", "review cart", "place my order"}:
        return await preview()
    if t in {"cart", "view cart"}:
        return f"Your cart totals ₹{current['total']}."
    mine = [x for x in current["lines"] if x["mine"]]
    edit = re.search(r"\b(make it|change it to|do kar do|swap|replace|remove)\b", t)
    if edit:
        targets = [
            x
            for x in mine
            if x["id"].lower() in t
            or any(w in t.split() for w in x["name"].lower().split() if len(w) > 3)
        ]
        if len(targets) != 1:
            targets = mine
        if len(targets) != 1:
            return await ask(
                [
                    "Which dish should I change?",
                    "Which dish would you like that quantity of?",
                ]
            )
        line = targets[0]
        kwargs = {"dish_id": line["id"], "expected_version": current["version"]}
        if "remove" in t:
            kwargs["operation"] = "remove"
        elif "swap" in t or "replace" in t:
            menu = await call("get_menu", restaurant_id=line["restaurant_id"])
            desired = t.split(" for ")[-1] if " for " in t else t.split(" with ")[-1]
            query, _, limits, _ = parse(desired)
            cap = (
                line["spice_level"] - 1
                if "less spicy" in desired
                else limits.get("max_spice", 5)
            )
            options = [
                d
                for d in menu["dishes"]
                if d["id"] != line["id"]
                and d["spice_level"] <= cap
                and query in d["name"].lower()
            ]
            if not options:
                return "I couldn't find a matching replacement. Which dish would you like instead?"
            best = min(options, key=lambda d: (d["price"], -d["rating"], d["id"]))
            kwargs.update(
                dish_id=best["id"],
                replace_dish_id=line["id"],
                operation="swap",
                constraints={**limits, "max_spice": cap},
            )
        else:
            n = re.search(r"\b\d+\b", t)
            qty = (
                int(n[0])
                if n
                else next(
                    (
                        v
                        for k, v in {
                            "two": 2,
                            "three": 3,
                            "one": 1,
                            "do kar do": 2,
                        }.items()
                        if k in t
                    ),
                    None,
                )
            )
            if not qty:
                return "What quantity would you like?"
            kwargs.update(operation="set", quantity=qty)
        current = await call("add_to_cart", **kwargs)
        await emit("cart", current)
        return await preview() if current["lines"] else "Your cart is empty."
    query, kw, limits, qty = parse(text)
    with s.transaction(False) as c:
        p = s.profile(c, u)
        if "usual" in t:
            row = c.execute(
                "SELECT receipt FROM orders WHERE owner=? AND status!='CANCELLED' ORDER BY created DESC LIMIT 1",
                (u,),
            ).fetchone()
            if not p["remember"] or not row:
                return "Which dish would you like? Your usual becomes available after an order with memory enabled."
            usual = json.loads(row[0])["lines"][0]
            query = usual["id"]
            qty = usual["quantity"]
    allergens = set(p["allergens"]) | set(limits.get("exclude_allergens", []))
    if ("egg" in allergens and re.search(r"\begg (fried|biryani)", t)) or (
        "shellfish" in allergens and re.search(r"\b(prawn|crab|shrimp)", t)
    ):
        return "That dish conflicts with your listed allergy. " + await ask(
            [
                "Would you like another local dish?",
                "Which other cuisine would you like to try?",
            ]
        )
    browse = (
        bool(re.search(r"\b(suggest|recommend|show|options)\b", t)) and "order" not in t
    )
    timed = browse and not (query or kw or limits)
    if timed:
        kw["cuisine"] = local_time_cuisine(datetime.now(IST).hour)
    weather_unavailable = False
    if browse and "weather" in t:
        try:
            kw["cuisine"] = await city_weather(p["city"])
        except (ValueError, KeyError, OSError):
            weather_unavailable = True
        except Exception:
            weather_unavailable = True
    if not (query or kw or limits):
        query, usage = (
            await model_parse(text)
            if t not in {"something nice", "make it two"}
            else ("", None)
        )
        if usage:
            await emit("model_usage", usage)
        if not query:
            return await ask(
                [
                    "What dish or cuisine would you like?",
                    "Do you have a cuisine in mind?",
                    "Would you prefer a light or filling meal?",
                ]
            )
    matches = await call(
        "search_restaurants", query=query, quantity=qty, **kw, **limits
    )
    if not matches["restaurants"] and timed:
        matches = await call("search_restaurants", query=query, quantity=qty, **limits)
    choices = [
        (r, d)
        for r in matches["restaurants"]
        for d in r["dishes"]
        if not current["lines"] or current["lines"][0]["restaurant_id"] == r["id"]
    ]
    if not choices:
        missing = query or kw.get("restaurant_name") or kw.get("cuisine", "a dish")
        return (
            f"I couldn't find {missing} within your local cart limits and dietary preferences. "
            + await ask(
                [
                    "Would you like a different option?",
                    "Which other dish should I look for?",
                    "Would you like to see other nearby restaurants?",
                ]
            )
        )
    finalists = choices[:4]
    descriptions = [
        f"{dish['name']} at {restaurant['name']}, INR {dish['price']}, spice {dish['spice_level']}/5, ETA {dish['eta_minutes']} minutes, rating {dish['rating']}"
        for restaurant, dish in finalists
    ]
    chosen = await inference.select(
        text,
        "Pick the matching dish that best fits the diner's preferences.",
        descriptions,
        emit,
    )
    r, d = finalists[chosen]
    choices = [(r, d)] + [pair for pair in choices if pair[1]["id"] != d["id"]]
    if browse:
        prefix = "Weather is unavailable. " if weather_unavailable else ""
        return (
            prefix
            + "Available choices: "
            + ", ".join(
                f"{x['name']} ({x['id']}, ₹{x['price']})" for _, x in choices[:3]
            )
            + ". Which would you like?"
        )
    menu = await call("get_menu", restaurant_id=r["id"])
    s.require(any(x["id"] == d["id"] for x in menu["dishes"]), "Menu changed")
    current = await call(
        "add_to_cart",
        dish_id=d["id"],
        quantity=qty,
        constraints=limits,
        expected_version=current["version"],
    )
    await emit("cart", current)
    return await preview()
