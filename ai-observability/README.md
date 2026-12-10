# ai-observability

Metrics, dashboard and load tests for [ai-support-agent](../ai-support-agent).
Lab project; all numbers in `results/` come from runs I did, and each file says
whether the upstream model was real or the mock.

## Metrics the agent exposes

| Metric | Type | Labels | Level |
|---|---|---|---|
| `llm_requests_total` | counter | outcome (`ok`, `fallback_model`, `fallback_faq`, `partial`), prompt_version | per /chat request |
| `llm_request_duration_seconds` | histogram | model, prompt_version, outcome | per /chat request |
| `llm_time_to_first_token_seconds` | histogram | model, prompt_version | per /chat request |
| `llm_call_attempts_total` | counter | model | per upstream call |
| `llm_call_failures_total` | counter | model, reason (`timeout`, `error`, `rate_limited`, `server_error`, `auth`, `bad_request`) | per upstream call |
| `llm_tokens_total` | counter | model, direction | per upstream call |
| `llm_cost_usd_total` | counter | model | per upstream call, at list price |
| `eval_score` | gauge | prompt_version | pushed by the eval run (Repo 1 step 5) |

Request-level and call-level counters are kept apart, so "fallback rate" (per
request) and "model failure rate" (per call) each have a clean denominator.

## Dashboard

`grafana/dashboards/ai-service.json` is provisioned automatically by
`docker compose up` in `../ai-support-agent`. Open http://localhost:3000.

Panels: requests/s, p50/p95/p99 latency, time to first token, outcomes, model
failure rate by reason, fallback rate, p95 by model, tokens/hour, cost/hour,
cost per 1,000 requests, and eval score by prompt version.

## Load test

```bash
python loadtest/load.py --rates 10,25,50 --duration 300 --label "real providers"
# or, with k6:
k6 run -e URL=http://localhost:8000 loadtest/k6-chat.js
```

Both are open-loop (constant arrival rate): requests keep arriving on schedule
even when the server slows down, so queueing shows up in the latency figures
instead of being hidden.

Results go to `results/load-summary.csv`, plus one CSV per level with one row per request.
