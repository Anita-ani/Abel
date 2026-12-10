"""Open-loop load test for /chat at fixed request rates (Python stand-in for k6).

Open loop = requests are fired on a fixed schedule whether or not earlier ones
have finished, the same as k6's constant-arrival-rate executor. A slow server
therefore builds a queue instead of quietly lowering the request rate.

    python load.py --url http://localhost:8000 --rates 10,25,50 --duration 300

Writes results/<stamp>-load-<rate>rps.csv (one row per request) and appends one
summary row per level to results/load-summary.csv. Cost per 1,000 requests comes
from the agent's own llm_cost_usd_total counter, read before and after each level.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import random
import re
import statistics
import time
from datetime import datetime
from pathlib import Path

import httpx

QUESTIONS = [
    "What are your opening hours?",
    "How do I book an appointment?",
    "How much is a private GP consultation?",
    "Do you accept Bupa insurance?",
    "How do I get a repeat prescription?",
    "Is there parking at the clinic?",
    "Can I cancel my appointment tomorrow?",
    "When will my blood test results be ready?",
    "Do you do travel vaccinations?",
    "Is the building wheelchair accessible?",
    "What's the fee if I miss an appointment?",
    "Can I register as a new patient?",
]


def pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    values = sorted(values)
    k = (len(values) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


async def total_cost(client: httpx.AsyncClient, url: str) -> float:
    text = (await client.get(f"{url}/metrics/")).text
    return sum(float(m) for m in re.findall(r"^llm_cost_usd_total\{[^}]*\} ([0-9.eE+-]+)$", text, re.M))


async def one(client, url, rows, t_sched):
    t0 = time.perf_counter()
    row = {"sched_s": round(t_sched, 3), "status": 0, "latency_ms": None, "outcome": "", "model": "",
           "ttft_ms": None, "server_ms": None, "error": ""}
    try:
        r = await client.post(f"{url}/chat", json={"message": random.choice(QUESTIONS)})
        row["status"] = r.status_code
        if r.status_code == 200:
            body = r.json()
            row.update(outcome=body.get("outcome", ""), model=body.get("model", ""),
                       ttft_ms=body.get("ttft_ms"), server_ms=body.get("latency_ms"))
    except Exception as exc:  # client-side timeout / connection refused
        row["error"] = type(exc).__name__
    row["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    rows.append(row)


async def level(url: str, rate: float, duration: float, outdir: Path, stamp: str, label: str) -> dict:
    limits = httpx.Limits(max_connections=1000, max_keepalive_connections=200)
    async with httpx.AsyncClient(timeout=30.0, limits=limits) as client:
        cost_before = await total_cost(client, url)
        rows: list[dict] = []
        tasks = []
        start = time.perf_counter()
        n = int(rate * duration)
        for i in range(n):
            target = start + i / rate
            delay = target - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            tasks.append(asyncio.create_task(one(client, url, rows, target - start)))
        await asyncio.gather(*tasks)
        elapsed = time.perf_counter() - start
        await asyncio.sleep(1)
        cost_after = await total_cost(client, url)

    path = outdir / f"{stamp}-load-{int(rate)}rps.csv"
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: r["sched_s"]))

    ok = [r for r in rows if r["status"] == 200]
    lat = [r["latency_ms"] / 1000 for r in ok]
    ttft = [r["ttft_ms"] / 1000 for r in ok if r["ttft_ms"] is not None]
    outcomes = {o: sum(1 for r in ok if r["outcome"] == o) for o in ("ok", "fallback_model", "fallback_faq", "partial")}
    errors = len(rows) - len(ok)
    summary = {
        "stamp": stamp, "label": label, "target_rps": rate, "achieved_rps": round(len(rows) / elapsed, 2),
        "duration_s": round(elapsed, 1), "requests": len(rows),
        "http_error_rate": round(errors / len(rows), 4),
        "p50_s": round(pct(lat, 0.50), 3), "p95_s": round(pct(lat, 0.95), 3), "p99_s": round(pct(lat, 0.99), 3),
        "max_s": round(max(lat), 3) if lat else None,
        "ttft_p50_s": round(pct(ttft, 0.50), 3), "ttft_p95_s": round(pct(ttft, 0.95), 3),
        "fallback_rate": round(1 - outcomes["ok"] / len(ok), 4) if ok else None,
        **{f"n_{k}": v for k, v in outcomes.items()},
        "cost_per_1k_usd": round((cost_after - cost_before) / len(rows) * 1000, 6),
        "csv": path.name,
    }
    return summary


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--rates", default="10,25,50")
    ap.add_argument("--duration", type=float, default=300)
    ap.add_argument("--label", default="", help="free text saved with the summary, e.g. 'mock upstream'")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "results"))
    args = ap.parse_args()
    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    summary_path = outdir / "load-summary.csv"
    for rate in (float(r) for r in args.rates.split(",")):
        s = await level(args.url, rate, args.duration, outdir, stamp, args.label)
        print({k: s[k] for k in ("target_rps", "achieved_rps", "requests", "http_error_rate", "p50_s", "p95_s",
                                 "p99_s", "ttft_p95_s", "fallback_rate", "cost_per_1k_usd")}, flush=True)
        new = not summary_path.exists()
        with summary_path.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(s.keys()))
            if new:
                w.writeheader()
            w.writerow(s)


if __name__ == "__main__":
    asyncio.run(main())
