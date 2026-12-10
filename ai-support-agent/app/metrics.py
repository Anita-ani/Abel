"""Prometheus metrics. Names match the ai-observability plan.

Two levels, kept separate so rates stay meaningful:
  * request level  - one per /chat call: llm_requests_total{outcome}, llm_request_duration_seconds
  * call level     - one per upstream model attempt: llm_call_attempts_total, llm_call_failures_total
"""
from prometheus_client import Counter, Gauge, Histogram

LATENCY_BUCKETS = (0.05, 0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 8, 12, 20)

REQUESTS = Counter(
    "llm_requests_total",
    "Chat requests by final outcome: ok, fallback_model, fallback_faq, partial",
    ["outcome", "prompt_version"],
)
REQUEST_DURATION = Histogram(
    "llm_request_duration_seconds",
    "End-to-end /chat latency as the user sees it",
    ["model", "prompt_version", "outcome"],
    buckets=LATENCY_BUCKETS,
)
TTFT = Histogram(
    "llm_time_to_first_token_seconds",
    "Time from request start to the first answer token reaching the user",
    ["model", "prompt_version"],
    buckets=LATENCY_BUCKETS,
)
CALL_ATTEMPTS = Counter(
    "llm_call_attempts_total", "Upstream model calls attempted", ["model"]
)
CALL_FAILURES = Counter(
    "llm_call_failures_total",
    "Failed upstream model calls by reason: timeout, error, rate_limited, server_error, auth, bad_request",
    ["model", "reason"],
)
TOKENS = Counter("llm_tokens_total", "Model tokens", ["model", "direction"])
COST = Counter("llm_cost_usd_total", "Model cost in USD at list price", ["model"])
EVAL_SCORE = Gauge("eval_score", "Latest eval score (0-1) per prompt version", ["prompt_version"])
