from __future__ import annotations

import asyncio
import json
import os
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.db import Database
from app.services.events import service as event_service
from app.services.events.normalize import BUCHAREST_TZ, normalize_items
from app.services.events.service import SyncBusyError, sync_events

FIXTURES = Path(__file__).parent / "fixtures" / "luma"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def calendar_entries() -> list[dict]:
    return load_fixture("calendar.json")["upcoming"]["entries"]


def user_hosted_entries() -> list[dict]:
    return load_fixture("user_hosted.json")["entries"]


def fixed_now() -> datetime:
    return datetime(2026, 10, 22, tzinfo=BUCHAREST_TZ)


def make_db(_tmp_path: Path | None = None) -> Database:
    return Database(os.environ["TEST_DATABASE_URL"])


def make_settings(_tmp_path: Path | None = None) -> Settings:
    return Settings(
        database_url=os.environ["TEST_DATABASE_URL"],
        ai_mode="mock",
        disable_processor=True,
        event_sync_timeout_seconds=1,
        log_level="WARNING",
    )


async def fake_fetch(source, client):
    if source.name == "Indie TM":
        return calendar_entries()
    if source.name == "Banat IT":
        return user_hosted_entries()
    return []


def test_normalize_calendar_events():
    events = normalize_items(calendar_entries(), "Indie TM", now=fixed_now())

    assert len(events) == 1
    event = events[0]
    assert event.luma_id == "evt-cal-ai"
    assert event.title == "Timișoara AI Meetup"
    assert event.start_at == "2099-11-12T20:00:00+02:00"
    assert event.url == "https://luma.com/events/timisoara-ai"
    assert event.organizer == "Indie TM"
    assert event.city == "Timișoara"
    assert event.latitude == pytest.approx(45.7489)
    assert event.hosts == [
        {
            "name": "Host One",
            "avatar_url": "https://example.com/host-one.png",
        }
    ]
    assert len(event.content_hash) == 64


def test_normalize_deduplicates_within_source():
    entries = calendar_entries()
    entries = [entries[0], entries[0]]
    events = normalize_items(entries, "Indie TM", now=fixed_now())
    assert len(events) == 1


def test_upsert_is_idempotent_and_updates_changes(tmp_path):
    db = make_db(tmp_path)
    event = normalize_items(calendar_entries(), "Indie TM", now=fixed_now())[0]

    assert db.upsert_events([event]) == (1, 0)
    stored, total = db.list_events()
    assert total == 1
    first_seen = stored[0]["first_seen_at"]

    assert db.upsert_events([event]) == (0, 0)
    stored, _ = db.list_events()
    assert stored[0]["first_seen_at"] == first_seen
    assert stored[0]["title"] == "Timișoara AI Meetup"

    changed = replace(
        event,
        title="Updated meetup",
        content_hash="changed-hash",
    )
    assert db.upsert_events([changed]) == (0, 1)
    stored, _ = db.list_events()
    assert stored[0]["title"] == "Updated meetup"
    assert stored[0]["first_seen_at"] == first_seen


def test_event_listing_filters_and_order(tmp_path):
    db = make_db(tmp_path)
    future = normalize_items(calendar_entries(), "Indie TM", now=fixed_now())[0]
    past = replace(
        future,
        luma_id="evt-past",
        title="Past event",
        start_at="2020-01-01T18:00:00+02:00",
        content_hash="past-hash",
    )
    db.upsert_events([future, past])

    upcoming, total = db.list_events()
    assert total == 1
    assert upcoming[0]["luma_id"] == "evt-cal-ai"

    all_events, total = db.list_events(include_past=True)
    assert total == 2
    assert [event["luma_id"] for event in all_events] == [
        "evt-past",
        "evt-cal-ai",
    ]

    filtered, total = db.list_events(source="Other")
    assert total == 0
    assert filtered == []


def test_mark_event_posted_is_idempotent(tmp_path):
    db = make_db(tmp_path)
    event = normalize_items(calendar_entries(), "Indie TM", now=fixed_now())[0]
    db.upsert_events([event])
    stored, _ = db.list_events()
    event_id = stored[0]["id"]

    posted, already = db.mark_event_posted(
        event_id,
        posted_at="2026-10-22T10:00:00+00:00",
        message_id="message-1",
        channel_id="channel-1",
    )
    assert posted is not None
    assert already is False
    assert posted["posted_at"] == "2026-10-22T10:00:00+00:00"
    assert posted["posted_message_id"] == "message-1"

    again, already = db.mark_event_posted(
        event_id,
        posted_at="2026-10-22T11:00:00+00:00",
        message_id="message-2",
        channel_id="channel-2",
    )
    assert again is not None
    assert already is True
    assert again["posted_at"] == "2026-10-22T10:00:00+00:00"
    assert again["posted_message_id"] == "message-1"

    unposted, total = db.list_events(unposted=True)
    assert total == 0
    assert unposted == []


def test_mark_missing_event_returns_none(tmp_path):
    db = make_db(tmp_path)
    event, already = db.mark_event_posted(999)
    assert event is None
    assert already is False


def test_sync_success_and_repeat(tmp_path, monkeypatch):
    monkeypatch.setattr(event_service, "fetch_source", fake_fetch)
    db = make_db(tmp_path)
    settings = make_settings(tmp_path)

    result = asyncio.run(sync_events(db, settings))

    assert result.status == "ok"
    assert result.sources_ok == 5
    assert result.sources_failed == 0
    assert result.events_found == 2
    assert result.events_new == 2
    assert result.events_updated == 0
    assert result.run_id is not None

    again = asyncio.run(sync_events(db, settings))
    assert again.status == "ok"
    assert again.events_found == 2
    assert again.events_new == 0
    assert again.events_updated == 0

    runs = db.list_sync_runs()
    assert [run["status"] for run in runs] == ["ok", "ok"]


def test_sync_partial_failure(tmp_path, monkeypatch):
    async def partial_fetch(source, client):
        if source.name == "ABQ.Institute":
            raise httpx.ConnectError("source unavailable")
        return await fake_fetch(source, client)

    monkeypatch.setattr(event_service, "fetch_source", partial_fetch)
    db = make_db(tmp_path)
    settings = make_settings(tmp_path)

    result = asyncio.run(sync_events(db, settings))

    assert result.status == "partial"
    assert result.sources_ok == 4
    assert result.sources_failed == 1
    assert result.events_found == 2
    assert result.errors[0].source == "ABQ.Institute"


def test_sync_all_sources_fail(tmp_path, monkeypatch):
    async def failing_fetch(source, client):
        raise RuntimeError("down")

    monkeypatch.setattr(event_service, "fetch_source", failing_fetch)
    db = make_db(tmp_path)
    settings = make_settings(tmp_path)

    result = asyncio.run(sync_events(db, settings))

    assert result.status == "failed"
    assert result.sources_ok == 0
    assert result.sources_failed == 5
    assert result.events_found == 0
    runs = db.list_sync_runs()
    assert runs[0]["status"] == "failed"


def test_sync_refuses_overlap(tmp_path, monkeypatch):
    monkeypatch.setattr(event_service, "fetch_source", fake_fetch)
    db = make_db(tmp_path)
    settings = make_settings(tmp_path)
    assert db.create_sync_run_if_idle(600) is not None

    with pytest.raises(SyncBusyError):
        asyncio.run(sync_events(db, settings))


def test_sync_dry_run_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(event_service, "fetch_source", fake_fetch)
    db = make_db(tmp_path)
    settings = make_settings(tmp_path)

    result = asyncio.run(sync_events(db, settings, dry_run=True))

    assert result.dry_run is True
    assert result.status == "ok"
    assert result.events_found == 2
    assert result.run_id is None
    assert db.list_events()[1] == 0
    assert db.list_sync_runs() == []


def test_sync_selected_source(tmp_path, monkeypatch):
    monkeypatch.setattr(event_service, "fetch_source", fake_fetch)
    db = make_db(tmp_path)
    settings = make_settings(tmp_path)

    result = asyncio.run(
        sync_events(db, settings, source_names={"Indie TM"})
    )

    assert result.sources_ok == 1
    assert result.events_found == 1


def test_sync_unknown_source(tmp_path):
    db = make_db(tmp_path)
    settings = make_settings(tmp_path)

    with pytest.raises(ValueError):
        asyncio.run(
            sync_events(db, settings, source_names={"Does Not Exist"})
        )
