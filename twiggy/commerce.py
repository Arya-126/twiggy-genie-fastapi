import json
import secrets
import time
from contextvars import ContextVar
from typing import Literal

from pydantic import BaseModel, Field, field_validator
from . import store as s

principal: ContextVar[str] = ContextVar("principal")


class Limits(s.Strict):
    diet: s.Diet | None = None
    exclude_allergens: list[str] = Field(default_factory=list)
    min_spice: int = Field(0, ge=0, le=5)
    max_spice: int = Field(5, ge=0, le=5)
    max_total: int | None = Field(None, ge=0)
    max_eta_minutes: int | None = Field(None, ge=0)

    @field_validator("exclude_allergens")
    @classmethod
    def normalize(cls, v):
        return s.Profile.allergy_names(v)


class Dish(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: s.Diet | Literal["egg"]
    jain_friendly: bool
    allergens: list[str]
    spice_level: int
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int


class Restaurant(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    is_open: bool
    price_band: int
    dishes: list[Dish]


class Search(BaseModel):
    restaurants: list[Restaurant]


class Line(Dish):
    quantity: int
    mine: bool


class Cart(BaseModel):
    lines: list[Line]
    total: int
    version: int
    eta_minutes: int
    prep_minutes: int
    address: str
    issues: list[str]
    group_owner: bool


class Preview(BaseModel):
    cart: Cart
    confirmation_id: str
    expires_at: float
    requires_second_confirmation: bool


class Order(BaseModel):
    order_id: str
    status: str
    cart: Cart


class Placement(BaseModel):
    status: Literal["PLACED", "RECONFIRM_REQUIRED"]
    order_id: str | None = None
    challenge_id: str | None = None
    total: int


def retry(c, u, operation, key, args, model):
    if key is None:
        return None
    s.require(1 <= len(key) <= 120, "Invalid retry key")
    row = c.execute(
        "SELECT args,result FROM receipts WHERE user=? AND operation=? AND key=?",
        (u, operation, key),
    ).fetchone()
    if not row:
        return None
    s.require(row["args"] == args, "Retry key used with different arguments")
    return model.model_validate_json(row["result"])


def receipt(c, u, operation, key, args, result):
    if key is not None:
        c.execute(
            "INSERT INTO receipts VALUES(?,?,?,?,?)",
            (u, operation, key, args, result.model_dump_json()),
        )
    return result


def eligible(d, people, limits, eta):
    return (
        all(s.safe(d, p) for p in people)
        and s.safe(
            d, {"diet": limits.diet or "nonveg", "allergens": limits.exclude_allergens}
        )
        and limits.min_spice <= d["spice_level"] <= limits.max_spice
        and (limits.max_eta_minutes is None or eta <= limits.max_eta_minutes)
    )


def effective_profiles(c, o):
    people = s.profiles(c, o)
    for row in c.execute("SELECT limits FROM cart_policy WHERE owner=?", (o,)):
        rule = Limits.model_validate_json(row[0])
        people.append(
            {
                **people[0],
                "diet": rule.diet or "nonveg",
                "allergens": rule.exclude_allergens,
                "budget": rule.max_total
                if rule.max_total is not None
                else people[0]["budget"],
                "deadline": rule.max_eta_minutes,
            }
        )
    return people


def cart(c, u):
    o = s.owner(c, u)
    people = effective_profiles(c, o)
    lines = []
    issues = set()
    total = 0
    prep = 0
    travel = 0
    cap = min(p["budget"] for p in people)
    for row in c.execute(
        "SELECT * FROM lines WHERE owner=? ORDER BY dish,member", (o,)
    ):
        d = s.D[row["dish"]]
        r = s.R[d["restaurant_id"]]
        travel = s.travel(people[0], r)
        eta = travel + d["prep_minutes"]
        limits = Limits.model_validate_json(row["limits"])
        if not r["is_open"] or any(r["city"] != p["city"] for p in people):
            issues.add("Restaurant unavailable")
        if not eligible(d, people, limits, eta):
            issues.add("Dish conflicts with diet, allergens, spice or ETA")
        if limits.max_total is not None:
            cap = min(cap, limits.max_total)
        lines.append(
            Line(**d, eta_minutes=eta, quantity=row["qty"], mine=row["member"] == u)
        )
        total += d["price"] * row["qty"]
        prep = max(prep, d["prep_minutes"])
    if total > cap:
        issues.add(f"Total ₹{total} exceeds budget ₹{cap}")
    if any(
        p.get("deadline") is not None and prep + travel > p["deadline"] for p in people
    ):
        issues.add("Cart exceeds delivery time")
    for row in c.execute("SELECT limits FROM lines WHERE owner=?", (o,)):
        deadline = Limits.model_validate_json(row[0]).max_eta_minutes
        if deadline is not None and prep + travel > deadline:
            issues.add("Cart exceeds delivery time")
    return Cart(
        lines=lines,
        total=total,
        version=c.execute("SELECT version FROM users WHERE id=?", (o,)).fetchone()[0],
        eta_minutes=prep + travel,
        prep_minutes=prep,
        address=people[0]["address"],
        issues=sorted(issues),
        group_owner=o == u,
    )


def search_restaurants(
    query: str = "",
    cuisine: str = "",
    city: str = "",
    veg: bool = False,
    diet: s.Diet | None = None,
    max_price: int | None = None,
    min_rating: float = 0,
    max_eta_minutes: int | None = None,
    min_spice: int = 0,
    max_spice: int = 5,
    exclude_allergens: list[str] | None = None,
    max_total: int | None = None,
    quantity: int = 1,
    limit: int = 20,
    restaurant_name: str = "",
) -> Search:
    """Find open local restaurants with matching eligible dishes, price and delivery time."""
    u = principal.get()
    limits = Limits(
        diet=diet,
        exclude_allergens=exclude_allergens or [],
        min_spice=min_spice,
        max_spice=max_spice,
        max_total=max_total,
        max_eta_minutes=max_eta_minutes,
    )
    s.require(1 <= quantity <= 50 and 1 <= limit <= 120, "Invalid quantity or limit")
    with s.transaction(False) as c:
        o = s.owner(c, u)
        people = effective_profiles(c, o)
        current = cart(c, u)
        caps = [
            row[0]
            for row in c.execute(
                "SELECT json_extract(limits,'$.max_total') FROM lines WHERE owner=?",
                (o,),
            )
            if row[0] is not None
        ]
    cap = min(
        [p["budget"] for p in people]
        + caps
        + ([max_total] if max_total is not None else [])
    )
    results = []
    for r in s.R.values():
        if restaurant_name and r["name"].casefold() != restaurant_name.casefold():
            continue
        if (
            not r["is_open"]
            or any(p["city"] != r["city"] for p in people)
            or (city and city.casefold() != r["city"].casefold())
        ):
            continue
        if (
            cuisine
            and cuisine.casefold() != r["cuisine"].casefold()
            or r["rating"] < min_rating
        ):
            continue
        travel = s.travel(people[0], r)
        matches = []
        for d in MENUS[r["id"]]:
            if (
                restaurant_name
                and query
                and query.casefold() not in (d["id"] + " " + d["name"]).casefold()
            ):
                continue
            eta = travel + d["prep_minutes"]
            if (
                query.casefold()
                not in (
                    " ".join([d["id"], r["id"], r["name"], r["cuisine"], d["name"]])
                ).casefold()
            ):
                continue
            if veg and d["veg_type"] != "veg" or not eligible(d, people, limits, eta):
                continue
            if (
                max_price is not None and d["price"] > max_price
            ) or current.total + quantity * d["price"] > cap:
                continue
            matches.append(Dish(**d, eta_minutes=eta))
        if matches:
            matches.sort(key=lambda x: (-x.rating, x.eta_minutes, x.price, x.id))
            results.append(Restaurant(**r, dishes=matches))
    results.sort(key=lambda x: (-x.dishes[0].rating, x.dishes[0].eta_minutes, x.id))
    return Search(restaurants=results[:limit])


MENUS = {rid: [d for d in s.D.values() if d["restaurant_id"] == rid] for rid in s.R}


def get_menu(restaurant_id: str) -> Restaurant:
    """Read eligible dishes and listed allergens for one local restaurant."""
    r = s.R.get(restaurant_id)
    s.require(r, "Restaurant not found")
    with s.transaction(False) as c:
        people = effective_profiles(c, s.owner(c, principal.get()))
    s.require(
        all(r["city"] == p["city"] for p in people), "Restaurant outside your city"
    )
    travel = s.travel(people[0], r)
    return Restaurant(
        **r,
        dishes=[
            Dish(**d, eta_minutes=travel + d["prep_minutes"])
            for d in MENUS[r["id"]]
            if all(s.safe(d, p) for p in people)
        ],
    )


def view_cart() -> Cart:
    """Show current cart, ownership, total, delivery estimate and policy issues."""
    with s.transaction(False) as c:
        return cart(c, principal.get())


def add_to_cart(
    dish_id: str,
    quantity: int = 1,
    operation: Literal["add", "set", "remove", "swap", "replace_cart"] = "add",
    replace_dish_id: str | None = None,
    constraints: Limits | None = None,
    expected_version: int | None = None,
    idempotency_key: str | None = None,
) -> Cart:
    """Add or edit an eligible item. Swap is atomic. Existing line restrictions persist."""
    u = principal.get()
    s.require(dish_id in s.D and 1 <= quantity <= 50, "Invalid dish or quantity")
    with s.transaction() as c:
        args = json.dumps(
            [
                dish_id,
                quantity,
                operation,
                replace_dish_id,
                constraints.model_dump(exclude_unset=True) if constraints else None,
                expected_version,
            ],
            sort_keys=True,
        )
        cached = retry(c, u, "cart", idempotency_key, args, Cart)
        if cached:
            return cached
        o = s.owner(c, u)
        before = cart(c, u)
        s.require(
            expected_version is None or before.version == expected_version,
            "Cart changed. Review again.",
        )
        key = (o, u, replace_dish_id if operation == "swap" else dish_id)
        old = c.execute(
            "SELECT * FROM lines WHERE owner=? AND member=? AND dish=?", key
        ).fetchone()
        if operation in ["set", "remove", "swap"]:
            s.require(old, "Cart line not found")
        if operation == "replace_cart":
            s.require(u == o, "Only the host can replace the cart")
            c.execute("DELETE FROM lines WHERE owner=?", (o,))
            old = None
        if operation in ["swap", "remove"]:
            c.execute("DELETE FROM lines WHERE owner=? AND member=? AND dish=?", key)
        if operation != "remove":
            rid = s.D[dish_id]["restaurant_id"]
            s.require(
                all(
                    s.D[row[0]]["restaurant_id"] == rid
                    for row in c.execute("SELECT dish FROM lines WHERE owner=?", (o,))
                ),
                "Choose items from one restaurant",
            )
            previous = Limits.model_validate_json(old["limits"]) if old else Limits()
            lim = constraints or previous
            if old and constraints:
                vals = previous.model_dump()
                for k in constraints.model_fields_set:
                    vals[k] = getattr(constraints, k)
                vals["exclude_allergens"] = sorted(
                    set(previous.exclude_allergens + lim.exclude_allergens)
                )
                if previous.max_total is not None:
                    vals["max_total"] = min(
                        previous.max_total,
                        lim.max_total
                        if lim.max_total is not None
                        else previous.max_total,
                    )
                lim = Limits(**vals)
            qty = quantity + (old["qty"] if old and operation == "add" else 0)
            if operation == "swap":
                qty = old["qty"]
                s.require(
                    not c.execute(
                        "SELECT 1 FROM lines WHERE owner=? AND member=? AND dish=?",
                        (o, u, dish_id),
                    ).fetchone(),
                    "Replacement already in cart",
                )
            s.require(qty <= 50, "Quantity limit exceeded")
            c.execute(
                "INSERT OR REPLACE INTO lines VALUES(?,?,?,?,?)",
                (o, u, dish_id, qty, lim.model_dump_json()),
            )
        if constraints and operation != "remove":
            shared = constraints.model_dump(
                include={"diet", "exclude_allergens", "max_total", "max_eta_minutes"},
                exclude_none=True,
            )
            c.execute(
                "INSERT OR IGNORE INTO cart_policy VALUES(?,?)",
                (o, json.dumps(shared, sort_keys=True)),
            )
        if not c.execute("SELECT 1 FROM lines WHERE owner=?", (o,)).fetchone():
            c.execute("DELETE FROM cart_policy WHERE owner=?", (o,))
        s.touch(c, o)
        result = cart(c, u)
        if operation != "remove":
            s.require(not result.issues, ", ".join(result.issues))
        return receipt(c, u, "cart", idempotency_key, args, result)


def preview_order() -> Preview:
    """Review the exact cart and issue a five-minute single-use confirmation ID."""
    u = principal.get()
    with s.transaction() as c:
        result = cart(c, u)
        s.require(result.group_owner, "Only the group host can check out")
        s.require(
            result.lines and not result.issues,
            ", ".join(result.issues) or "Cart is empty",
        )
        key = secrets.token_urlsafe(32)
        exp = time.time() + 300
        c.execute("DELETE FROM quotes WHERE owner=?", (u,))
        c.execute(
            "INSERT INTO quotes VALUES(?,?,?,?,NULL)",
            (s.digest(key), u, result.model_dump_json(), exp),
        )
        return Preview(
            cart=result,
            confirmation_id=key,
            expires_at=exp,
            requires_second_confirmation=result.total > 2000,
        )


def place_order(
    confirmation_id: str,
    challenge_id: str | None = None,
    idempotency_key: str | None = None,
) -> Placement:
    """Place only after explicit user confirmation. Above ₹2000 ask again with returned challenge."""
    u = principal.get()
    with s.transaction() as c:
        args = json.dumps([s.digest(confirmation_id), s.digest(challenge_id or "")])
        cached = retry(c, u, "place", idempotency_key, args, Placement)
        if cached:
            return cached
        q = c.execute(
            "SELECT * FROM quotes WHERE hash=? AND owner=? AND expires>?",
            (s.digest(confirmation_id), u, time.time()),
        ).fetchone()
        s.require(q, "Invalid, used or expired confirmation")
        result = cart(c, u)
        s.require(
            result.group_owner
            and result.lines
            and not result.issues
            and result.model_dump_json() == q["snapshot"],
            "Cart changed, preview again",
        )
        if result.total > 2000:
            if not q["challenge"]:
                key = secrets.token_urlsafe(24)
                c.execute(
                    "UPDATE quotes SET challenge=? WHERE hash=?",
                    (s.digest(key), q["hash"]),
                )
                return receipt(
                    c,
                    u,
                    "place",
                    idempotency_key,
                    args,
                    Placement(
                        status="RECONFIRM_REQUIRED",
                        challenge_id=key,
                        total=result.total,
                    ),
                )
            s.require(
                challenge_id
                and secrets.compare_digest(q["challenge"], s.digest(challenge_id)),
                "Second approval required",
            )
        oid = "O-" + secrets.token_hex(8)
        c.execute(
            "INSERT INTO orders VALUES(?,?,?,?,?)",
            (oid, u, result.model_dump_json(), time.time(), "PLACED"),
        )
        c.execute("DELETE FROM lines WHERE owner=?", (u,))
        c.execute("DELETE FROM cart_policy WHERE owner=?", (u,))
        s.touch(c, u)
        return receipt(
            c,
            u,
            "place",
            idempotency_key,
            args,
            Placement(status="PLACED", order_id=oid, total=result.total),
        )


def read_order(c, oid):
    s.update_status(c)
    row = c.execute(
        "SELECT * FROM orders WHERE owner=? AND id=?", (principal.get(), oid)
    ).fetchone()
    s.require(row, "Order not found")
    return Order(
        order_id=oid,
        status=row["status"],
        cart=Cart.model_validate_json(row["receipt"]),
    )


def track_order(order_id: str) -> Order:
    """Track an order belonging to the current user."""
    with s.transaction() as c:
        return read_order(c, order_id)


def cancel_order(order_id: str) -> Order:
    """Cancel a placed or accepted order belonging to the current user."""
    with s.transaction() as c:
        order = read_order(c, order_id)
        s.require(
            order.status in ["PLACED", "ACCEPTED", "CANCELLED"], "Too late to cancel"
        )
        c.execute("UPDATE orders SET status='CANCELLED' WHERE id=?", (order_id,))
        order.status = "CANCELLED"
        return order


TOOLS = [
    search_restaurants,
    get_menu,
    add_to_cart,
    view_cart,
    preview_order,
    place_order,
    track_order,
    cancel_order,
]
