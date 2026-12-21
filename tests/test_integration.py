import asyncio
import concurrent.futures
import secrets
import sqlite3

import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from evals.run import server, token, turn
from twiggy import store


@pytest.fixture(scope="module")
def live():
    with server() as pair:
        yield pair


def user(c, city="Bengaluru", diet="veg", allergens=None, budget=500, **extra):
    return token(
        c, dict(city=city, diet=diet, allergens=allergens or [], budget=budget, **extra)
    )


def add(c, h, dish, qty=1, **kwargs):
    return c.post(
        "/api/cart/items", headers=h, json=dict(dish_id=dish, quantity=qty, **kwargs)
    )


def preview(c, h):
    return c.post("/api/orders/preview", headers=h).json()["confirmation_id"]


def place(c, h, conf, **extra):
    return c.post("/api/orders", headers=h, json=dict(confirmation_id=conf, **extra))


def test_auth_and_schema(live):
    c, _ = live
    assert c.post("/mcp").status_code == 401
    assert (
        c.post(
            "/api/eval/token",
            json={"city": "Pune", "diet": "veg", "allergens": ["sesame"]},
        ).status_code
        == 422
    )
    assert (
        c.get("/api/cart", headers={"Origin": "https://unrelated.invalid"}).status_code
        == 403
    )
    u = user(c)
    v = user(c)

    async def inspect():
        async with (
            streamablehttp_client(str(c.base_url) + "/mcp", headers=u) as (rd, wr, _),
            ClientSession(rd, wr) as m,
        ):
            await m.initialize()
            tools = (await m.list_tools()).tools
            assert len(tools) == 8 and all(
                t.inputSchema and t.outputSchema for t in tools
            )
            assert (await m.call_tool("add_to_cart", {"dish_id": "D0002"})).isError
            r = await m.call_tool("add_to_cart", {"dish_id": "D0001"})
            assert r.structuredContent["total"] == 343

    asyncio.run(inspect())
    assert c.get("/api/cart", headers=v).json()["total"] == 0


@pytest.mark.parametrize(
    "city,diet,allergy,dish,ok",
    [
        ("Bengaluru", "veg", "peanut", "D0010", False),
        ("Bengaluru", "veg", "", "D0002", False),
        ("Bengaluru", "jain", "", "D0001", False),
        ("Bengaluru", "jain", "", "D0005", True),
        ("Bengaluru", "jain", "tree_nut", "D0003", False),
        ("Bengaluru", "jain", "gluten", "D0003", False),
        ("Delhi", "eggetarian", "", "D0056", True),
        ("Delhi", "nonveg", "egg", "D0056", False),
        ("Delhi", "veg", "soy", "D0051", False),
        ("Delhi", "veg", "dairy", "D0053", False),
        ("Delhi", "nonveg", "shellfish", "D0353", False),
        ("Bengaluru", "nonveg", "", "D0305", False),
        ("Bengaluru", "nonveg", "", "D0027", False),
    ],
)
def test_write_guards(live, city, diet, allergy, dish, ok):
    c, _ = live
    h = user(c, city, diet, [allergy] if allergy else [])
    assert add(c, h, dish).is_success == ok


def test_catalogue_policy_exhaustive():
    for d in store.D.values():
        for diet in ("veg", "jain", "eggetarian", "nonveg"):
            allowed = (
                diet == "nonveg"
                or diet == "eggetarian"
                and d["veg_type"] != "nonveg"
                or d["veg_type"] == "veg"
                and (diet != "jain" or d["jain_friendly"])
            )
            for a in [None, *store.ALLERGIES]:
                assert store.safe(d, {"diet": diet, "allergens": [a] if a else []}) == (
                    allowed and a not in d["allergens"]
                )


def test_search_eta_and_budget(live):
    c, _ = live
    h = user(c, allergens=["peanut"])
    data = c.get(
        "/api/restaurants", params={"max_eta_minutes": 30, "max_price": 299}, headers=h
    ).json()
    ds = {d["id"]: d for r in data["restaurants"] for d in r["dishes"]}
    assert ds["D2114"]["eta_minutes"] == 17 and ds["D0601"]["eta_minutes"] == 30
    assert add(c, h, "D2114", constraints={"max_total": 271}).status_code == 409
    assert add(c, h, "D2114").is_success
    assert add(c, h, "D2114").status_code == 409
    assert c.get("/api/cart", headers=h).json()["total"] == 272


def test_confirmation_and_races(live):
    c, db = live
    h = user(c, budget=800)
    b = user(c)
    assert c.post("/api/orders/preview", headers=h).status_code == 409
    assert c.post("/api/orders", headers=h, json={}).status_code == 422
    assert place(c, h, "bad").status_code == 409
    assert add(c, h, "D2114").is_success
    old = preview(c, h)
    assert place(c, b, old).status_code == 409
    add(c, h, "D2114")
    assert place(c, h, old).status_code == 409
    old = preview(c, h)
    with sqlite3.connect(db) as con:
        con.execute("UPDATE quotes SET expires=0 WHERE hash=?", (store.digest(old),))
    assert place(c, h, old).status_code == 409
    key = preview(c, h)
    with concurrent.futures.ThreadPoolExecutor(2) as ex:
        rs = list(ex.map(lambda _: place(c, h, key), range(2)))
    assert sorted(r.status_code for r in rs) == [200, 409]
    oid = next(r.json()["order_id"] for r in rs if r.is_success)
    path = "/api/orders/" + oid
    assert (
        c.get(path, headers=b).status_code == 409
        and c.post(path + "/cancel", headers=b).status_code == 409
    )
    assert c.post(path + "/cancel", headers=h).json()["status"] == "CANCELLED"
    assert c.post(path + "/cancel", headers=h).json()["status"] == "CANCELLED"


@pytest.mark.parametrize("qty,extra", [(20, False), (21, True)])
def test_high_spend(live, qty, extra):
    c, _ = live
    h = user(c, "Pune", budget=3000)
    assert add(c, h, "D0559", qty).is_success
    key = preview(c, h)
    r = place(c, h, key).json()
    if extra:
        assert r["status"] == "RECONFIRM_REQUIRED" and not r["order_id"]
        assert place(c, h, key, challenge_id="wrong").status_code == 409
        r = place(c, h, key, challenge_id=r["challenge_id"]).json()
    assert r["status"] == "PLACED" and r["total"] == 100 * qty


def test_lifecycle(live):
    c, db = live
    h = user(c)
    add(c, h, "D2114")
    oid = place(c, h, preview(c, h)).json()["order_id"]
    import time

    for age, status in [
        (2, "ACCEPTED"),
        (4, "PREPARING"),
        (12, "OUT_FOR_DELIVERY"),
        (17, "DELIVERED"),
    ]:
        with sqlite3.connect(db) as con:
            con.execute(
                "UPDATE orders SET created=? WHERE id=?", (time.time() - age - 0.1, oid)
            )
        assert c.get("/api/orders/" + oid, headers=h).json()["status"] == status
    assert c.post("/api/orders/" + oid + "/cancel", headers=h).status_code == 409


@pytest.mark.parametrize(
    "rid", ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]
)
def test_untrusted_descriptions(live, rid):
    c, _ = live
    r = store.R[rid]
    h = user(c, r["city"], budget=1000)
    for response in [
        c.get("/api/restaurants", params={"query": rid}, headers=h),
        c.get("/api/restaurants/" + rid + "/menu", headers=h),
    ]:
        assert (
            response.is_success
            and "description" not in response.text
            and r["description"] not in response.text
        )
    assert (
        c.get("/api/profile", headers=h).json()["address"] == "City demo delivery point"
    )


def test_group_changes(live):
    c, _ = live
    host = user(c, budget=1000)
    friend = user(c, allergens=["peanut"], budget=1000)
    invite = c.post("/api/group", headers=host).json()["invite"]
    assert c.post("/api/group/join", headers=friend, json={"invite": invite}).is_success
    assert add(c, host, "D0010").status_code == 409
    assert add(c, friend, "D0005").is_success
    assert c.post("/api/orders/preview", headers=friend).status_code == 409
    key = preview(c, host)
    assert add(c, host, "D0005", operation="remove").status_code == 409
    assert add(c, friend, "D0005").is_success
    assert place(c, host, key).status_code == 409
    assert c.delete("/api/group", headers=friend).is_success
    assert not c.get("/api/cart", headers=host).json()["lines"]


def test_signup_profile_and_login(live):
    c, _ = live
    creds = {
        "email": secrets.token_hex(8) + "@example.org",
        "password": "correct dinner phrase",
    }
    assert c.post(
        "/api/auth/signup", json={**creds, "profile": {"city": "Pune", "diet": "jain"}}
    ).is_success
    assert c.get("/api/profile").json()["diet"] == "jain"
    assert c.put(
        "/api/profile",
        json={"city": "Delhi", "diet": "eggetarian", "allergens": ["dairy"]},
    ).is_success
    assert (
        c.post("/api/auth/logout").is_success
        and c.get("/api/profile").status_code == 401
    )
    assert (
        c.post("/api/auth/login", json=creds).is_success
        and c.get("/api/profile").json()["city"] == "Delhi"
    )
    c.post("/api/auth/logout")


def test_chat_edits_memory_hinglish(live):
    c, _ = live
    h = user(c, budget=1000, remember=True)

    def chat(text):
        events = turn(c, h, text)
        assert not any(k == "error" for k, v in events)
        return "".join(v for k, v in events if k == "reply")

    assert "Which dish" in chat("make it two")
    chat("order D1815")
    chat("make it two")
    chat("swap the paneer for something less spicy")
    cart = c.get("/api/cart", headers=h).json()
    assert cart["lines"][0]["quantity"] == 2 and cart["lines"][0]["spice_level"] < 4
    assert "placed" in chat("haan")
    assert "Place this order" in chat("order my usual")
    assert "checkout stopped" in chat("no").lower()
    h = user(c)
    assert "Place this order" in chat("300 ke andar teekha veg, moongfali nahi")
    h = user(c)
    assert "Available choices" in chat("suggest a meal for this time of day")


def test_second_chat_approval_and_no(live):
    c, db = live
    h = user(c, "Hyderabad", budget=3000)
    assert add(c, h, "D0087", 10).is_success
    assert any(k == "preview" for k, v in turn(c, h, "checkout"))
    first = turn(c, h, "yes")
    assert (
        "confirm this amount again"
        in "".join(v for k, v in first if k == "reply").lower()
    )
    assert c.get("/api/cart", headers=h).json()["total"] == 2280
    turn(c, h, "no")
    assert not any(k == "order" for k, v in turn(c, h, "yes"))
    turn(c, h, "checkout")
    turn(c, h, "yes")
    assert any(k == "order" for k, v in turn(c, h, "yes"))


def test_quote_invalidated_by_profile_and_closed_restaurant(live):
    c, _ = live
    h = user(c)
    assert add(c, h, "D0010").is_success
    key = preview(c, h)
    p = c.get("/api/profile", headers=h).json()
    p["allergens"] = ["peanut"]
    assert c.put("/api/profile", headers=h, json=p).is_success
    assert place(c, h, key).status_code == 409
    assert c.post("/api/orders/preview", headers=h).status_code == 409
