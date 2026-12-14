from __future__ import annotations

import logging
from datetime import datetime, timezone

import pytest

from app.db import Database
from app.log_config import request_id_var
from app.services.posts import (
    PostActor,
    PostEventType,
    PostLifecycle,
    PostRepository,
    PostStatus,
)


def build_lifecycle(postgres_url: str, settings) -> PostLifecycle:
    return PostLifecycle(PostRepository(Database(postgres_url)), settings)


def events_for(db: Database, post_id: int) -> list[dict]:
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM post_events
            WHERE post_id = %s
            ORDER BY id ASC
            """,
            (post_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def test_bootstrap_writes_one_created_event(postgres_url, settings):
    db = Database(postgres_url)
    lifecycle = build_lifecycle(postgres_url, settings)

    post = lifecycle.ensure_collecting_post()
    lifecycle.ensure_collecting_post()

    events = events_for(db, post["id"])
    assert len(events) == 1
    assert events[0]["event"] == "created"
    assert events[0]["actor_type"] == "system"
    assert events[0]["actor_id"] is None
    assert events[0]["metadata"]["reason"] == "bootstrap"
    assert events[0]["metadata"]["period_start"] == post["period_start"]
    assert events[0]["metadata"]["period_end"] == post["period_end"]


def test_next_post_writes_next_week_event(postgres_url, settings):
    db = Database(postgres_url)
    lifecycle = build_lifecycle(postgres_url, settings)
    fixed = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)

    collecting = lifecycle.ensure_collecting_post(fixed)
    review = lifecycle.transition(
        collecting["id"],
        PostStatus.REVIEW,
        expected_status=PostStatus.COLLECTING,
        event=PostEventType.SHORTLISTED,
        actor_type=PostActor.ADMIN,
    )
    next_post = lifecycle.create_next_collecting_post(review, fixed)

    events = events_for(db, next_post["id"])
    assert [event["event"] for event in events] == ["created"]
    assert events[0]["metadata"]["reason"] == "next_week"


def test_transition_writes_event_with_actor_and_metadata(postgres_url, settings):
    db = Database(postgres_url)
    lifecycle = build_lifecycle(postgres_url, settings)
    post = lifecycle.ensure_collecting_post()

    lifecycle.transition(
        post["id"],
        PostStatus.REVIEW,
        expected_status=PostStatus.COLLECTING,
        event=PostEventType.SHORTLISTED,
        actor_type=PostActor.ADMIN,
        actor_id="123456789012345678",
        metadata={"run_id": 7, "candidate_count": 10},
    )

    events = [
        event
        for event in events_for(db, post["id"])
        if event["event"] == "shortlisted"
    ]
    assert len(events) == 1
    assert events[0]["actor_type"] == "admin"
    assert events[0]["actor_id"] == "123456789012345678"
    assert events[0]["metadata"] == {"run_id": 7, "candidate_count": 10}


def test_event_insert_failure_rolls_back_the_status_update(
    postgres_url,
    settings,
):
    lifecycle = build_lifecycle(postgres_url, settings)
    post = lifecycle.ensure_collecting_post()

    with pytest.raises(Exception):
        lifecycle.transition(
            post["id"],
            PostStatus.REVIEW,
            expected_status=PostStatus.COLLECTING,
            event=PostEventType.SHORTLISTED,
            actor_type=PostActor.ADMIN,
            metadata={"bad": object()},
        )

    assert lifecycle.repository.get_post(post["id"])["status"] == "collecting"


def test_transition_logs_structured_fields(postgres_url, settings, caplog):
    lifecycle = build_lifecycle(postgres_url, settings)
    post = lifecycle.ensure_collecting_post()

    with caplog.at_level(
        logging.INFO,
        logger="app.services.posts.lifecycle",
    ):
        lifecycle.transition(
            post["id"],
            PostStatus.REVIEW,
            expected_status=PostStatus.COLLECTING,
            event=PostEventType.SHORTLISTED,
            actor_type=PostActor.ADMIN,
            actor_id="admin-9",
        )

    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "post_transition"
    ]
    assert records
    fields = records[-1].fields
    assert fields["post_id"] == post["id"]
    assert fields["status"] == "review"
    assert fields["action"] == "shortlisted"
    assert fields["actor_type"] == "admin"
    assert fields["actor_id"] == "admin-9"
    assert fields["outcome"] == "ok"
    assert fields["duration_ms"] >= 0
    assert fields["request_id"] == "-"


def test_transition_log_includes_the_request_id(postgres_url, settings, caplog):
    lifecycle = build_lifecycle(postgres_url, settings)
    post = lifecycle.ensure_collecting_post()

    token = request_id_var.set("req-transition")
    try:
        with caplog.at_level(
            logging.INFO,
            logger="app.services.posts.lifecycle",
        ):
            lifecycle.transition(
                post["id"],
                PostStatus.REVIEW,
                expected_status=PostStatus.COLLECTING,
                event=PostEventType.SHORTLISTED,
                actor_type=PostActor.ADMIN,
            )
    finally:
        request_id_var.reset(token)

    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "post_transition"
    ]
    assert records[-1].fields["request_id"] == "req-transition"


def test_transition_records_failed_event_on_unexpected_error(
    postgres_url,
    settings,
    monkeypatch,
    caplog,
):
    db = Database(postgres_url)
    lifecycle = build_lifecycle(postgres_url, settings)
    post = lifecycle.ensure_collecting_post()

    def boom(*args, **kwargs):
        raise RuntimeError("db exploded")

    monkeypatch.setattr(lifecycle.repository, "transition", boom)

    token = request_id_var.set("req-failed")
    try:
        with caplog.at_level(
            logging.INFO,
            logger="app.services.posts.lifecycle",
        ):
            with pytest.raises(RuntimeError, match="db exploded"):
                lifecycle.transition(
                    post["id"],
                    PostStatus.REVIEW,
                    expected_status=PostStatus.COLLECTING,
                    event=PostEventType.SHORTLISTED,
                    actor_type=PostActor.ADMIN,
                    actor_id="admin-1",
                )
    finally:
        request_id_var.reset(token)

    failed = [
        event for event in events_for(db, post["id"]) if event["event"] == "failed"
    ]
    assert len(failed) == 1
    assert failed[0]["actor_type"] == "admin"
    assert failed[0]["actor_id"] == "admin-1"
    assert failed[0]["metadata"] == {
        "action": "shortlisted",
        "error": "db exploded",
        "request_id": "req-failed",
    }
    assert lifecycle.repository.get_post(post["id"])["status"] == "collecting"

    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "post_transition"
    ]
    assert records[-1].fields["status"] == "unknown"
    assert records[-1].fields["outcome"] == "error"
    assert records[-1].fields["request_id"] == "req-failed"


def test_record_failure_ignores_a_missing_post(postgres_url, settings):
    db = Database(postgres_url)
    lifecycle = build_lifecycle(postgres_url, settings)

    lifecycle.repository.record_failure(
        999999,
        action="closed",
        actor_type=PostActor.SYSTEM,
        actor_id=None,
        error="missing",
        request_id="req-missing",
    )

    with db.connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS count FROM post_events WHERE post_id = %s",
            (999999,),
        ).fetchone()
    assert row["count"] == 0


def test_healthz_reports_post_counts_and_active_post(client):
    lifecycle = client.app.state.post_lifecycle
    collecting = client.app.state.post_repository.get_collecting_post()

    review = lifecycle.transition(
        collecting["id"],
        PostStatus.REVIEW,
        expected_status=PostStatus.COLLECTING,
        event=PostEventType.SHORTLISTED,
        actor_type=PostActor.ADMIN,
    )
    next_post = lifecycle.create_next_collecting_post(review)

    response = client.get("/healthz")
    body = response.json()

    assert response.status_code == 200
    assert set(body["posts"]) == {
        "collecting",
        "review",
        "selected",
        "ready",
        "published",
        "cancelled",
    }
    assert body["posts"]["collecting"] == 1
    assert body["posts"]["review"] == 1
    assert body["posts"]["published"] == 0
    assert body["active_post_id"] == review["id"]
    assert next_post["id"] != review["id"]
