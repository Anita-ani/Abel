"""HTTP-level check: /chat answers, and never returns 500, with every provider down."""
from fastapi.testclient import TestClient


def test_chat_with_all_providers_unreachable(monkeypatch):
    # .invalid never resolves (RFC 2606), so both providers fail at DNS.
    monkeypatch.setenv("PRIMARY_BASE_URL", "http://primary.invalid/v1")
    monkeypatch.setenv("BACKUP_BASE_URL", "http://backup.invalid/v1")
    monkeypatch.setenv("BACKOFF_BASE_S", "0.01")
    from app.main import app

    with TestClient(app) as client:
        r = client.post("/chat", json={"message": "How do I book an appointment?"})
        assert r.status_code == 200
        body = r.json()
        assert body["outcome"] == "fallback_faq"
        assert "patient portal" in body["answer"]

        h = client.get("/healthz")
        assert h.status_code == 200 and h.json()["status"] == "degraded"

        m = client.get("/metrics/")
        assert 'llm_requests_total{outcome="fallback_faq"' in m.text


def test_empty_message_rejected(monkeypatch):
    monkeypatch.setenv("PRIMARY_BASE_URL", "http://primary.invalid/v1")
    from app.main import app

    with TestClient(app) as client:
        assert client.post("/chat", json={"message": ""}).status_code == 422
