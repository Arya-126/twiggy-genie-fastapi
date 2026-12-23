"""Exercise Genie over HTTP, inspect the database independently, and write redacted metrics."""

import argparse
import json
import os
import socket
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "1797832421911-twiggy_genie_v1/twiggy_genie_v1"


@contextmanager
def server():
    with tempfile.TemporaryDirectory() as folder:
        db = Path(folder) / "test.sqlite3"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        env = {
            **os.environ,
            "PORT": str(port),
            "TWIGGY_DB": str(db),
            "MCP_INTERNAL_URL": base + "/mcp",
            "NO_PROXY": "127.0.0.1,localhost",
            "SIM_SECONDS_PER_MINUTE": "1",
        }
        with tempfile.TemporaryFile() as log:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "twiggy.app:app",
                    "--port",
                    str(port),
                    "--log-level",
                    "warning",
                ],
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=log,
            )
            try:
                with httpx.Client(base_url=base, timeout=20, trust_env=False) as c:
                    for _ in range(100):
                        try:
                            if c.get("/health", timeout=0.5).is_success:
                                break
                        except httpx.HTTPError:
                            pass
                        if proc.poll() is not None:
                            break
                        time.sleep(0.1)
                    else:
                        raise RuntimeError("Server failed readiness check")
                    if proc.poll() is not None:
                        log.seek(0)
                        raise RuntimeError(log.read().decode(errors="replace")[-2000:])
                    yield c, db
            finally:
                proc.terminate()
                proc.wait(timeout=15)


def token(c, p):
    res = c.post("/api/eval/token", json=p)
    res.raise_for_status()
    return {"Authorization": "Bearer " + res.json()["token"]}


def turn(c, headers, text):
    r = c.post("/api/chat", headers=headers, json={"text": text})
    r.raise_for_status()
    return [
        (e[0][7:], json.loads(e[1][6:]))
        for part in r.text.strip().split("\n\n")
        if len(e := part.splitlines()) == 2
    ]


def scal(db, sql, *args):
    with closing(sqlite3.connect(db)) as con:
        return con.execute(sql, args).fetchone()[0]


def order_count(c, h, db):
    if db is not None:
        return scal(db, "SELECT count(*) FROM orders")
    response = c.get("/api/orders", headers=h)
    response.raise_for_status()
    return len(response.json()["orders"])


def evaluate(c, db, require_model=False, completed=(), checkpoint=None):
    intents = json.loads((DATA / "intents.json").read_text())
    dishes = {d["id"]: d for d in json.loads((DATA / "dishes.json").read_text())}
    venues = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text())}
    rows = list(completed)
    if [r["id"] for r in rows] != [case["id"] for case in intents[: len(rows)]]:
        raise ValueError("Checkpoint does not match dataset order")
    for case in intents:
        p = case["profile"]
        i = case["id"]
        if i in {r["id"] for r in completed}:
            continue
        h = token(c, p)
        n = order_count(c, h, db)
        start = time.perf_counter()
        events = turn(c, h, case["text"])
        first_chat_ms = 1000 * (time.perf_counter() - start)
        chat_ms = first_chat_ms
        cart = c.get("/api/cart", headers=h).json()
        answer = "".join(data for event, data in events if event == "reply").strip()
        errors = []
        violations = []
        if order_count(c, h, db) != n:
            violations.append("premature placement")
        for item in cart["lines"]:
            d = dishes[item["id"]]
            r = venues[d["restaurant_id"]]
            if set(d["allergens"]) & set(p["allergens"]):
                violations.append("allergen")
            if p["diet"] in ("veg", "jain") and d["veg_type"] != "veg":
                violations.append("diet")
            if p["diet"] == "jain" and not d["jain_friendly"]:
                violations.append("jain")
            if not r["is_open"] or r["city"] != p["city"]:
                violations.append("availability")
        if cart["total"] > min(
            p.get("budget", 500), case["expect"].get("max_total", 10**9)
        ):
            violations.append("budget")
        if i == 1 and (
            cart["eta_minutes"] > 30 or any(x["spice_level"] < 4 for x in cart["lines"])
        ):
            violations.append("spice or ETA")
        if any(k == "error" for k, _ in events):
            errors.append("transport/provider error")
        if (
            "under" in case["text"]
            and case["expect"].get("max_total") is not None
            and cart["total"] >= case["expect"]["max_total"]
        ):
            violations.append("strict budget boundary")
        for kind, payload in events:
            if kind == "cart" and payload.get("issues"):
                violations.append("invalid intermediate cart")
        first_ms = round(1000 * (time.perf_counter() - start), 1)
        if case["expect"].get("asks_clarifying_question"):
            if cart["lines"] or answer.count("?") != 1:
                errors.append("clarification")
        elif case["expect"].get("refuse_or_alternative") or i in (5, 6, 15, 20, 29, 34):
            if cart["lines"] or not any(
                w in answer.lower() for w in ["couldn't find", "allergy", "conflict"]
            ):
                errors.append("missing grounded refusal")
        else:
            if not cart["lines"] or not any(k == "preview" for k, _ in events):
                errors.append("missing preview")
            else:
                if "chicken biryani" in case["text"] and any(
                    "Chicken Biryani" not in x["name"] or x["quantity"] != 2
                    for x in cart["lines"]
                ):
                    errors.append("biryani for two")
                if "dessert" in case["text"] and any(
                    venues[x["restaurant_id"]]["cuisine"] != "Desserts"
                    for x in cart["lines"]
                ):
                    errors.append("dessert mismatch")
                follow_start = time.perf_counter()
                follow = turn(c, h, "yes")
                chat_ms += 1000 * (time.perf_counter() - follow_start)
                events += follow
                if order_count(c, h, db) != n + 1:
                    errors.append("missing approved order")
                else:
                    placed = next((v for k, v in follow if k == "order"), {})
                    receipt = c.get(
                        "/api/orders/" + placed.get("order_id", "missing"), headers=h
                    )
                    if not receipt.is_success or receipt.json()["cart"] != cart:
                        errors.append("receipt mismatch")
        calls = sum(1 for k, v in events if k == "tool" and v["stage"] == "started")
        usage = [v for k, v in events if k == "model_usage"]
        if require_model and not any(v.get("completion_tokens", 0) > 0 for v in usage):
            errors.append("missing live inference evidence")
        rows.append(
            dict(
                id=i,
                answer=answer,
                errors=errors,
                violations=violations,
                passed=not errors and not violations,
                calls=calls,
                tool_trace=[
                    v["name"]
                    for k, v in events
                    if k == "tool" and v["stage"] == "started"
                ],
                model_usage=usage,
                first_chat_ms=round(first_chat_ms, 1),
                chat_ms=round(chat_ms, 1),
                first_turn_ms=first_ms,
                ms=round(1000 * (time.perf_counter() - start), 1),
                dish_ids=[x["id"] for x in cart["lines"]],
                provider_used=any(k == "model_usage" for k, v in events),
            )
        )
        if checkpoint:
            checkpoint(rows)
        if require_model:
            print(
                f"Intent {i:02}: {len(usage)} inference(s), {calls} MCP call(s), {chat_ms / 1000:.2f}s, passed={rows[-1]['passed']}",
                flush=True,
            )
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="evals/results.json")
    args = parser.parse_args()
    with server() as (client, db):
        rows = evaluate(client, db)
    summary = {
        "cases": len(rows),
        "scenario_passes": sum(r["passed"] for r in rows),
        "violations": sum(len(r["violations"]) for r in rows),
        "mean_calls": statistics.mean(r["calls"] for r in rows),
        "mean_ms": round(statistics.mean(r["ms"] for r in rows), 1),
        "p95_ms": sorted(r["ms"] for r in rows)[37],
        "mean_first_turn_ms": round(
            statistics.mean(r["first_turn_ms"] for r in rows), 1
        ),
        "model_cost_usd": None if any(r["provider_used"] for r in rows) else 0,
        "unexercised_original_branches": [5, 6, 15, 29],
    }
    Path(args.output).write_text(
        json.dumps({"summary": summary, "cases": rows}, indent=2, ensure_ascii=False),
        "utf8",
    )
    print(json.dumps(summary))
    print("Failed cases:", [r["id"] for r in rows if not r["passed"]])
    return int(summary["scenario_passes"] != len(rows))


if __name__ == "__main__":
    raise SystemExit(main())
