from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Mapping, Sequence

import psycopg
from psycopg.rows import dict_row

if TYPE_CHECKING:
    from app.services.events.models import Event

ROOT = Path(__file__).resolve().parent.parent
ALEMBIC_INI = ROOT / "alembic.ini"
MIGRATIONS_DIR = ROOT / "migrations"

# A transaction-scoped lock prevents two sync runs from starting together.
SYNC_LOCK_KEY = 20261027

_TIMESTAMP_FIELDS = frozenset(
    {
        "received_at",
        "created_at",
        "updated_at",
        "next_attempt_at",
        "processed_at",
        "start_at",
        "end_at",
        "first_seen_at",
        "last_seen_at",
        "posted_at",
        "started_at",
        "finished_at",
    }
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_datetime(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def _direct_url(url: str) -> str:
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url.removeprefix("postgresql+psycopg://")
    if url.startswith("postgres://"):
        return "postgresql://" + url.removeprefix("postgres://")
    return url


def _sqlalchemy_url(url: str) -> str:
    url = _direct_url(url)
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url


def _row_to_dict(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = dict(row)
    for key in _TIMESTAMP_FIELDS:
        value = data.get(key)
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            data[key] = value.astimezone(timezone.utc).isoformat(
                timespec="seconds"
            )
    return data


def _event_row_to_dict(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    event = _row_to_dict(row)
    if event is None:
        return None
    event["hosts"] = json.loads(event.pop("hosts_json") or "[]")
    return event


class Database:
    def __init__(self, database_url: str):
        self.database_url = _direct_url(database_url)

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(
            self.database_url,
            row_factory=dict_row,
            connect_timeout=10,
            application_name="discord-bot-backend",
        )

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def initialize(self) -> None:
        from alembic import command
        from alembic.config import Config

        config = Config(str(ALEMBIC_INI))
        config.set_main_option("script_location", str(MIGRATIONS_DIR))
        config.set_main_option(
            "sqlalchemy.url",
            _sqlalchemy_url(self.database_url),
        )
        command.upgrade(config, "head")

    # ---------------------------------------------------------------- emails

    def insert_email(
        self,
        *,
        message_id: str,
        envelope_from: str,
        envelope_to: str,
        subject: str | None,
        received_at: str,
        raw_size: int,
        raw_mime: bytes,
    ) -> tuple[int, bool]:
        """Insert an email. Returns (id, duplicate)."""
        now = utcnow()
        received_at_dt = _as_datetime(received_at)
        with self.connection() as conn, conn:
            row = conn.execute(
                """
                INSERT INTO emails (
                    message_id, envelope_from, envelope_to, subject,
                    received_at, raw_size, raw_mime, status,
                    created_at, updated_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, 'queued', %s, %s
                )
                ON CONFLICT (message_id) DO NOTHING
                RETURNING id
                """,
                (
                    message_id,
                    envelope_from,
                    envelope_to,
                    subject,
                    received_at_dt,
                    raw_size,
                    raw_mime,
                    now,
                    now,
                ),
            ).fetchone()
            if row is not None:
                return int(row["id"]), False

            row = conn.execute(
                "SELECT id FROM emails WHERE message_id = %s",
                (message_id,),
            ).fetchone()
            if row is None:
                raise RuntimeError("Email conflicted but no row exists")
            return int(row["id"]), True

    def get_email(self, email_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT id, message_id, envelope_from, envelope_to, subject,
                       received_at, raw_size, status, attempts,
                       next_attempt_at, error, created_at, updated_at,
                       processed_at
                FROM emails WHERE id = %s
                """,
                (email_id,),
            ).fetchone()
        return _row_to_dict(row)

    def claim_next_email(self, max_attempts: int) -> dict[str, Any] | None:
        """Atomically claim one queued/retryable email and count the attempt."""
        now = utcnow()
        with self.connection() as conn, conn:
            row = conn.execute(
                """
                SELECT id FROM emails
                WHERE attempts < %s
                  AND (
                      status = 'queued'
                      OR (
                          status = 'failed'
                          AND (
                              next_attempt_at IS NULL
                              OR next_attempt_at <= %s
                          )
                      )
                  )
                ORDER BY received_at ASC, id ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
                """,
                (max_attempts, now),
            ).fetchone()
            if row is None:
                return None

            email_id = int(row["id"])
            conn.execute(
                """
                UPDATE emails
                SET status = 'processing',
                    attempts = attempts + 1,
                    error = NULL,
                    updated_at = %s
                WHERE id = %s
                """,
                (now, email_id),
            )
            claimed = conn.execute(
                "SELECT * FROM emails WHERE id = %s", (email_id,)
            ).fetchone()
            return _row_to_dict(claimed)

    def save_parsed_content(
        self, email_id: int, text_body: str, html_body: str | None
    ) -> None:
        with self.connection() as conn, conn:
            conn.execute(
                """
                UPDATE emails
                SET text_body = %s, html_body = %s, updated_at = %s
                WHERE id = %s
                """,
                (text_body, html_body, utcnow(), email_id),
            )

    def mark_processed(self, email_id: int) -> None:
        now = utcnow()
        with self.connection() as conn, conn:
            conn.execute(
                """
                UPDATE emails
                SET status = 'processed', processed_at = %s, updated_at = %s,
                    error = NULL, next_attempt_at = NULL
                WHERE id = %s
                """,
                (now, now, email_id),
            )

    def mark_failed(self, email_id: int, error: str, max_attempts: int) -> None:
        now = utcnow()
        with self.connection() as conn, conn:
            row = conn.execute(
                "SELECT attempts FROM emails WHERE id = %s", (email_id,)
            ).fetchone()
            if row is None:
                return

            attempts = int(row["attempts"])
            next_attempt_at: datetime | None = None
            if attempts < max_attempts:
                delay_seconds = min(30 * (2 ** max(attempts - 1, 0)), 3600)
                next_attempt_at = now + timedelta(seconds=delay_seconds)

            conn.execute(
                """
                UPDATE emails
                SET status = 'failed', error = %s, next_attempt_at = %s,
                    updated_at = %s
                WHERE id = %s
                """,
                (error[:4000], next_attempt_at, now, email_id),
            )

    def reset_for_reprocess(self, email_id: int) -> bool:
        with self.connection() as conn, conn:
            row = conn.execute(
                "SELECT id FROM emails WHERE id = %s", (email_id,)
            ).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM digests WHERE email_id = %s", (email_id,))
            conn.execute(
                """
                UPDATE emails
                SET status = 'queued', attempts = 0, next_attempt_at = NULL,
                    error = NULL, processed_at = NULL, updated_at = %s
                WHERE id = %s
                """,
                (utcnow(), email_id),
            )
            return True

    def requeue_interrupted(self) -> int:
        with self.connection() as conn, conn:
            cursor = conn.execute(
                """
                UPDATE emails
                SET status = 'queued',
                    error = 'Processing was interrupted; queued again.',
                    updated_at = %s
                WHERE status = 'processing'
                """,
                (utcnow(),),
            )
            return int(cursor.rowcount)

    def count_by_status(self) -> dict[str, int]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS count FROM emails GROUP BY status"
            ).fetchall()
        return {str(row["status"]): int(row["count"]) for row in rows}

    # --------------------------------------------------------------- digests

    def save_digest(
        self,
        *,
        email_id: int,
        overview: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        items: Sequence[dict[str, Any]],
    ) -> int:
        now = utcnow()
        with self.connection() as conn, conn:
            conn.execute("DELETE FROM digests WHERE email_id = %s", (email_id,))
            row = conn.execute(
                """
                INSERT INTO digests (
                    email_id, overview, model, prompt_tokens,
                    completion_tokens, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    email_id,
                    overview,
                    model,
                    prompt_tokens,
                    completion_tokens,
                    now,
                ),
            ).fetchone()
            if row is None:
                raise RuntimeError("Digest insert did not return an id")
            digest_id = int(row["id"])

            with conn.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO news_items (
                        digest_id, title, summary, url, canonical_url,
                        position, tags, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    [
                        (
                            digest_id,
                            item["title"],
                            item["summary"],
                            item["url"],
                            item["canonical_url"],
                            position,
                            json.dumps(
                                item.get("tags") or [],
                                ensure_ascii=False,
                            ),
                            now,
                        )
                        for position, item in enumerate(items, start=1)
                    ],
                )
            return digest_id

    def get_digest(self, digest_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT d.id, d.email_id, d.overview, d.model,
                       d.prompt_tokens, d.completion_tokens, d.created_at,
                       e.subject, e.envelope_from, e.envelope_to,
                       e.received_at
                FROM digests d
                JOIN emails e ON e.id = d.email_id
                WHERE d.id = %s
                """,
                (digest_id,),
            ).fetchone()
            if row is None:
                return None

            item_rows = conn.execute(
                """
                SELECT id, title, summary, url, canonical_url, position, tags
                FROM news_items
                WHERE digest_id = %s
                ORDER BY position ASC
                """,
                (digest_id,),
            ).fetchall()

        digest = _row_to_dict(row)
        if digest is None:
            return None
        digest["items"] = [
            {
                **(_row_to_dict(item) or {}),
                "tags": json.loads(item["tags"] or "[]"),
            }
            for item in item_rows
        ]
        return digest

    def get_digest_for_email(self, email_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT id FROM digests WHERE email_id = %s", (email_id,)
            ).fetchone()
        return self.get_digest(int(row["id"])) if row else None

    def list_digests(
        self, limit: int = 20, offset: int = 0
    ) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT d.id, d.email_id, d.overview, d.model, d.created_at,
                       e.subject, e.envelope_from, e.received_at,
                       (
                           SELECT COUNT(*) FROM news_items ni
                           WHERE ni.digest_id = d.id
                       ) AS item_count
                FROM digests d
                JOIN emails e ON e.id = d.email_id
                ORDER BY d.id DESC
                LIMIT %s OFFSET %s
                """,
                (limit, offset),
            ).fetchall()
        return [_row_to_dict(row) or {} for row in rows]

    # ---------------------------------------------------------------- events

    def create_sync_run_if_idle(self, stale_seconds: int) -> int | None:
        """Create a running sync row unless a fresh one already exists."""
        now = utcnow()
        cutoff = now - timedelta(seconds=max(stale_seconds, 0))

        with self.connection() as conn, conn:
            locked = conn.execute(
                "SELECT pg_try_advisory_xact_lock(%s) AS locked",
                (SYNC_LOCK_KEY,),
            ).fetchone()
            if not locked or not locked["locked"]:
                return None

            conn.execute(
                """
                UPDATE sync_runs
                SET status = 'failed',
                    finished_at = %s,
                    error = COALESCE(
                        error,
                        'Sync was interrupted; marked stale.'
                    )
                WHERE status = 'running' AND started_at < %s
                """,
                (now, cutoff),
            )
            existing = conn.execute(
                "SELECT id FROM sync_runs WHERE status = 'running' LIMIT 1"
            ).fetchone()
            if existing is not None:
                return None

            row = conn.execute(
                """
                INSERT INTO sync_runs (started_at, status)
                VALUES (%s, 'running')
                RETURNING id
                """,
                (now,),
            ).fetchone()
            if row is None:
                raise RuntimeError("Sync run insert did not return an id")
            return int(row["id"])

    def finish_sync_run(
        self,
        run_id: int,
        *,
        status: str,
        sources_ok: int,
        sources_failed: int,
        events_found: int,
        events_new: int,
        events_updated: int,
        error: str | None = None,
    ) -> None:
        with self.connection() as conn, conn:
            conn.execute(
                """
                UPDATE sync_runs
                SET finished_at = %s, status = %s, sources_ok = %s,
                    sources_failed = %s, events_found = %s, events_new = %s,
                    events_updated = %s, error = %s
                WHERE id = %s
                """,
                (
                    utcnow(),
                    status,
                    sources_ok,
                    sources_failed,
                    events_found,
                    events_new,
                    events_updated,
                    (error or "")[:4000] or None,
                    run_id,
                ),
            )

    def list_sync_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT id, started_at, finished_at, status, sources_ok,
                       sources_failed, events_found, events_new,
                       events_updated, error
                FROM sync_runs
                ORDER BY id DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        return [_row_to_dict(row) or {} for row in rows]

    def get_sync_run(self, run_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM sync_runs WHERE id = %s", (run_id,)
            ).fetchone()
        return _row_to_dict(row)

    def upsert_events(
        self, events: Sequence["Event"]
    ) -> tuple[int, int]:
        """Insert/update events by luma_id. Returns (new, updated)."""
        now = utcnow()
        new_count = 0
        updated_count = 0

        with self.connection() as conn, conn:
            for event in events:
                hosts_json = json.dumps(event.hosts, ensure_ascii=False)
                start_at = _as_datetime(event.start_at)
                end_at = _as_datetime(event.end_at)
                existing = conn.execute(
                    "SELECT content_hash FROM events WHERE luma_id = %s",
                    (event.luma_id,),
                ).fetchone()

                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO events (
                            luma_id, title, start_at, end_at, city, location,
                            address, latitude, longitude, url, organizer,
                            source, timezone, hosts_json, content_hash,
                            first_seen_at, last_seen_at, created_at, updated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s, %s
                        )
                        """,
                        (
                            event.luma_id,
                            event.title,
                            start_at,
                            end_at,
                            event.city,
                            event.location,
                            event.address,
                            event.latitude,
                            event.longitude,
                            event.url,
                            event.organizer,
                            event.source,
                            event.timezone,
                            hosts_json,
                            event.content_hash,
                            now,
                            now,
                            now,
                            now,
                        ),
                    )
                    new_count += 1
                    continue

                if existing["content_hash"] != event.content_hash:
                    conn.execute(
                        """
                        UPDATE events
                        SET title = %s, start_at = %s, end_at = %s, city = %s,
                            location = %s, address = %s, latitude = %s,
                            longitude = %s, url = %s, organizer = %s,
                            source = %s, timezone = %s, hosts_json = %s,
                            content_hash = %s, last_seen_at = %s,
                            updated_at = %s
                        WHERE luma_id = %s
                        """,
                        (
                            event.title,
                            start_at,
                            end_at,
                            event.city,
                            event.location,
                            event.address,
                            event.latitude,
                            event.longitude,
                            event.url,
                            event.organizer,
                            event.source,
                            event.timezone,
                            hosts_json,
                            event.content_hash,
                            now,
                            now,
                            event.luma_id,
                        ),
                    )
                    updated_count += 1
                else:
                    conn.execute(
                        "UPDATE events SET last_seen_at = %s WHERE luma_id = %s",
                        (now, event.luma_id),
                    )

        return new_count, updated_count

    def list_events(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        source: str | None = None,
        include_past: bool = False,
        unposted: bool = False,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions: list[str] = []
        params: list[Any] = []

        if not include_past:
            conditions.append("start_at >= %s")
            params.append(utcnow())
        if source:
            conditions.append("source = %s")
            params.append(source)
        if unposted:
            conditions.append("posted_at IS NULL")

        where = " AND ".join(conditions) if conditions else "1 = 1"

        with self.connection() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS count FROM events WHERE {where}",
                params,
            ).fetchone()
            rows = conn.execute(
                f"""
                SELECT * FROM events
                WHERE {where}
                ORDER BY start_at ASC, id ASC
                LIMIT %s OFFSET %s
                """,
                [*params, limit, offset],
            ).fetchall()

        total = int(total_row["count"]) if total_row else 0
        return [_event_row_to_dict(row) or {} for row in rows], total

    def get_event(self, event_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM events WHERE id = %s", (event_id,)
            ).fetchone()
        return _event_row_to_dict(row)

    def mark_event_posted(
        self,
        event_id: int,
        *,
        posted_at: str | None = None,
        message_id: str | None = None,
        channel_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Mark an event posted. Returns (event, already_posted)."""
        posted_at_dt = _as_datetime(posted_at) or utcnow()
        with self.connection() as conn, conn:
            row = conn.execute(
                "SELECT * FROM events WHERE id = %s FOR UPDATE",
                (event_id,),
            ).fetchone()
            if row is None:
                return None, False
            if row["posted_at"] is not None:
                return _event_row_to_dict(row), True

            conn.execute(
                """
                UPDATE events
                SET posted_at = %s, posted_message_id = %s,
                    posted_channel_id = %s, updated_at = %s
                WHERE id = %s AND posted_at IS NULL
                """,
                (
                    posted_at_dt,
                    message_id,
                    channel_id,
                    utcnow(),
                    event_id,
                ),
            )
            row = conn.execute(
                "SELECT * FROM events WHERE id = %s", (event_id,)
            ).fetchone()
            return _event_row_to_dict(row), False
