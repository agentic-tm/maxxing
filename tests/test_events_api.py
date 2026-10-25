from __future__ import annotations

import json
from pathlib import Path

from app.services.events import service as event_service
from app.services.events.models import SyncError, SyncResult
from app.services.events.service import SyncBusyError

FIXTURES = Path(__file__).parent / "fixtures" / "luma"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


async def fake_fetch(source, client):
    if source.name == "Indie TM":
        return load("calendar.json")["upcoming"]["entries"]
    if source.name == "Banat IT":
        return load("user_hosted.json")["entries"]
    return []


def test_events_endpoints_require_auth(client):
    assert client.get("/api/v1/events").status_code == 401
    assert client.get("/api/v1/events/sync/runs").status_code == 401
    assert client.post("/api/v1/events/sync").status_code == 401


def test_sync_list_and_mark_posted(client, auth_headers, monkeypatch):
    monkeypatch.setattr(event_service, "fetch_source", fake_fetch)

    response = client.post(
        "/api/v1/events/sync",
        headers=auth_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["events"]["found"] == 2
    assert body["events"]["new"] == 2
    assert body["sources"] == {"ok": 5, "failed": 0}

    listing = client.get("/api/v1/events", headers=auth_headers)
    assert listing.status_code == 200
    payload = listing.json()
    assert payload["total"] == 2
    assert [item["luma_id"] for item in payload["items"]] == [
        "evt-cal-ai",
        "evt-banat-it",
    ]
    event_id = payload["items"][0]["id"]

    detail = client.get(
        f"/api/v1/events/{event_id}", headers=auth_headers
    )
    assert detail.status_code == 200
    assert detail.json()["title"] == "Timișoara AI Meetup"

    runs = client.get(
        "/api/v1/events/sync/runs", headers=auth_headers
    )
    assert runs.status_code == 200
    assert len(runs.json()["items"]) == 1
    assert runs.json()["items"][0]["status"] == "ok"

    unposted = client.get(
        "/api/v1/events?unposted=true", headers=auth_headers
    )
    assert unposted.json()["total"] == 2

    marked = client.post(
        f"/api/v1/events/{event_id}/posted",
        headers=auth_headers,
        json={"message_id": "msg-1", "channel_id": "chan-1"},
    )
    assert marked.status_code == 200
    marked_body = marked.json()
    assert marked_body["already_posted"] is False
    assert marked_body["posted_message_id"] == "msg-1"
    assert marked_body["posted_channel_id"] == "chan-1"

    again = client.post(
        f"/api/v1/events/{event_id}/posted",
        headers=auth_headers,
        json={"message_id": "msg-2", "channel_id": "chan-2"},
    )
    assert again.status_code == 200
    assert again.json()["already_posted"] is True
    assert again.json()["posted_at"] == marked_body["posted_at"]
    assert again.json()["posted_message_id"] == "msg-1"

    unposted = client.get(
        "/api/v1/events?unposted=true", headers=auth_headers
    )
    assert unposted.json()["total"] == 1


def test_posted_without_body_uses_current_time(client, auth_headers, monkeypatch):
    monkeypatch.setattr(event_service, "fetch_source", fake_fetch)
    client.post("/api/v1/events/sync", headers=auth_headers)
    event_id = client.get(
        "/api/v1/events", headers=auth_headers
    ).json()["items"][0]["id"]

    response = client.post(
        f"/api/v1/events/{event_id}/posted",
        headers=auth_headers,
    )
    assert response.status_code == 200
    assert response.json()["posted_at"]


def test_event_not_found(client, auth_headers):
    assert (
        client.get("/api/v1/events/999", headers=auth_headers).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/events/999/posted", headers=auth_headers
        ).status_code
        == 404
    )


def test_sync_conflict(client, auth_headers, monkeypatch):
    async def busy(*args, **kwargs):
        raise SyncBusyError("already running")

    monkeypatch.setattr("app.api.events.sync_events", busy)
    response = client.post("/api/v1/events/sync", headers=auth_headers)
    assert response.status_code == 409


def test_sync_all_failed_returns_502(client, auth_headers, monkeypatch):
    async def failed(*args, **kwargs):
        return SyncResult(
            run_id=1,
            status="failed",
            sources_ok=0,
            sources_failed=5,
            events_found=0,
            events_new=0,
            events_updated=0,
            errors=[SyncError("Indie TM", "down")],
        )

    monkeypatch.setattr("app.api.events.sync_events", failed)
    response = client.post("/api/v1/events/sync", headers=auth_headers)
    assert response.status_code == 502
    assert response.json()["status"] == "failed"


def test_unknown_source_returns_400(client, auth_headers):
    response = client.post(
        "/api/v1/events/sync?source=Does+Not+Exist",
        headers=auth_headers,
    )
    assert response.status_code == 400
