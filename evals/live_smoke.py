"""Verify a deployed Twiggy using a fresh synthetic user and the official Python client."""

import argparse
import asyncio
import shutil
import subprocess
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def exercise(base, inspector):
    async with httpx.AsyncClient(base_url=base, timeout=90) as client:
        (await client.get("/health")).raise_for_status()
        assert (await client.post("/mcp")).status_code == 401
        auth = await client.post(
            "/api/eval/token",
            json={
                "city": "Bengaluru",
                "diet": "veg",
                "allergens": ["peanut"],
                "budget": 500,
            },
        )
        auth.raise_for_status()
        headers = {"Authorization": "Bearer " + auth.json()["token"]}
        async with (
            streamablehttp_client(base + "/mcp", headers=headers) as (rd, wr, _),
            ClientSession(rd, wr) as session,
        ):
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert len(tools) == 8 and all(t.outputSchema for t in tools)

            async def call(name, args):
                r = await session.call_tool(name, args)
                assert not r.isError, (name, r.content)
                return r.structuredContent

            assert (
                await session.call_tool("add_to_cart", {"dish_id": "D0010"})
            ).isError
            menu = await call("get_menu", {"restaurant_id": "R001"})
            assert any(d["id"] == "D0001" for d in menu["dishes"])
            assert (await call("add_to_cart", {"dish_id": "D0001"}))["total"] == 343
            quote = await call("preview_order", {})
            order = await call(
                "place_order", {"confirmation_id": quote["confirmation_id"]}
            )
            assert (await call("track_order", {"order_id": order["order_id"]}))[
                "status"
            ] in {"PLACED", "ACCEPTED", "PREPARING"}
            assert (
                await session.call_tool(
                    "place_order", {"confirmation_id": quote["confirmation_id"]}
                )
            ).isError
            assert (await call("view_cart", {}))["total"] == 0
        chat = await client.post(
            "/api/chat",
            headers=headers,
            json={"text": "order something spicy under 300, no peanuts"},
        )
        chat.raise_for_status()
        assert "event: preview" in chat.text and "event: error" not in chat.text
        if inspector:
            cmd = [
                shutil.which("npx") or "npx",
                "--yes",
                "@modelcontextprotocol/inspector@0.17.2",
                "--cli",
                base + "/mcp",
                "--transport",
                "http",
                "--method",
                "tools/list",
                "--header",
                "Authorization: " + headers["Authorization"],
            ]
            result = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", timeout=90
            )
            assert result.returncode == 0 and all(
                t.name in result.stdout for t in tools
            ), "Inspector discovery failed"
    print(
        "Verified live authentication, eight schemas, allergen refusal, checkout, replay rejection, tracking, empty cart and Genie preview."
    )
    if inspector:
        print("Verified eight tools through MCP Inspector CLI.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--inspector", action="store_true")
    args = parser.parse_args()
    asyncio.run(exercise(args.url.rstrip("/"), args.inspector))
