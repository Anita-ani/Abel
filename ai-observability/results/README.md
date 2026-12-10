# Results

Every number here comes from a run on 2026-12-08. **Upstream for all runs so far:
`mockllm` (a fake model server with ~300 ms to first token and 40 tokens per
answer), not a real LLM.** These runs measure the agent's own overhead,
fallback timing and capacity, not model speed or answer quality. Real-provider
runs will be added as separate files.

Setup: one uvicorn worker for the agent, two mock upstreams and the load generator, all on one Windows laptop.

## Fallback drill (Repo 1 step 6)

10 sequential requests per scenario. Latency is end to end, as the client saw it.

| Scenario | Answered | HTTP 5xx | Answered by | p50 | p95 | Source |
|---|---|---|---|---|---|---|
| Baseline | 10/10 | 0 | primary | 1.48 s | 1.58 s | [drill](20261208-091049-drill-mock.md) |
| Primary API key wrong (401) | 10/10 | 0 | backup model | 1.88 s | 2.07 s | [drill](20261208-091049-drill-mock.md) |
| Primary timeout set to 1 ms | 10/10 | 0 | backup model | 1.78 s | 1.81 s | [drill](20261208-091049-drill-mock.md) |
| Primary domain blocked at DNS | 10/10 | 0 | backup model | 2.41 s | 2.55 s | [drill](20261208-091049-drill-mock.md) |
| Primary IP black-holed (before fix) | 10/10 | 0 | **FAQ** (backup never tried) | 12.01 s | 12.03 s | [drill](20261208-085820-drill-mock.md) |
| Primary IP black-holed (after fix) | 10/10 | 0 | backup model | 6.79 s | 6.81 s | [drill](20261208-091049-drill-mock.md) |
| Both models unreachable | 10/10 | 0 | FAQ answer | 0.82 s | 0.95 s | [drill](20261208-091049-drill-mock.md) |

Fallback cost over baseline (p50): about +0.4 s for a fast failure (401), +0.3 s for a
1 ms timeout, +0.9 s for a DNS block (one try plus two retries), and +5.3 s for a
black-holed primary (the 5 s first-token timeout has to run out first).

## Load test (Repo 3 step 2)

Open loop (constant arrival rate), 5 minutes per level, `POST /chat`.

| Target rps | Requests | HTTP errors | p50 | p95 | p99 | TTFT p95 | Server-side p95 | Cost / 1k req (list price) | Source |
|---|---|---|---|---|---|---|---|---|---|
| 10 | 3,000 | 0 | 1.36 s | 1.47 s | 1.74 s | 0.34 s | 1.44 s | $0.0137 | [csv](20261208-091140-load-10rps.csv) |
| 25 | 7,500 | 0 | 1.22 s | 1.29 s | 1.45 s | 0.35 s | 1.27 s | $0.0138 | [csv](20261208-091140-load-25rps.csv) |
| 50 | 15,000 | 7 (0.05%) | 1.17 s | **4.22 s** | 7.69 s | 0.57 s | 1.48 s | $0.0138 | [csv](20261208-091140-load-50rps.csv) |

**What happened at 50 rps.** For the first 3.5 minutes, the client-side p95
stayed at 1.2–1.5 s. In the last 90 seconds it rose to 2.0 s, then 6.6 s, then
8.0 s, and 7 connections dropped (`ReadError`) in the final 20 seconds. Over the
same period, the agent's own handler time stayed at p95 1.5–1.9 s. The extra
time was spent queueing before requests reached the handler: one event loop,
sharing one laptop with the mocks and the load generator, could not keep up.
Capacity read-out: **one worker on this machine holds 25 rps comfortably and
saturates during a sustained 50 rps.** That is the trigger for running at least
two tasks with autoscaling on Day 2, and the 50 rps level will be re-measured
there with the load generator on a separate machine.

Cost per 1,000 requests is computed from the agent's `llm_cost_usd_total` counter,
using the mock's token counts at Groq llama-3.1-8b-instant list prices. It is
only a real figure once re-run against the real provider.
