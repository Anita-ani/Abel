# ai-support-agent

A small LLM customer-support API for a made-up clinic. It answers from the
clinic's FAQ, and it keeps answering when the model is slow, failing or
unreachable. This is a lab project, built and load-tested by me, with no real
customers.

## What happens on every `/chat` request

```
message ──► redact (emails, phones, card numbers) ──► pick FAQ context ──► pick prompt version
        ──► primary model (Groq)    timeout 5 s to first token; retry 429/5xx/network x2 with backoff + jitter
        ──► backup model (Gemini)   a different provider, so failures are independent
        ──► FAQ answer + "a member of the team will follow up"
```

* Users never get a 500. The worst case is the FAQ answer.
* A 12 s request deadline caps the whole chain.
* Auth errors (401/403) are not retried; a timeout fails over to the backup at once.
  Both rules came out of the break-it drill: see [../DECISIONS.md](../DECISIONS.md).
* Prompt versions live in `app/prompts/*.txt`. `PROMPT_VERSION` and `CANARY_PERCENT`
  route traffic, and rollback means changing one setting.

## Run it

```bash
cp .env.example .env            # add a Groq key and a Gemini key (both have free tiers)
docker compose up --build       # agent :8000, Prometheus :9090, Grafana :3000
```

Without Docker:

```bash
pip install -r requirements-dev.txt
uvicorn app.main:app --port 8000
curl -s localhost:8000/chat -H 'content-type: application/json' -d '{"message":"What are your opening hours?"}'
curl -sN localhost:8000/chat -H 'content-type: application/json' -d '{"message":"How do I book?","stream":true}'
```

No keys yet? `mockllm/` is a fake model server with the same API. It returns
canned text after a configurable delay and can be switched to fail with 500,
429 or 401, or to hang. Numbers measured against it are labelled "mock upstream".

## Endpoints

| Path | What it does |
|---|---|
| `POST /chat` | `{"message": "...", "stream": false}`. Returns the answer plus outcome, model, latency, TTFT, attempts, tokens and cost. With `stream: true` it returns server-sent events. Send the `X-Prompt-Version` header to force a prompt version. |
| `GET /healthz` | Always 200 while the process can serve. Reports `degraded` when a provider is down, because the fallback still answers. |
| `GET /metrics/` | Prometheus metrics: see [../ai-observability](../ai-observability). |

## Tests and drills

```bash
python -m pytest -q                       # redaction, fallback chain, HTTP layer
python scripts/break_it.py --mock         # bad key, 1 ms timeout, DNS block, black-holed IP, all down
python scripts/break_it.py                # the same drills against the real providers in .env
```
