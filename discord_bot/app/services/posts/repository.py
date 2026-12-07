from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Mapping

from psycopg.types.json import Jsonb

from app.db import Database, utcnow
from app.services.posts.models import (
    ALLOWED_TRANSITIONS,
    InvalidPostTransition,
    PostActor,
    PostEventType,
    PostNotFound,
    PostStatus,
    validate_transition,
)

_TIMESTAMP_FIELDS = frozenset(
    {
        "shortlisted_at",
        "review_started_at",
        "ballot_deadline_at",
        "reminder_sent_at",
        "deadline_action_at",
        "closed_at",
        "selected_at",
        "body_generated_at",
        "published_at",
        "cancelled_at",
        "created_at",
    }
)

_DATE_FIELDS = frozenset({"period_start", "period_end"})

_UPDATABLE_FIELDS = frozenset(
    {
        "shortlist_message_id",
        "review_channel_id",
        "shortlist_run_id",
        "shortlist_mode",
        "shortlist_model",
        "shortlist_prompt_tokens",
        "shortlist_completion_tokens",
        "shortlisted_at",
        "review_started_at",
        "ballot_deadline_at",
        "ballot_extensions",
        "reminder_sent_at",
        "deadline_action_at",
        "closed_at",
        "selected_at",
        "body_intro",
        "body",
        "body_mode",
        "body_generated_at",
        "body_run_id",
        "body_model",
        "body_prompt_tokens",
        "body_completion_tokens",
        "published_message_id",
        "published_channel_id",
        "published_at",
        "cancelled_at",
        "cancel_reason",
        "error",
    }
)


def _as_datetime(value: Any) -> Any:
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    return value


def _serialize_post(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    post = dict(row)
    for field in _TIMESTAMP_FIELDS:
        value = post.get(field)
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            post[field] = value.astimezone(timezone.utc).isoformat(
                timespec="seconds"
            )
    for field in _DATE_FIELDS:
        value = post.get(field)
        if isinstance(value, date):
            post[field] = value.isoformat()
    return post


class PostRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def ensure_collecting_post(
        self,
        period_start: date,
        period_end: date,
        *,
        reason: str = "bootstrap",
    ) -> dict[str, Any]:
        with self.db.connection() as conn, conn:
            row = conn.execute(
                """
                INSERT INTO posts (status, period_start, period_end, created_at)
                VALUES ('collecting', %s, %s, %s)
                ON CONFLICT (status) WHERE status = 'collecting' DO NOTHING
                RETURNING *
                """,
                (period_start, period_end, utcnow()),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT * FROM posts WHERE status = 'collecting'"
                ).fetchone()
            else:
                conn.execute(
                    """
                    INSERT INTO post_events (
                        post_id, event, actor_type, actor_id, metadata,
                        created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        row["id"],
                        PostEventType.CREATED,
                        PostActor.SYSTEM,
                        None,
                        Jsonb(
                            {
                                "period_start": period_start.isoformat(),
                                "period_end": period_end.isoformat(),
                                "reason": reason,
                            }
                        ),
                        utcnow(),
                    ),
                )

        post = _serialize_post(row)
        if post is None:
            raise RuntimeError("Collecting Post disappeared during bootstrap")
        return post

    def get_post(self, post_id: int) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s",
                (post_id,),
            ).fetchone()
        return _serialize_post(row)

    def get_collecting_post(self) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE status = 'collecting'"
            ).fetchone()
        return _serialize_post(row)

    def count_by_status(self) -> dict[str, int]:
        counts = {status.value: 0 for status in PostStatus}
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS count FROM posts GROUP BY status"
            ).fetchall()
        for row in rows:
            counts[str(row["status"])] = int(row["count"])
        return counts

    def get_current_post(self) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM posts
                WHERE status IN ('review', 'collecting')
                ORDER BY
                    CASE status WHEN 'review' THEN 0 ELSE 1 END,
                    review_started_at DESC NULLS LAST,
                    id DESC
                LIMIT 1
                """
            ).fetchone()
        return _serialize_post(row)

    def attach_digest(self, post_id: int, digest_id: int) -> int:
        with self.db.connection() as conn, conn:
            cursor = conn.execute(
                """
                INSERT INTO post_items (post_id, news_item_id, decision, created_at)
                SELECT %s, id, 'pending', %s
                FROM news_items
                WHERE digest_id = %s
                ON CONFLICT (news_item_id) DO NOTHING
                """,
                (post_id, utcnow(), digest_id),
            )
            return int(cursor.rowcount)

    def locked_post_for_email(self, email_id: int) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                """
                SELECT p.*
                FROM posts p
                JOIN post_items pi ON pi.post_id = p.id
                JOIN news_items ni ON ni.id = pi.news_item_id
                JOIN digests d ON d.id = ni.digest_id
                WHERE d.email_id = %s AND p.status <> 'collecting'
                ORDER BY p.id ASC
                LIMIT 1
                """,
                (email_id,),
            ).fetchone()
        return _serialize_post(row)

    def transition(
        self,
        post_id: int,
        expected_status: PostStatus | str,
        new_status: PostStatus | str,
        fields: Mapping[str, Any] | None = None,
        *,
        event: PostEventType,
        actor_type: PostActor,
        actor_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        expected = PostStatus(expected_status)
        target = PostStatus(new_status)
        validate_transition(expected, target)

        updates = dict(fields or {})
        unknown = set(updates) - _UPDATABLE_FIELDS
        if unknown:
            raise ValueError(
                f"Cannot update Post fields: {', '.join(sorted(unknown))}"
            )

        assignments = ["status = %s"]
        params: list[Any] = [target]
        for name, value in updates.items():
            assignments.append(f"{name} = %s")
            params.append(_as_datetime(value) if name in _TIMESTAMP_FIELDS else value)
        params.extend([post_id, expected])

        with self.db.connection() as conn, conn:
            row = conn.execute(
                f"""
                UPDATE posts
                SET {", ".join(assignments)}
                WHERE id = %s AND status = %s
                RETURNING *
                """,
                params,
            ).fetchone()
            current = None
            if row is None:
                current = conn.execute(
                    "SELECT * FROM posts WHERE id = %s",
                    (post_id,),
                ).fetchone()
            else:
                conn.execute(
                    """
                    INSERT INTO post_events (
                        post_id, event, actor_type, actor_id, metadata,
                        created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        post_id,
                        event,
                        actor_type,
                        actor_id,
                        Jsonb(dict(metadata or {})),
                        utcnow(),
                    ),
                )

        post = _serialize_post(row)
        if post is not None:
            return post

        if current is None:
            raise PostNotFound(post_id)
        current_status = PostStatus(current["status"])
        raise InvalidPostTransition(
            current_status,
            ALLOWED_TRANSITIONS[current_status],
        )
