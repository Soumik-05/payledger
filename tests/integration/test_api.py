import json

import pytest
from fastapi.testclient import TestClient

from payledger.api.app import create_app
from tests.conftest import ADMIN_TOKEN
from tests.factories import event_dict
from tests.integration.helpers import signed_headers


@pytest.fixture
def client(settings, engine):
    with TestClient(create_app(settings, engine)) as c:
        yield c


def post(client, body: dict, secret: str | None = None):
    raw = json.dumps(body).encode()
    headers = signed_headers(raw) if secret is None else signed_headers(raw, secret)
    return client.post("/webhooks/gateway", content=raw, headers=headers)


def test_accepts_then_dedupes(client):
    body = event_dict("payment.captured", event_id="evt_same")
    first, second = post(client, body), post(client, body)
    assert first.status_code == 200 and first.json()["status"] == "accepted"
    assert second.status_code == 200 and second.json()["status"] == "duplicate"


def test_forged_signature_is_401(client):
    assert post(client, event_dict("payment.captured"), secret="attacker").status_code == 401


def test_missing_signature_is_401(client):
    resp = client.post("/webhooks/gateway", content=b"{}", headers={"Content-Type": "application/json"})
    assert resp.status_code == 401


def test_invalid_payload_is_400(client):
    raw = b'{"id": "x", "type": "payment.exploded"}'
    resp = client.post("/webhooks/gateway", content=raw, headers=signed_headers(raw))
    assert resp.status_code == 400


def test_admin_requires_token(client):
    assert client.get("/admin/outbox").status_code == 401
    resp = client.get("/admin/outbox", headers={"Authorization": f"Bearer {ADMIN_TOKEN}"})
    assert resp.status_code == 200 and set(resp.json()) == {"pending", "done", "dead"}


def test_health_and_metrics(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    post(client, event_dict("payment.captured"))
    assert "payledger_webhooks_received_total" in client.get("/metrics").text
