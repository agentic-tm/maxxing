from __future__ import annotations

import asyncio
import os

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.helpers import make_payload, make_raw_email


def process_all(app) -> int:
    return asyncio.run(app.state.processor.process_until_idle())


def test_health(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["version"] == "test"


def test_ingest_requires_bearer_token(client):
    raw = make_raw_email("Hello")
    response = client.post("/api/v1/ingest/emails", json=make_payload(raw))
    assert response.status_code == 401


def test_ingest_rejects_invalid_base64(client, auth_headers):
    response = client.post(
        "/api/v1/ingest/emails",
        json={
            "emails": [
                {
                    "envelope_from": "newsletter@example.com",
                    "envelope_to": "news@local.test",
                    "raw_mime_b64": "not-base64!!",
                }
            ]
        },
        headers=auth_headers,
    )
    assert response.status_code == 400


def test_ingest_and_process_creates_digest(client, app, auth_headers):
    raw = make_raw_email(
        "A big story happened. Read it at "
        "https://example.com/news?utm_source=newsletter",
        subject="Weekly news",
        message_id="<digest@example.com>",
    )
    response = client.post(
        "/api/v1/ingest/emails",
        json=make_payload(raw, message_id="<digest@example.com>"),
        headers=auth_headers,
    )
    assert response.status_code == 202
    body = response.json()
    assert len(body["accepted"]) == 1
    email_id = body["accepted"][0]["email_id"]

    email = client.get(
        f"/api/v1/emails/{email_id}", headers=auth_headers
    ).json()
    assert email["status"] == "queued"

    processed = process_all(app)
    assert processed == 1

    email = client.get(
        f"/api/v1/emails/{email_id}", headers=auth_headers
    ).json()
    assert email["status"] == "processed"

    digests = client.get("/api/v1/digests", headers=auth_headers).json()["items"]
    assert len(digests) == 1
    assert digests[0]["item_count"] == 1

    digest = client.get(
        f"/api/v1/digests/{digests[0]['id']}", headers=auth_headers
    ).json()
    assert digest["overview"].startswith("[mock summary]")
    assert digest["items"][0]["url"] == "https://example.com/news"
    assert digest["items"][0]["tags"] == []


def test_duplicate_message_id_is_ignored(client, auth_headers):
    raw = make_raw_email("Same story", message_id="<dup@example.com>")
    payload = make_payload(raw, message_id="<dup@example.com>")

    first = client.post(
        "/api/v1/ingest/emails", json=payload, headers=auth_headers
    )
    second = client.post(
        "/api/v1/ingest/emails", json=payload, headers=auth_headers
    )

    assert first.status_code == 202
    assert second.status_code == 202
    assert len(first.json()["accepted"]) == 1
    assert first.json()["duplicates"] == []
    assert second.json()["accepted"] == []
    assert len(second.json()["duplicates"]) == 1
    assert (
        second.json()["duplicates"][0]["email_id"]
        == first.json()["accepted"][0]["email_id"]
    )


def test_allowlist_rejects_unknown_sender():
    settings = Settings(
        database_url=os.environ["TEST_DATABASE_URL"],
        ingest_token="test-token",
        allowed_senders="allowed@example.com",
        ai_mode="mock",
        disable_processor=True,
        log_level="WARNING",
    )
    raw = make_raw_email("Hello", sender="other@example.com")

    with TestClient(create_app(settings)) as client:
        response = client.post(
            "/api/v1/ingest/emails",
            json=make_payload(raw, sender="other@example.com"),
            headers={"Authorization": "Bearer test-token"},
        )
    assert response.status_code == 403


def test_batch_produces_one_digest_per_email(client, app, auth_headers):
    raw_one = make_raw_email(
        "First https://example.com/one",
        message_id="<batch-one@example.com>",
    )
    raw_two = make_raw_email(
        "Second https://example.com/two",
        message_id="<batch-two@example.com>",
    )
    first = make_payload(raw_one, message_id="<batch-one@example.com>")["emails"][0]
    second = make_payload(raw_two, message_id="<batch-two@example.com>")["emails"][0]

    response = client.post(
        "/api/v1/ingest/emails",
        json={"emails": [first, second]},
        headers=auth_headers,
    )
    assert response.status_code == 202
    assert len(response.json()["accepted"]) == 2

    assert process_all(app) == 2
    digests = client.get("/api/v1/digests", headers=auth_headers).json()["items"]
    assert len(digests) == 2


def test_reprocess_replaces_digest(client, app, auth_headers):
    raw = make_raw_email(
        "Reprocess https://example.com/reprocess",
        message_id="<reprocess@example.com>",
    )
    response = client.post(
        "/api/v1/ingest/emails",
        json=make_payload(raw, message_id="<reprocess@example.com>"),
        headers=auth_headers,
    )
    email_id = response.json()["accepted"][0]["email_id"]
    process_all(app)

    first = client.get("/api/v1/digests", headers=auth_headers).json()["items"]
    assert len(first) == 1

    reprocess = client.post(
        f"/api/v1/emails/{email_id}/reprocess", headers=auth_headers
    )
    assert reprocess.status_code == 202
    assert (
        client.get(f"/api/v1/emails/{email_id}", headers=auth_headers).json()["status"]
        == "queued"
    )

    process_all(app)
    second = client.get("/api/v1/digests", headers=auth_headers).json()["items"]
    assert len(second) == 1
    assert second[0]["email_id"] == email_id


def test_unreadable_email_is_marked_failed(client, app, auth_headers):
    raw = (
        b"From: newsletter@example.com\n"
        b"To: news@local.test\n"
        b"Subject: Empty\n"
        b"Message-ID: <empty@example.com>\n"
        b"Content-Type: text/plain; charset=UTF-8\n"
        b"\n"
    )
    response = client.post(
        "/api/v1/ingest/emails",
        json=make_payload(raw, message_id="<empty@example.com>"),
        headers=auth_headers,
    )
    email_id = response.json()["accepted"][0]["email_id"]

    process_all(app)

    email = client.get(
        f"/api/v1/emails/{email_id}", headers=auth_headers
    ).json()
    assert email["status"] == "failed"
    assert "No readable text" in email["error"]
    assert email["next_attempt_at"] is not None


def test_read_endpoints_require_auth(client):
    assert client.get("/api/v1/digests").status_code == 401
    assert client.get("/api/v1/emails/1").status_code == 401
