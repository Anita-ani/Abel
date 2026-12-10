"""Repo 1 step 6: break the model call on purpose and time the fallback.

For each scenario this starts a fresh agent process with one fault injected via
environment variables, sends N questions, and records what users got and how
long it took. Nothing is mocked inside the agent: the faults are real (a wrong
key gets a real 401, a blocked domain really fails DNS, a black-holed IP really
hangs until the timeout fires).

    # against the real providers configured in .env
    python scripts/break_it.py
    # against two local mock upstreams (no API keys or quota needed)
    python scripts/break_it.py --mock

Results: ../ai-observability/results/<stamp>-drill-{real|mock}.csv and .md
"""
from __future__ import annotations

import argparse
import csv
import os
import socket
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT.parent / "ai-observability" / "results"
QUESTIONS = [
    "What are your opening hours?",
    "How do I book an appointment?",
    "How much is a private GP consultation?",
    "Do you accept Bupa insurance?",
    "How do I get a repeat prescription?",
]
MOCK_KEY = "mock-secret-key"

# name -> (what it simulates, env overrides)
SCENARIOS = {
    "baseline": ("no fault", {}),
    "bad_api_key": ("primary key revoked or wrong (HTTP 401, not retried)",
                    {"PRIMARY_API_KEY": "sk-this-key-is-wrong"}),
    "timeout_1ms": ("primary timeout set to 1 ms (every primary attempt times out)",
                    {"PRIMARY_TIMEOUT_S": "0.001"}),
    "dns_blocked": ("primary domain blocked at DNS, like a hosts-file or resolver block",
                    {"PRIMARY_BASE_URL": "https://api.blocked-provider.invalid/openai/v1"}),
    "blackholed": ("primary IP silently drops packets, like a firewall DROP rule (worst case: waits for timeout)",
                   {"PRIMARY_BASE_URL": "http://10.255.255.1/v1"}),
    "all_models_down": ("both providers unreachable: FAQ fallback",
                        {"PRIMARY_BASE_URL": "https://primary.invalid/v1",
                         "BACKUP_BASE_URL": "https://backup.invalid/v1"}),
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_up(url: str, timeout: float = 20) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            httpx.get(url, timeout=1)
            return
        except httpx.HTTPError:
            time.sleep(0.2)
    raise RuntimeError(f"{url} did not come up")


def start(module: str, port: int, env: dict) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", module, "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def pct(values, q):
    values = sorted(values)
    k = (len(values) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="use two local mock upstreams instead of real providers")
    ap.add_argument("-n", type=int, default=10, help="requests per scenario")
    ap.add_argument("--only", default="", help="comma-separated scenario names")
    args = ap.parse_args()

    base = dict(os.environ)
    mocks: list[subprocess.Popen] = []
    if args.mock:
        p1, p2 = free_port(), free_port()
        menv = {**base, "MOCK_API_KEY": MOCK_KEY}
        mocks.append(start("mockllm.server:app", p1, {**menv, "MOCK_TTFT_MS": "300", "MOCK_TOKEN_MS": "15"}))
        mocks.append(start("mockllm.server:app", p2, {**menv, "MOCK_TTFT_MS": "500", "MOCK_TOKEN_MS": "20"}))
        wait_up(f"http://127.0.0.1:{p1}/v1/models")
        wait_up(f"http://127.0.0.1:{p2}/v1/models")
        base.update({
            "AGENT_SKIP_DOTENV": "1",
            "PRIMARY_NAME": "mock-primary", "PRIMARY_BASE_URL": f"http://127.0.0.1:{p1}/v1",
            "PRIMARY_API_KEY": MOCK_KEY, "PRIMARY_MODEL": "mock", "PRIMARY_PRICE_IN_PER_M": "0.05",
            "PRIMARY_PRICE_OUT_PER_M": "0.08",
            "BACKUP_NAME": "mock-backup", "BACKUP_BASE_URL": f"http://127.0.0.1:{p2}/v1",
            "BACKUP_API_KEY": MOCK_KEY, "BACKUP_MODEL": "mock", "BACKUP_PRICE_IN_PER_M": "0.10",
            "BACKUP_PRICE_OUT_PER_M": "0.40",
        })
    else:
        # Real providers: values come from .env (loaded by the agent itself).
        envfile = ROOT / ".env"
        if not envfile.exists():
            sys.exit("No .env found. Copy .env.example to .env and add keys, or run with --mock.")

    names = [n for n in SCENARIOS if not args.only or n in args.only.split(",")]
    rows, summary = [], []
    try:
        for name in names:
            desc, overrides = SCENARIOS[name]
            port = free_port()
            env = {**base, **overrides}
            agent = start("app.main:app", port, env)
            url = f"http://127.0.0.1:{port}"
            try:
                wait_up(f"{url}/healthz", 30)
                lat, outcomes, statuses = [], [], []
                with httpx.Client(timeout=60) as client:
                    for i in range(args.n):
                        q = QUESTIONS[i % len(QUESTIONS)]
                        t0 = time.perf_counter()
                        r = client.post(f"{url}/chat", json={"message": q})
                        ms = (time.perf_counter() - t0) * 1000
                        body = r.json() if r.status_code == 200 else {}
                        lat.append(ms)
                        statuses.append(r.status_code)
                        outcomes.append(body.get("outcome", "http_error"))
                        rows.append({"scenario": name, "i": i, "status": r.status_code, "latency_ms": round(ms, 1),
                                     "outcome": body.get("outcome"), "model": body.get("model"),
                                     "attempts": ";".join(f"{a['model']}:{a['result']}:{a['ms']}ms"
                                                          for a in body.get("attempts", []))})
                answered = sum(1 for s in statuses if s == 200)
                summary.append({
                    "scenario": name, "simulates": desc, "requests": args.n,
                    "answered": f"{answered}/{args.n}",
                    "http_5xx": sum(1 for s in statuses if s >= 500),
                    "outcomes": ", ".join(f"{o}={outcomes.count(o)}" for o in sorted(set(outcomes))),
                    "p50_ms": round(statistics.median(lat)), "p95_ms": round(pct(lat, 0.95)),
                    "max_ms": round(max(lat)),
                })
                print(summary[-1], flush=True)
            finally:
                agent.terminate()
                agent.wait(10)
    finally:
        for m in mocks:
            m.terminate()
            m.wait(10)

    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    kind = "mock" if args.mock else "real"
    with (RESULTS / f"{stamp}-drill-{kind}.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    lines = [f"# Fallback drill ({kind} upstream), {stamp}", "",
             f"{args.n} sequential requests per scenario. Latency is end to end as the client saw it.", "",
             "| Scenario | Simulates | Answered | HTTP 5xx | Outcomes | p50 ms | p95 ms | max ms |",
             "|---|---|---|---|---|---|---|---|"]
    lines += [f"| {s['scenario']} | {s['simulates']} | {s['answered']} | {s['http_5xx']} | {s['outcomes']} | "
              f"{s['p50_ms']} | {s['p95_ms']} | {s['max_ms']} |" for s in summary]
    (RESULTS / f"{stamp}-drill-{kind}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {RESULTS / f'{stamp}-drill-{kind}.md'}")


if __name__ == "__main__":
    main()
