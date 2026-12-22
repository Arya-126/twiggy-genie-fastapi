"""Run all original prompts against a production Genie URL and retain redacted measurements."""

import argparse
import json
import math
import statistics
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import time

import httpx
from run import evaluate


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--output", type=Path, default=Path("evals/live-results.json"))
    args = parser.parse_args()
    start = datetime.now(timezone.utc).isoformat()
    with httpx.Client(base_url=args.url.rstrip("/"), timeout=120) as client:
        for _ in range(12):
            health = client.get("/health")
            if health.status_code not in (502, 503, 504):
                break
            time.sleep(5)
        health.raise_for_status()
        release = health.json()
        if not release.get("revision") or not release.get("model"):
            raise RuntimeError("The deployed revision must have a configured LLM")
        rows = evaluate(client, None, require_model=True)
        if client.get("/health").json() != release:
            raise RuntimeError("Deployment changed during evaluation")
    usage = [entry for row in rows for entry in row["model_usage"]]
    latency = sorted(r["chat_ms"] for r in rows)
    verified = all(r["model_usage"] for r in rows) and all(
        v.get("model") == release["model"] and v.get("completion_tokens", 0) > 0
        for v in usage
    )
    summary = {
        "intents": len(rows),
        "scenario_passes": sum(r["passed"] for r in rows),
        "violations": sum(len(r["violations"]) for r in rows),
        "model_verified_cases": sum(bool(r["model_usage"]) for r in rows),
        "first_turn_mean_ms": round(
            statistics.mean(r["first_chat_ms"] for r in rows), 1
        ),
        "chat_mean_ms": round(statistics.mean(latency), 1),
        "chat_p50_ms": statistics.median(latency),
        "chat_p95_ms": latency[math.ceil(0.95 * len(latency)) - 1],
        "tool_calls": sum(r["calls"] for r in rows),
        "mean_calls": statistics.mean(r["calls"] for r in rows),
        "by_tool": dict(Counter(t for r in rows for t in r["tool_trace"])),
        "inferences": len(usage),
        "input_tokens": sum(v["prompt_tokens"] for v in usage),
        "output_tokens": sum(v["completion_tokens"] for v in usage),
        "model_cost_usd": sum(v["model_charge_usd"] for v in usage)
        if verified
        else None,
        "failed_cases": [r["id"] for r in rows if not r["passed"]],
    }
    report = {
        "started_utc": start,
        "finished_utc": datetime.now(timezone.utc).isoformat(),
        "base_url": args.url,
        "release": release,
        "cost_basis": "Self-hosted GGUF on the existing Render Free CPU instance. No inference API charges.",
        "summary": summary,
        "cases": rows,
    }
    args.output.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )
    print(json.dumps(summary, indent=2))
    return int(not verified or summary["scenario_passes"] != len(rows))


if __name__ == "__main__":
    raise SystemExit(main())
