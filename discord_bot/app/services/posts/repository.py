from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping

from psycopg.types.json import Jsonb

from app.db import Database, utcnow
from app.services.posts.models import (
    ALLOWED_TRANSITIONS,
    AlreadyPublished,
    BallotClosed,
    BallotValidationError,
    ExtensionLimitReached,
    InvalidPostTransition,
    NoQuorum,
    PostActor,
    PostDecision,
    PostEventType,
    PostNotFound,
    PostStatus,
    ReviewMessageConflict,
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


def _iso_datetime(value: Any) -> Any:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat(timespec="seconds")
    return value


def _serialize_post(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    post = dict(row)
    for field in _TIMESTAMP_FIELDS:
        post[field] = _iso_datetime(post.get(field))
    for field in _DATE_FIELDS:
        value = post.get(field)
        if isinstance(value, date):
            post[field] = value.isoformat()
    return post


def _serialize_run(row: Mapping[str, Any]) -> dict[str, Any]:
    run = dict(row)
    run.pop("post_id", None)
    run["created_at"] = _iso_datetime(run.get("created_at"))
    return run


def _serialize_candidate(row: Mapping[str, Any]) -> dict[str, Any]:
    candidate = dict(row)
    tags = candidate.get("tags")
    if not isinstance(tags, list):
        candidate["tags"] = json.loads(tags or "[]")
    candidate["item_date"] = _iso_datetime(candidate.get("item_date"))
    candidate["vote_count"] = int(candidate.get("vote_count") or 0)
    return candidate


def _serialize_body_item(row: Mapping[str, Any]) -> dict[str, Any]:
    item = dict(row)
    tags = item.get("tags")
    if not isinstance(tags, list):
        item["tags"] = json.loads(tags or "[]")
    item["item_date"] = _iso_datetime(item.get("item_date"))
    return item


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

    def list_post_items(self, post_id: int) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT pi.id AS post_item_id, pi.news_item_id,
                       ni.title, ni.summary, ni.url, ni.canonical_url,
                       ni.tags, ni.created_at AS item_date,
                       COALESCE(NULLIF(e.subject, ''), e.envelope_from) AS source
                FROM post_items pi
                JOIN news_items ni ON ni.id = pi.news_item_id
                JOIN digests d ON d.id = ni.digest_id
                JOIN emails e ON e.id = d.email_id
                WHERE pi.post_id = %s
                ORDER BY ni.created_at ASC, pi.id ASC
                """,
                (post_id,),
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            tags = item.get("tags")
            item["tags"] = tags if isinstance(tags, list) else json.loads(tags or "[]")
            items.append(item)
        return items

    def get_post_detail(self, post_id: int) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s",
                (post_id,),
            ).fetchone()
            if row is None:
                return None
            counts = {decision.value: 0 for decision in PostDecision}
            count_rows = conn.execute(
                """
                SELECT decision, COUNT(*) AS count
                FROM post_items
                WHERE post_id = %s
                GROUP BY decision
                """,
                (post_id,),
            ).fetchall()
            for count_row in count_rows:
                counts[str(count_row["decision"])] = int(count_row["count"])
            ballot_row = conn.execute(
                "SELECT COUNT(*) AS count FROM post_ballots WHERE post_id = %s",
                (post_id,),
            ).fetchone()

        post = _serialize_post(row)
        if post is None:
            return None
        post["item_counts"] = counts
        post["ballot_count"] = int(ballot_row["count"]) if ballot_row else 0
        return post

    def list_candidates(
        self,
        post_id: int,
        decisions: tuple[str, ...] = (PostDecision.SHORTLISTED,),
    ) -> list[dict[str, Any]]:
        values = [str(decision) for decision in decisions]
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT pi.id AS post_item_id, pi.rank, pi.position,
                       pi.decision,
                       pi.title_snapshot AS title,
                       pi.summary_snapshot AS summary,
                       pi.url_snapshot AS url,
                       pi.canonical_url_snapshot AS canonical_url,
                       pi.tags_snapshot AS tags,
                       pi.source_snapshot AS source,
                       pi.item_date_snapshot AS item_date,
                       (
                           SELECT COUNT(DISTINCT pbi.ballot_id)
                           FROM post_ballot_items pbi
                           WHERE pbi.post_item_id = pi.id
                       ) AS vote_count
                FROM post_items pi
                WHERE pi.post_id = %s AND pi.decision = ANY(%s)
                ORDER BY pi.rank ASC NULLS LAST, pi.id ASC
                """,
                (post_id, values),
            ).fetchall()
        return [_serialize_candidate(row) for row in rows]

    def get_results(self, post_id: int) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s",
                (post_id,),
            ).fetchone()
            if row is None:
                return None

            ballot_rows = conn.execute(
                """
                SELECT id, user_id, created_at, updated_at
                FROM post_ballots
                WHERE post_id = %s
                ORDER BY user_id ASC
                """,
                (post_id,),
            ).fetchall()
            pick_rows = conn.execute(
                """
                SELECT pbi.ballot_id, pbi.post_item_id
                FROM post_ballot_items pbi
                JOIN post_ballots pb ON pb.id = pbi.ballot_id
                WHERE pb.post_id = %s
                ORDER BY pbi.ballot_id ASC, pbi.post_item_id ASC
                """,
                (post_id,),
            ).fetchall()
            picks: dict[int, list[int]] = {}
            for pick in pick_rows:
                picks.setdefault(int(pick["ballot_id"]), []).append(
                    int(pick["post_item_id"])
                )

            item_rows = conn.execute(
                """
                SELECT pi.id AS post_item_id, pi.rank, pi.decision,
                       pi.position,
                       COALESCE(pi.title_snapshot, ni.title) AS title,
                       COALESCE(pi.url_snapshot, ni.url) AS url,
                       (
                           SELECT COUNT(DISTINCT pbi.ballot_id)
                           FROM post_ballot_items pbi
                           WHERE pbi.post_item_id = pi.id
                       ) AS vote_count
                FROM post_items pi
                JOIN news_items ni ON ni.id = pi.news_item_id
                WHERE pi.post_id = %s
                ORDER BY
                    CASE pi.decision
                        WHEN 'pending' THEN 0
                        WHEN 'shortlisted' THEN 1
                        WHEN 'selected' THEN 2
                        WHEN 'not_chosen' THEN 3
                        WHEN 'filtered_out' THEN 4
                        WHEN 'duplicate' THEN 5
                        ELSE 6
                    END,
                    pi.rank ASC NULLS LAST,
                    pi.id ASC
                """,
                (post_id,),
            ).fetchall()

        ballots = [
            {
                "user_id": ballot["user_id"],
                "post_item_ids": picks.get(int(ballot["id"]), []),
                "created_at": _iso_datetime(ballot["created_at"]),
                "updated_at": _iso_datetime(ballot["updated_at"]),
            }
            for ballot in ballot_rows
        ]
        items = [
            {
                "post_item_id": int(item["post_item_id"]),
                "rank": item["rank"],
                "decision": item["decision"],
                "position": item["position"],
                "vote_count": int(item["vote_count"] or 0),
                "title": item["title"],
                "url": item["url"],
            }
            for item in item_rows
        ]
        return {
            "post_id": post_id,
            "status": row["status"],
            "ballot_count": len(ballots),
            "ballots": ballots,
            "items": items,
        }

    def list_body_items(self, post_id: int) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT pi.id AS post_item_id, pi.position,
                       pi.title_snapshot AS title,
                       pi.summary_snapshot AS summary,
                       pi.blurb,
                       pi.url_snapshot AS url,
                       pi.canonical_url_snapshot AS canonical_url,
                       pi.tags_snapshot AS tags,
                       pi.source_snapshot AS source,
                       pi.item_date_snapshot AS item_date
                FROM post_items pi
                WHERE pi.post_id = %s AND pi.decision = 'selected'
                ORDER BY pi.position ASC NULLS LAST, pi.id ASC
                """,
                (post_id,),
            ).fetchall()
        return [_serialize_body_item(row) for row in rows]

    def apply_shortlist(
        self,
        post_id: int,
        *,
        expected_status: PostStatus | str,
        new_status: PostStatus | str,
        run: Mapping[str, Any],
        decisions: list[Mapping[str, Any]],
        actor_type: PostActor,
        actor_id: str | None,
        regenerated: bool,
        candidate_count: int,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        expected = PostStatus(expected_status)
        target = PostStatus(new_status)
        validate_transition(expected, target)
        now = utcnow()

        with self.db.connection() as conn, conn:
            inserted = conn.execute(
                """
                INSERT INTO post_shortlist_runs (
                    post_id, mode, model, prompt_version, batch_size,
                    batch_count, item_count, prompt_tokens, completion_tokens,
                    error, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    post_id,
                    run["mode"],
                    run.get("model"),
                    run["prompt_version"],
                    run.get("batch_size", 0),
                    run.get("batch_count", 0),
                    run.get("item_count", 0),
                    run.get("prompt_tokens", 0),
                    run.get("completion_tokens", 0),
                    run.get("error"),
                    now,
                ),
            ).fetchone()
            if inserted is None:
                raise RuntimeError("Shortlist run insert did not return a row")
            run_row = _serialize_run(inserted)
            run_id = int(inserted["id"])

            row = conn.execute(
                """
                UPDATE posts
                SET status = %s, shortlist_run_id = %s, shortlist_mode = %s,
                    shortlist_model = %s, shortlist_prompt_tokens = %s,
                    shortlist_completion_tokens = %s, shortlisted_at = %s
                WHERE id = %s AND status = %s
                  AND shortlist_message_id IS NULL
                RETURNING *
                """,
                (
                    target,
                    run_id,
                    run["mode"],
                    run.get("model"),
                    run.get("prompt_tokens", 0),
                    run.get("completion_tokens", 0),
                    now,
                    post_id,
                    expected,
                ),
            ).fetchone()
            if row is None:
                current = conn.execute(
                    "SELECT * FROM posts WHERE id = %s",
                    (post_id,),
                ).fetchone()
                if current is None:
                    raise PostNotFound(post_id)
                current_status = PostStatus(current["status"])
                allowed = ALLOWED_TRANSITIONS[current_status]
                if (
                    current_status is PostStatus.REVIEW
                    and current["shortlist_message_id"] is not None
                ):
                    allowed = frozenset()
                raise InvalidPostTransition(current_status, allowed)

            conn.execute(
                """
                UPDATE post_items
                SET decision = 'pending', rank = NULL, duplicate_of_id = NULL,
                    decision_reason = NULL, title_snapshot = NULL,
                    summary_snapshot = NULL, url_snapshot = NULL,
                    canonical_url_snapshot = NULL, tags_snapshot = NULL,
                    source_snapshot = NULL, item_date_snapshot = NULL,
                    decided_at = NULL
                WHERE post_id = %s
                """,
                (post_id,),
            )

            with conn.cursor() as cursor:
                cursor.executemany(
                    """
                    UPDATE post_items
                    SET decision = %s, rank = %s, duplicate_of_id = %s,
                        decision_reason = %s, title_snapshot = %s,
                        summary_snapshot = %s, url_snapshot = %s,
                        canonical_url_snapshot = %s, tags_snapshot = %s,
                        source_snapshot = %s, item_date_snapshot = %s,
                        decided_at = %s
                    WHERE id = %s AND post_id = %s
                    """,
                    [
                        (
                            decision["decision"],
                            decision.get("rank"),
                            decision.get("duplicate_of_id"),
                            decision.get("decision_reason"),
                            decision["title_snapshot"],
                            decision["summary_snapshot"],
                            decision["url_snapshot"],
                            decision["canonical_url_snapshot"],
                            Jsonb(decision["tags_snapshot"]),
                            decision["source_snapshot"],
                            decision["item_date_snapshot"],
                            now,
                            decision["post_item_id"],
                            post_id,
                        )
                        for decision in decisions
                    ],
                )

            conn.execute(
                """
                INSERT INTO post_events (
                    post_id, event, actor_type, actor_id, metadata, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    post_id,
                    PostEventType.SHORTLISTED,
                    actor_type,
                    actor_id,
                    Jsonb(
                        {
                            "run_id": run_id,
                            "mode": run["mode"],
                            "candidate_count": candidate_count,
                            "regenerated": regenerated,
                        }
                    ),
                    now,
                ),
            )

        post = _serialize_post(row)
        if post is None:
            raise RuntimeError("Shortlist update returned no Post")
        return post, run_row

    def insert_failed_shortlist_run(
        self,
        post_id: int,
        *,
        mode: str,
        model: str | None,
        prompt_version: str,
        batch_size: int,
        batch_count: int,
        item_count: int,
        prompt_tokens: int,
        completion_tokens: int,
        error: str,
    ) -> int:
        with self.db.connection() as conn, conn:
            row = conn.execute(
                """
                INSERT INTO post_shortlist_runs (
                    post_id, mode, model, prompt_version, batch_size,
                    batch_count, item_count, prompt_tokens, completion_tokens,
                    error, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    post_id,
                    mode,
                    model,
                    prompt_version,
                    batch_size,
                    batch_count,
                    item_count,
                    prompt_tokens,
                    completion_tokens,
                    error,
                    utcnow(),
                ),
            ).fetchone()
        if row is None:
            raise RuntimeError("Failed shortlist run insert did not return an id")
        return int(row["id"])

    def record_review_message(
        self,
        post_id: int,
        *,
        message_id: str,
        channel_id: str,
        ballot_window_hours: int,
        actor_type: PostActor,
        actor_id: str | None,
    ) -> tuple[dict[str, Any], bool]:
        now = utcnow()
        with self.db.connection() as conn, conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s FOR UPDATE",
                (post_id,),
            ).fetchone()
            if row is None:
                raise PostNotFound(post_id)

            status = PostStatus(row["status"])
            if status is not PostStatus.REVIEW:
                raise InvalidPostTransition(
                    status,
                    frozenset({PostStatus.REVIEW}),
                )

            stored_message_id = row["shortlist_message_id"]
            stored_channel_id = row["review_channel_id"]
            if stored_message_id is not None:
                if (
                    stored_message_id == message_id
                    and stored_channel_id == channel_id
                ):
                    post = _serialize_post(row)
                    if post is None:
                        raise RuntimeError("Locked Post disappeared")
                    return post, True
                raise ReviewMessageConflict(
                    str(stored_message_id),
                    stored_channel_id,
                )

            deadline = now + timedelta(hours=ballot_window_hours)
            updated = conn.execute(
                """
                UPDATE posts
                SET shortlist_message_id = %s, review_channel_id = %s,
                    review_started_at = %s, ballot_deadline_at = %s
                WHERE id = %s
                RETURNING *
                """,
                (message_id, channel_id, now, deadline, post_id),
            ).fetchone()
            if updated is None:
                raise PostNotFound(post_id)

            conn.execute(
                """
                INSERT INTO post_events (
                    post_id, event, actor_type, actor_id, metadata, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    post_id,
                    PostEventType.REVIEW_POSTED,
                    actor_type,
                    actor_id,
                    Jsonb(
                        {
                            "message_id": message_id,
                            "channel_id": channel_id,
                            "ballot_deadline_at": _iso_datetime(deadline),
                        }
                    ),
                    now,
                ),
            )

        post = _serialize_post(updated)
        if post is None:
            raise RuntimeError("Review message update returned no Post")
        return post, False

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

    def record_failure(
        self,
        post_id: int,
        *,
        action: str,
        actor_type: PostActor,
        actor_id: str | None,
        error: str,
        request_id: str | None = None,
    ) -> None:
        metadata: dict[str, Any] = {"action": action, "error": error}
        if request_id:
            metadata["request_id"] = request_id
        with self.db.connection() as conn, conn:
            exists = conn.execute(
                "SELECT 1 FROM posts WHERE id = %s",
                (post_id,),
            ).fetchone()
            if exists is None:
                return
            conn.execute(
                """
                INSERT INTO post_events (
                    post_id, event, actor_type, actor_id, metadata, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    post_id,
                    PostEventType.FAILED,
                    actor_type,
                    actor_id,
                    Jsonb(metadata),
                    utcnow(),
                ),
            )

    @staticmethod
    def _ballot_count(conn, post_id: int) -> int:
        row = conn.execute(
            "SELECT COUNT(*) AS count FROM post_ballots WHERE post_id = %s",
            (post_id,),
        ).fetchone()
        return int(row["count"]) if row else 0

    @staticmethod
    def _ballot_counts(conn, post_id: int) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT pi.id AS post_item_id,
                   (
                       SELECT COUNT(DISTINCT pbi.ballot_id)
                       FROM post_ballot_items pbi
                       WHERE pbi.post_item_id = pi.id
                   ) AS vote_count
            FROM post_items pi
            WHERE pi.post_id = %s AND pi.decision = 'shortlisted'
            ORDER BY pi.rank ASC NULLS LAST, pi.id ASC
            """,
            (post_id,),
        ).fetchall()
        return [
            {
                "post_item_id": int(row["post_item_id"]),
                "vote_count": int(row["vote_count"] or 0),
            }
            for row in rows
        ]

    @staticmethod
    def _selected_items(conn, post_id: int) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT pi.id AS post_item_id, pi.position, pi.rank,
                   pi.title_snapshot AS title,
                   pi.summary_snapshot AS summary,
                   pi.url_snapshot AS url,
                   pi.canonical_url_snapshot AS canonical_url,
                   pi.tags_snapshot AS tags,
                   pi.source_snapshot AS source,
                   pi.item_date_snapshot AS item_date,
                   (
                       SELECT COUNT(DISTINCT pbi.ballot_id)
                       FROM post_ballot_items pbi
                       WHERE pbi.post_item_id = pi.id
                   ) AS vote_count
            FROM post_items pi
            WHERE pi.post_id = %s AND pi.decision = 'selected'
            ORDER BY pi.position ASC NULLS LAST, pi.id ASC
            """,
            (post_id,),
        ).fetchall()
        items = []
        for row in rows:
            item = _serialize_candidate(row)
            items.append(
                {
                    "post_item_id": int(item["post_item_id"]),
                    "position": item["position"],
                    "rank": item["rank"],
                    "vote_count": item["vote_count"],
                    "title": item["title"],
                    "summary": item["summary"],
                    "url": item["url"],
                    "canonical_url": item["canonical_url"],
                    "tags": item["tags"],
                    "source": item["source"],
                    "item_date": item["item_date"],
                }
            )
        return items

    @staticmethod
    def _not_chosen_ids(conn, post_id: int) -> list[int]:
        rows = conn.execute(
            """
            SELECT id FROM post_items
            WHERE post_id = %s AND decision = 'not_chosen'
            ORDER BY id ASC
            """,
            (post_id,),
        ).fetchall()
        return [int(row["id"]) for row in rows]

    @staticmethod
    def _check_ballots_open(row: Mapping[str, Any], now: datetime) -> None:
        status = PostStatus(row["status"])
        if status is not PostStatus.REVIEW:
            raise InvalidPostTransition(status, frozenset({PostStatus.REVIEW}))
        deadline = row["ballot_deadline_at"]
        if deadline is None:
            raise InvalidPostTransition(PostStatus.REVIEW, frozenset())
        if deadline <= now:
            raise BallotClosed(deadline)

    def submit_ballot(
        self,
        post_id: int,
        user_id: str,
        post_item_ids: list[int],
        *,
        actor_type: PostActor,
        actor_id: str | None,
        interaction_id: str | None,
    ) -> dict[str, Any]:
        now = utcnow()
        with self.db.connection() as conn, conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s FOR UPDATE",
                (post_id,),
            ).fetchone()
            if row is None:
                raise PostNotFound(post_id)
            self._check_ballots_open(row, now)

            item_rows = conn.execute(
                """
                SELECT id, decision FROM post_items
                WHERE post_id = %s AND id = ANY(%s)
                """,
                (post_id, post_item_ids),
            ).fetchall()
            decisions = {
                int(item["id"]): str(item["decision"]) for item in item_rows
            }
            missing = [pid for pid in post_item_ids if pid not in decisions]
            invalid = [
                pid
                for pid in post_item_ids
                if decisions.get(pid) not in (None, "shortlisted")
            ]
            if missing or invalid:
                raise BallotValidationError(
                    "Ballot picks must be shortlisted items of this Post",
                    {
                        "post_item_ids": list(post_item_ids),
                        "missing_post_item_ids": missing,
                        "invalid_post_item_ids": invalid,
                    },
                )

            ballot = conn.execute(
                """
                INSERT INTO post_ballots (
                    post_id, user_id, created_at, updated_at
                ) VALUES (%s, %s, %s, %s)
                ON CONFLICT (post_id, user_id)
                DO UPDATE SET updated_at = EXCLUDED.updated_at
                RETURNING id, created_at, updated_at
                """,
                (post_id, user_id, now, now),
            ).fetchone()
            if ballot is None:
                raise RuntimeError("Ballot upsert returned no row")
            ballot_id = int(ballot["id"])
            conn.execute(
                "DELETE FROM post_ballot_items WHERE ballot_id = %s",
                (ballot_id,),
            )
            with conn.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO post_ballot_items (ballot_id, post_item_id)
                    VALUES (%s, %s)
                    """,
                    [(ballot_id, pid) for pid in post_item_ids],
                )

            conn.execute(
                """
                INSERT INTO post_ballot_events (
                    post_id, user_id, action, picks, interaction_id,
                    created_at
                ) VALUES (%s, %s, 'submit', %s, %s, %s)
                """,
                (
                    post_id,
                    user_id,
                    Jsonb(list(post_item_ids)),
                    interaction_id,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO post_events (
                    post_id, event, actor_type, actor_id, metadata,
                    created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    post_id,
                    PostEventType.BALLOT_SUBMITTED,
                    actor_type,
                    actor_id,
                    Jsonb(
                        {
                            "picks": list(post_item_ids),
                            "interaction_id": interaction_id,
                        }
                    ),
                    now,
                ),
            )

            ballot_count = self._ballot_count(conn, post_id)
            counts = self._ballot_counts(conn, post_id)

        return {
            "post_id": post_id,
            "ballot": {
                "user_id": user_id,
                "post_item_ids": list(post_item_ids),
                "created_at": _iso_datetime(ballot["created_at"]),
                "updated_at": _iso_datetime(ballot["updated_at"]),
            },
            "ballot_count": ballot_count,
            "counts": counts,
        }

    def withdraw_ballot(
        self,
        post_id: int,
        user_id: str,
        *,
        actor_type: PostActor,
        actor_id: str | None,
        interaction_id: str | None,
    ) -> dict[str, Any]:
        now = utcnow()
        with self.db.connection() as conn, conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s FOR UPDATE",
                (post_id,),
            ).fetchone()
            if row is None:
                raise PostNotFound(post_id)
            self._check_ballots_open(row, now)

            ballot = conn.execute(
                """
                SELECT id FROM post_ballots
                WHERE post_id = %s AND user_id = %s
                """,
                (post_id, user_id),
            ).fetchone()
            if ballot is not None:
                pick_rows = conn.execute(
                    """
                    SELECT post_item_id FROM post_ballot_items
                    WHERE ballot_id = %s
                    ORDER BY post_item_id ASC
                    """,
                    (ballot["id"],),
                ).fetchall()
                picks = [int(pick["post_item_id"]) for pick in pick_rows]
                conn.execute(
                    "DELETE FROM post_ballots WHERE id = %s",
                    (ballot["id"],),
                )
                conn.execute(
                    """
                    INSERT INTO post_ballot_events (
                        post_id, user_id, action, picks, interaction_id,
                        created_at
                    ) VALUES (%s, %s, 'withdraw', %s, %s, %s)
                    """,
                    (post_id, user_id, Jsonb(picks), interaction_id, now),
                )
                conn.execute(
                    """
                    INSERT INTO post_events (
                        post_id, event, actor_type, actor_id, metadata,
                        created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        post_id,
                        PostEventType.BALLOT_WITHDRAWN,
                        actor_type,
                        actor_id,
                        Jsonb(
                            {
                                "picks": picks,
                                "interaction_id": interaction_id,
                            }
                        ),
                        now,
                    ),
                )

            ballot_count = self._ballot_count(conn, post_id)
            counts = self._ballot_counts(conn, post_id)

        return {
            "post_id": post_id,
            "ballot": None,
            "ballot_count": ballot_count,
            "counts": counts,
        }

    def extend_ballot_deadline(
        self,
        post_id: int,
        *,
        extension_hours: int,
        max_extensions: int,
        actor_type: PostActor,
        actor_id: str | None,
    ) -> dict[str, Any]:
        now = utcnow()
        with self.db.connection() as conn, conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s FOR UPDATE",
                (post_id,),
            ).fetchone()
            if row is None:
                raise PostNotFound(post_id)

            status = PostStatus(row["status"])
            if status is not PostStatus.REVIEW:
                raise InvalidPostTransition(
                    status,
                    frozenset({PostStatus.REVIEW}),
                )
            deadline = row["ballot_deadline_at"]
            if deadline is None:
                raise InvalidPostTransition(PostStatus.REVIEW, frozenset())

            used = int(row["ballot_extensions"] or 0)
            if max_extensions > 0 and used >= max_extensions:
                raise ExtensionLimitReached(max_extensions, used)

            new_deadline = deadline + timedelta(hours=extension_hours)
            conn.execute(
                """
                UPDATE posts
                SET ballot_deadline_at = %s, ballot_extensions = %s
                WHERE id = %s
                """,
                (new_deadline, used + 1, post_id),
            )
            conn.execute(
                """
                INSERT INTO post_events (
                    post_id, event, actor_type, actor_id, metadata,
                    created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    post_id,
                    PostEventType.EXTENDED,
                    actor_type,
                    actor_id,
                    Jsonb(
                        {
                            "ballot_extensions": used + 1,
                            "ballot_deadline_at": _iso_datetime(new_deadline),
                            "previous_ballot_deadline_at": _iso_datetime(
                                deadline
                            ),
                        }
                    ),
                    now,
                ),
            )

        return {
            "post_id": post_id,
            "status": "review",
            "ballot_deadline_at": _iso_datetime(new_deadline),
            "ballot_extensions": used + 1,
            "max_extensions": max_extensions,
        }

    def close_ballots(
        self,
        post_id: int,
        *,
        max_picks: int,
        min_ballots: int,
        actor_type: PostActor,
        actor_id: str | None,
    ) -> dict[str, Any]:
        now = utcnow()
        with self.db.connection() as conn, conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s FOR UPDATE",
                (post_id,),
            ).fetchone()
            if row is None:
                raise PostNotFound(post_id)

            status = PostStatus(row["status"])
            closed_statuses = {
                PostStatus.SELECTED,
                PostStatus.READY,
                PostStatus.PUBLISHED,
            }
            if status in closed_statuses:
                return {
                    "post_id": post_id,
                    "status": status.value,
                    "ballot_count": self._ballot_count(conn, post_id),
                    "selected": self._selected_items(conn, post_id),
                    "not_chosen": self._not_chosen_ids(conn, post_id),
                    "closed_at": _iso_datetime(row["closed_at"]),
                    "already_closed": True,
                }

            if status is not PostStatus.REVIEW:
                raise InvalidPostTransition(
                    status,
                    frozenset({PostStatus.REVIEW}),
                )
            if row["ballot_deadline_at"] is None:
                raise InvalidPostTransition(PostStatus.REVIEW, frozenset())

            ballot_count = self._ballot_count(conn, post_id)
            if ballot_count < min_ballots:
                raise NoQuorum(ballot_count, min_ballots)

            tallied = conn.execute(
                """
                SELECT pi.id AS post_item_id
                FROM post_items pi
                JOIN post_ballot_items pbi ON pbi.post_item_id = pi.id
                JOIN news_items ni ON ni.id = pi.news_item_id
                WHERE pi.post_id = %s AND pi.decision = 'shortlisted'
                GROUP BY pi.id, pi.rank, ni.created_at
                HAVING COUNT(DISTINCT pbi.ballot_id) > 0
                ORDER BY
                    COUNT(DISTINCT pbi.ballot_id) DESC,
                    pi.rank ASC NULLS LAST,
                    ni.created_at ASC,
                    pi.id ASC
                LIMIT %s
                """,
                (post_id, max_picks),
            ).fetchall()
            selected_ids = [int(item["post_item_id"]) for item in tallied]

            if selected_ids:
                with conn.cursor() as cursor:
                    cursor.executemany(
                        """
                        UPDATE post_items
                        SET decision = 'selected', position = %s,
                            decided_at = %s
                        WHERE id = %s AND post_id = %s
                        """,
                        [
                            (position, now, post_item_id, post_id)
                            for position, post_item_id in enumerate(
                                selected_ids,
                                start=1,
                            )
                        ],
                    )
            conn.execute(
                """
                UPDATE post_items
                SET decision = 'not_chosen', position = NULL, decided_at = %s
                WHERE post_id = %s AND decision = 'shortlisted'
                """,
                (now, post_id),
            )
            closed = conn.execute(
                """
                UPDATE posts
                SET status = 'selected', closed_at = %s, selected_at = %s
                WHERE id = %s
                RETURNING *
                """,
                (now, now, post_id),
            ).fetchone()
            if closed is None:
                raise PostNotFound(post_id)

            conn.execute(
                """
                INSERT INTO post_events (
                    post_id, event, actor_type, actor_id, metadata,
                    created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    post_id,
                    PostEventType.CLOSED,
                    actor_type,
                    actor_id,
                    Jsonb(
                        {
                            "ballot_count": ballot_count,
                            "selected_count": len(selected_ids),
                            "selected_post_item_ids": selected_ids,
                            "min_ballots": min_ballots,
                        }
                    ),
                    now,
                ),
            )

            selected = self._selected_items(conn, post_id)
            not_chosen = self._not_chosen_ids(conn, post_id)
            closed_at = _iso_datetime(closed["closed_at"])

        return {
            "post_id": post_id,
            "status": "selected",
            "ballot_count": ballot_count,
            "selected": selected,
            "not_chosen": not_chosen,
            "closed_at": closed_at,
            "already_closed": False,
        }

    def apply_body(
        self,
        post_id: int,
        *,
        expected_status: PostStatus | str,
        run: Mapping[str, Any],
        body: str,
        body_mode: str,
        body_intro: str,
        generated_at: datetime,
        actor_type: PostActor,
        actor_id: str | None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        expected = PostStatus(expected_status)
        validate_transition(expected, PostStatus.READY)
        now = utcnow()

        with self.db.connection() as conn, conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s FOR UPDATE",
                (post_id,),
            ).fetchone()
            if row is None:
                raise PostNotFound(post_id)

            current = PostStatus(row["status"])
            if current is not expected:
                raise InvalidPostTransition(
                    current,
                    ALLOWED_TRANSITIONS[current],
                )

            inserted = conn.execute(
                """
                INSERT INTO post_body_runs (
                    post_id, mode, model, prompt_version, intro,
                    prompt_tokens, completion_tokens, error, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    post_id,
                    run["mode"],
                    run.get("model"),
                    run["prompt_version"],
                    body_intro,
                    run.get("prompt_tokens", 0),
                    run.get("completion_tokens", 0),
                    run.get("error"),
                    now,
                ),
            ).fetchone()
            if inserted is None:
                raise RuntimeError("Body run insert did not return a row")
            run_id = int(inserted["id"])

            updated = conn.execute(
                """
                UPDATE posts
                SET status = 'ready', body_intro = %s, body = %s,
                    body_mode = %s, body_generated_at = %s, body_run_id = %s,
                    body_model = %s, body_prompt_tokens = %s,
                    body_completion_tokens = %s
                WHERE id = %s
                RETURNING *
                """,
                (
                    body_intro,
                    body,
                    body_mode,
                    generated_at,
                    run_id,
                    run.get("model"),
                    run.get("prompt_tokens", 0),
                    run.get("completion_tokens", 0),
                    post_id,
                ),
            ).fetchone()
            if updated is None:
                raise PostNotFound(post_id)

            count_row = conn.execute(
                """
                SELECT COUNT(*) AS count FROM post_items
                WHERE post_id = %s AND decision = 'selected'
                """,
                (post_id,),
            ).fetchone()
            item_count = int(count_row["count"]) if count_row else 0

            conn.execute(
                """
                INSERT INTO post_events (
                    post_id, event, actor_type, actor_id, metadata,
                    created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    post_id,
                    PostEventType.BODY_GENERATED,
                    actor_type,
                    actor_id,
                    Jsonb(
                        {
                            "run_id": run_id,
                            "mode": body_mode,
                            "item_count": item_count,
                        }
                    ),
                    now,
                ),
            )

        post = _serialize_post(updated)
        if post is None:
            raise RuntimeError("Body update returned no Post")
        return post, _serialize_run(inserted)

    def insert_failed_body_run(
        self,
        post_id: int,
        *,
        model: str | None,
        prompt_version: str,
        prompt_tokens: int,
        completion_tokens: int,
        error: str,
    ) -> int:
        with self.db.connection() as conn, conn:
            row = conn.execute(
                """
                INSERT INTO post_body_runs (
                    post_id, mode, model, prompt_version, intro,
                    prompt_tokens, completion_tokens, error, created_at
                ) VALUES (%s, 'ai', %s, %s, NULL, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    post_id,
                    model,
                    prompt_version,
                    prompt_tokens,
                    completion_tokens,
                    error,
                    utcnow(),
                ),
            ).fetchone()
        if row is None:
            raise RuntimeError("Failed body run insert did not return an id")
        return int(row["id"])

    def publish_post(
        self,
        post_id: int,
        *,
        message_id: str,
        channel_id: str,
        actor_type: PostActor,
        actor_id: str | None,
    ) -> dict[str, Any]:
        now = utcnow()
        with self.db.connection() as conn, conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s FOR UPDATE",
                (post_id,),
            ).fetchone()
            if row is None:
                raise PostNotFound(post_id)

            status = PostStatus(row["status"])
            if status is PostStatus.PUBLISHED:
                if (
                    row["published_message_id"] == message_id
                    and row["published_channel_id"] == channel_id
                ):
                    return {
                        "post_id": post_id,
                        "status": "published",
                        "published_message_id": row["published_message_id"],
                        "published_channel_id": row["published_channel_id"],
                        "published_at": _iso_datetime(row["published_at"]),
                        "already_published": True,
                    }
                raise AlreadyPublished(
                    row["published_message_id"],
                    row["published_channel_id"],
                )

            if status is not PostStatus.READY:
                raise InvalidPostTransition(
                    status,
                    frozenset({PostStatus.READY}),
                )
            if row["body"] is None:
                raise InvalidPostTransition(PostStatus.READY, frozenset())

            updated = conn.execute(
                """
                UPDATE posts
                SET status = 'published', published_message_id = %s,
                    published_channel_id = %s, published_at = %s
                WHERE id = %s
                RETURNING *
                """,
                (message_id, channel_id, now, post_id),
            ).fetchone()
            if updated is None:
                raise PostNotFound(post_id)

            conn.execute(
                """
                INSERT INTO post_events (
                    post_id, event, actor_type, actor_id, metadata,
                    created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    post_id,
                    PostEventType.PUBLISHED,
                    actor_type,
                    actor_id,
                    Jsonb(
                        {
                            "message_id": message_id,
                            "channel_id": channel_id,
                        }
                    ),
                    now,
                ),
            )

        return {
            "post_id": post_id,
            "status": "published",
            "published_message_id": message_id,
            "published_channel_id": channel_id,
            "published_at": _iso_datetime(now),
            "already_published": False,
        }

    def cancel_post(
        self,
        post_id: int,
        *,
        reason: str,
        actor_type: PostActor,
        actor_id: str | None,
    ) -> dict[str, Any]:
        now = utcnow()
        with self.db.connection() as conn, conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s FOR UPDATE",
                (post_id,),
            ).fetchone()
            if row is None:
                raise PostNotFound(post_id)

            status = PostStatus(row["status"])
            if status is PostStatus.CANCELLED:
                return {
                    "post_id": post_id,
                    "status": "cancelled",
                    "cancel_reason": row["cancel_reason"],
                    "cancelled_at": _iso_datetime(row["cancelled_at"]),
                    "already_cancelled": True,
                    "previous_status": status.value,
                }
            if status is PostStatus.PUBLISHED:
                raise InvalidPostTransition(PostStatus.PUBLISHED, frozenset())

            updated = conn.execute(
                """
                UPDATE posts
                SET status = 'cancelled', cancelled_at = %s, cancel_reason = %s
                WHERE id = %s
                RETURNING *
                """,
                (now, reason, post_id),
            ).fetchone()
            if updated is None:
                raise PostNotFound(post_id)

            conn.execute(
                """
                INSERT INTO post_events (
                    post_id, event, actor_type, actor_id, metadata,
                    created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    post_id,
                    PostEventType.CANCELLED,
                    actor_type,
                    actor_id,
                    Jsonb({"reason": reason}),
                    now,
                ),
            )

        return {
            "post_id": post_id,
            "status": "cancelled",
            "cancel_reason": reason,
            "cancelled_at": _iso_datetime(now),
            "already_cancelled": False,
            "previous_status": status.value,
        }

    def record_bot_state(
        self,
        post_id: int,
        *,
        reminder_sent: bool | None,
        deadline_action: str | None,
        actor_type: PostActor,
        actor_id: str | None,
        interaction_id: str | None,
    ) -> dict[str, Any]:
        now = utcnow()
        changed: list[str] = []
        with self.db.connection() as conn, conn:
            row = conn.execute(
                "SELECT * FROM posts WHERE id = %s FOR UPDATE",
                (post_id,),
            ).fetchone()
            if row is None:
                raise PostNotFound(post_id)

            assignments: list[str] = []
            params: list[Any] = []
            if reminder_sent and row["reminder_sent_at"] is None:
                assignments.append("reminder_sent_at = %s")
                params.append(now)
                changed.append("reminder_sent_at")
                conn.execute(
                    """
                    INSERT INTO post_events (
                        post_id, event, actor_type, actor_id, metadata,
                        created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        post_id,
                        PostEventType.REMINDER_SENT,
                        actor_type,
                        actor_id,
                        Jsonb({"interaction_id": interaction_id}),
                        now,
                    ),
                )
            if (
                deadline_action is not None
                and row["deadline_action_at"] is None
            ):
                assignments.append("deadline_action_at = %s")
                params.append(now)
                changed.append("deadline_action_at")
                conn.execute(
                    """
                    INSERT INTO post_events (
                        post_id, event, actor_type, actor_id, metadata,
                        created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        post_id,
                        PostEventType.DEADLINE_ACTION,
                        actor_type,
                        actor_id,
                        Jsonb(
                            {
                                "action": deadline_action,
                                "interaction_id": interaction_id,
                            }
                        ),
                        now,
                    ),
                )

            if assignments:
                params.append(post_id)
                conn.execute(
                    f"UPDATE posts SET {', '.join(assignments)} WHERE id = %s",
                    params,
                )

        detail = self.get_post_detail(post_id)
        return {"post": detail, "changed": changed}
