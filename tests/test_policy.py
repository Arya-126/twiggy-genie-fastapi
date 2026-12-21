from unittest.mock import AsyncMock, patch
import asyncio
import pytest
from twiggy import commerce, genie, store


@pytest.fixture
def actor(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "policy.sqlite3")
    store.initialize()
    with store.transaction() as conn:
        token = store.new_user(
            conn, store.Profile(city="Bengaluru", diet="nonveg", budget=3000)
        )
    marker = commerce.principal.set(store.subject(token))
    yield
    commerce.principal.reset(marker)


def test_later_item_inherits_chat_allergen(actor):
    commerce.add_to_cart(
        "D0005", constraints=commerce.Limits(exclude_allergens=["peanut"])
    )
    with pytest.raises(store.RuleError):
        commerce.add_to_cart("D0010")
    assert commerce.view_cart().total == 286


def test_retry_receipts(actor):
    cart = commerce.add_to_cart("D0005", idempotency_key="message-1")
    assert commerce.add_to_cart("D0005", idempotency_key="message-1") == cart
    with pytest.raises(store.RuleError):
        commerce.add_to_cart("D0010", idempotency_key="message-1")
    q = commerce.preview_order()
    order = commerce.place_order(q.confirmation_id, idempotency_key="approve-1")
    assert commerce.place_order(q.confirmation_id, idempotency_key="approve-1") == order
    with pytest.raises(store.RuleError):
        commerce.place_order(q.confirmation_id)


def test_weather_and_time():
    assert genie.local_time_cuisine(8) == "South Indian"
    assert genie.local_time_cuisine(13) == "Healthy"
    assert genie.local_time_cuisine(20) == "North Indian"
    assert genie.weather_cuisine(61, 27) == "South Indian"
    assert genie.weather_cuisine(0, 32) == "Healthy"
    import httpx

    response = httpx.Response(
        200,
        json={"current": {"temperature_2m": 32, "weather_code": 0}},
        request=httpx.Request("GET", "https://example.org"),
    )
    with patch("httpx.AsyncClient.get", new=AsyncMock(return_value=response)):
        assert asyncio.run(genie.city_weather("Mumbai")) == "Healthy"


def test_optional_model_tool(monkeypatch):
    import httpx

    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    data = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "functionCall": {
                                "name": "search_catalog",
                                "args": {"query": "idli"},
                            }
                        }
                    ]
                }
            }
        ],
        "usageMetadata": {"totalTokenCount": 20},
    }
    res = httpx.Response(
        200, json=data, request=httpx.Request("POST", "https://example.org")
    )
    with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=res)):
        assert asyncio.run(genie.model_parse("steamed rice cakes")) == (
            "idli",
            {"totalTokenCount": 20},
        )


def test_venue_and_item_must_both_match(actor):
    query, args, limits, qty = genie.parse(
        "order two plates of rava upma from Chaat Hub 1"
    )
    result = commerce.search_restaurants(query=query, quantity=qty, **args, **limits)
    assert qty == 2 and [r.id for r in result.restaurants] == ["R001"]
    assert all("Rava Upma" in d.name for d in result.restaurants[0].dishes)


def test_closed_between_preview_and_place(actor, monkeypatch):
    commerce.add_to_cart("D0001")
    q = commerce.preview_order()
    monkeypatch.setitem(store.R["R001"], "is_open", False)
    with pytest.raises(store.RuleError):
        commerce.place_order(q.confirmation_id)


@pytest.mark.parametrize(
    "text,excluded",
    [
        ("I have a peanut allergy and want a dosa", "peanut"),
        ("order rice without egg and dairy", "dairy"),
        ("moongfali nahi", "peanut"),
    ],
)
def test_parse_allergens(text, excluded):
    assert excluded in genie.parse(text)[2]["exclude_allergens"]
    assert genie.unverifiable("I am allergic to pepper and I want rice")
