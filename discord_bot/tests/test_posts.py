from __future__ import annotations

from datetime import date, datetime, timezone

import psycopg
import pytest

from app.config import Settings
from app.db import Database
from app.services.posts import (
    InvalidPostTransition,
    PostActor,
    PostEventType,
    PostLifecycle,
    PostRepository,
    PostStatus,
    current_week_period,
    next_week_period,
)

ITEMS = [
    {
        "title": "First story",
        "summary": "First summary",
        "url": "https://example.com/first?utm_source=newsletter",
        "canonical_url": "https://example.com/first",
        "tags": ["ai"],
    },
    {
        "title": "Second story",
        "summary": "Second summary",
        "url": "https://example.com/second",
        "canonical_url": "https://example.com/second",
        "tags": [],
    },
]


def build_lifecycle(postgres_url: str, settings: Settings) -> PostLifecycle:
    return PostLifecycle(PostRepository(Database(postgres_url)), settings)


def insert_digest(
    db: Database,
    *,
    message_id: str = "<weekly-post@example.com>",
) -> tuple[int, int]:
    email_id, _ = db.insert_email(
        message_id=message_id,
        envelope_from="newsletter@example.com",
        envelope_to="news@local.test",
        subject="Weekly newsletter",
        received_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        raw_size=128,
        raw_mime=b"raw message",
    )
    digest_id = db.save_digest(
        email_id=email_id,
        overview="Weekly overview",
        model="mock",
        prompt_tokens=10,
        completion_tokens=5,
        items=ITEMS,
    )
    return email_id, digest_id


def test_bootstrap_creates_exactly_one_collecting_post(
    postgres_url,
    settings,
):
    db = Database(postgres_url)
    lifecycle = build_lifecycle(postgres_url, settings)

    post = lifecycle.ensure_collecting_post()
    again = lifecycle.ensure_collecting_post()

    start, end = current_week_period(
        datetime.now(timezone.utc),
        settings.week_timezone,
        settings.week_start_day,
    )
    assert post["id"] == again["id"]
    assert post["status"] == "collecting"
    assert post["period_start"] == start.isoformat()
    assert post["period_end"] == end.isoformat()
    assert post["shortlist_prompt_tokens"] == 0
    assert isinstance(post["created_at"], str)
    assert post["created_at"].endswith("+00:00")

    with db.connection() as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS count FROM posts WHERE status = 'collecting'"
        ).fetchone()
    assert int(count["count"]) == 1


def test_database_rejects_a_second_collecting_post(postgres_url, settings):
    lifecycle = build_lifecycle(postgres_url, settings)
    lifecycle.ensure_collecting_post()

    with pytest.raises(psycopg.errors.UniqueViolation):
        with psycopg.connect(postgres_url) as conn, conn:
            conn.execute(
                """
                INSERT INTO posts (status, period_start, period_end, created_at)
                VALUES ('collecting', %s, %s, %s)
                """,
                (date(2026, 12, 7), date(2026, 12, 13), datetime.now(timezone.utc)),
            )


def test_attach_digest_creates_pending_items_and_is_idempotent(
    postgres_url,
    settings,
):
    db = Database(postgres_url)
    lifecycle = build_lifecycle(postgres_url, settings)
    post = lifecycle.ensure_collecting_post()
    _, digest_id = insert_digest(db)

    assert lifecycle.attach_digest(digest_id) == 2
    assert lifecycle.attach_digest(digest_id) == 0

    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT post_id, news_item_id, decision, rank, position
            FROM post_items
            ORDER BY news_item_id ASC
            """
        ).fetchall()
    assert len(rows) == 2
    assert {int(row["post_id"]) for row in rows} == {post["id"]}
    assert {row["decision"] for row in rows} == {"pending"}
    assert {row["rank"] for row in rows} == {None}
    assert {row["position"] for row in rows} == {None}


def test_post_events_accept_scheduler_actor(postgres_url, settings):
    db = Database(postgres_url)
    lifecycle = build_lifecycle(postgres_url, settings)
    post = lifecycle.ensure_collecting_post()

    with db.connection() as conn, conn:
        cursor = conn.execute(
            """
            INSERT INTO post_events (post_id, event, actor_type, metadata, created_at)
            VALUES (%s, 'created', 'scheduler', '{}'::jsonb, %s)
            """,
            (post["id"], datetime.now(timezone.utc)),
        )
    assert cursor.rowcount == 1


def test_next_collecting_post_follows_the_reviewed_week(postgres_url, settings):
    lifecycle = build_lifecycle(postgres_url, settings)
    fixed = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)

    collecting = lifecycle.ensure_collecting_post(fixed)
    review = lifecycle.transition(
        collecting["id"],
        PostStatus.REVIEW,
        expected_status=PostStatus.COLLECTING,
        event=PostEventType.SHORTLISTED,
        actor_type=PostActor.ADMIN,
        actor_id="admin-1",
    )
    nxt = lifecycle.create_next_collecting_post(review, fixed)

    expected_start, expected_end = next_week_period(
        date(2026, 11, 30),
        fixed,
        settings.week_timezone,
        settings.week_start_day,
    )
    assert review["status"] == "review"
    assert nxt["status"] == "collecting"
    assert nxt["id"] != collecting["id"]
    assert nxt["period_start"] == expected_start.isoformat()
    assert nxt["period_end"] == expected_end.isoformat()


def test_create_next_collecting_post_requires_review(postgres_url, settings):
    lifecycle = build_lifecycle(postgres_url, settings)
    collecting = lifecycle.ensure_collecting_post()

    with pytest.raises(InvalidPostTransition):
        lifecycle.create_next_collecting_post(collecting)


def test_startup_through_test_client_creates_a_post(client, settings):
    post = client.app.state.post_repository.get_collecting_post()

    start, end = current_week_period(
        datetime.now(timezone.utc),
        settings.week_timezone,
        settings.week_start_day,
    )
    assert post is not None
    assert post["status"] == "collecting"
    assert post["period_start"] == start.isoformat()
    assert post["period_end"] == end.isoformat()
    assert client.app.state.post_lifecycle is not None


def test_reprocess_blocked_when_post_left_collecting(
    client,
    auth_headers,
    postgres_url,
):
    db = Database(postgres_url)
    lifecycle = client.app.state.post_lifecycle
    post = client.app.state.post_repository.get_collecting_post()
    email_id, digest_id = insert_digest(db)
    lifecycle.attach_digest(digest_id)
    db.mark_processed(email_id)
    lifecycle.transition(
        post["id"],
        PostStatus.REVIEW,
        event=PostEventType.SHORTLISTED,
        actor_type=PostActor.ADMIN,
    )

    response = client.post(
        f"/api/v1/emails/{email_id}/reprocess",
        headers=auth_headers,
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "invalid_state"
    assert detail["context"] == {
        "reason": "post_locked",
        "post_id": post["id"],
        "post_status": "review",
    }
    assert db.get_email(email_id)["status"] == "processed"
    digest = db.get_digest_for_email(email_id)
    assert digest is not None
    assert digest["id"] == digest_id
    assert len(digest["items"]) == 2


def test_reprocess_allowed_while_post_is_collecting(
    client,
    auth_headers,
    postgres_url,
):
    db = Database(postgres_url)
    email_id, digest_id = insert_digest(db)
    client.app.state.post_lifecycle.attach_digest(digest_id)
    db.mark_processed(email_id)

    response = client.post(
        f"/api/v1/emails/{email_id}/reprocess",
        headers=auth_headers,
    )

    assert response.status_code == 202
    assert response.json() == {"email_id": email_id, "status": "queued"}
    assert db.get_digest_for_email(email_id) is None
    assert db.get_email(email_id)["status"] == "queued"


def test_invalid_transition_is_rejected(postgres_url, settings):
    lifecycle = build_lifecycle(postgres_url, settings)
    post = lifecycle.ensure_collecting_post()

    with pytest.raises(InvalidPostTransition) as excinfo:
        lifecycle.transition(
            post["id"],
            PostStatus.PUBLISHED,
            event=PostEventType.PUBLISHED,
            actor_type=PostActor.ADMIN,
        )

    assert excinfo.value.current_status == PostStatus.COLLECTING
    assert lifecycle.repository.get_post(post["id"])["status"] == "collecting"


def test_stale_expected_status_reports_the_actual_status(postgres_url, settings):
    lifecycle = build_lifecycle(postgres_url, settings)
    post = lifecycle.ensure_collecting_post()
    lifecycle.transition(
        post["id"],
        PostStatus.REVIEW,
        event=PostEventType.SHORTLISTED,
        actor_type=PostActor.ADMIN,
    )

    with pytest.raises(InvalidPostTransition) as excinfo:
        lifecycle.repository.transition(
            post["id"],
            PostStatus.COLLECTING,
            PostStatus.REVIEW,
            event=PostEventType.SHORTLISTED,
            actor_type=PostActor.ADMIN,
        )

    assert excinfo.value.current_status == PostStatus.REVIEW
    assert excinfo.value.allowed_statuses == frozenset(
        {PostStatus.REVIEW, PostStatus.SELECTED, PostStatus.CANCELLED}
    )


def test_transition_rejects_protected_fields(postgres_url, settings):
    lifecycle = build_lifecycle(postgres_url, settings)
    post = lifecycle.ensure_collecting_post()

    with pytest.raises(ValueError):
        lifecycle.transition(
            post["id"],
            PostStatus.REVIEW,
            expected_status=PostStatus.COLLECTING,
            event=PostEventType.SHORTLISTED,
            actor_type=PostActor.ADMIN,
            status="review",
        )
