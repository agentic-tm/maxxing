from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Sequence

if TYPE_CHECKING:
    from app.services.events.models import Event


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL UNIQUE,
    envelope_from TEXT NOT NULL,
    envelope_to TEXT NOT NULL,
    subject TEXT,
    received_at TEXT NOT NULL,
    raw_size INTEGER NOT NULL,
    raw_mime BLOB NOT NULL,
    text_body TEXT,
    html_body TEXT,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'processing', 'processed', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    processed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_emails_status
    ON emails (status, next_attempt_at);

CREATE TABLE IF NOT EXISTS digests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email_id INTEGER NOT NULL UNIQUE REFERENCES emails (id) ON DELETE CASCADE,
    overview TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS news_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    digest_id INTEGER NOT NULL REFERENCES digests (id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    url TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    position INTEGER NOT NULL,
    tags TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_news_items_digest
    ON news_items (digest_id, position);

CREATE INDEX IF NOT EXISTS idx_news_items_canonical_url
    ON news_items (canonical_url);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    luma_id TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    start_at TEXT NOT NULL,
    end_at TEXT,
    city TEXT,
    location TEXT,
    address TEXT,
    latitude REAL,
    longitude REAL,
    url TEXT,
    organizer TEXT,
    source TEXT NOT NULL,
    timezone TEXT,
    hosts_json TEXT NOT NULL DEFAULT '[]',
    content_hash TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    posted_at TEXT,
    posted_message_id TEXT,
    posted_channel_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_start_at
    ON events (start_at);

CREATE INDEX IF NOT EXISTS idx_events_posted
    ON events (posted_at);

CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL
        CHECK (status IN ('running', 'ok', 'partial', 'failed')),
    sources_ok INTEGER NOT NULL DEFAULT 0,
    sources_failed INTEGER NOT NULL DEFAULT 0,
    events_found INTEGER NOT NULL DEFAULT 0,
    events_new INTEGER NOT NULL DEFAULT 0,
    events_updated INTEGER NOT NULL DEFAULT 0,
    error TEXT
);

CREATE INDEX IF NOT EXISTS idx_sync_runs_started
    ON sync_runs (started_at);
"""


def _event_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    event = dict(row)
    event["hosts"] = json.loads(event.pop("hosts_json") or "[]")
    return event


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def initialize(self) -> None:
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            conn.commit()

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
        now = utcnow_iso()
        try:
            with self.connection() as conn, conn:
                cursor = conn.execute(
                    """
                    INSERT INTO emails (
                        message_id, envelope_from, envelope_to, subject,
                        received_at, raw_size, raw_mime, status,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                    """,
                    (
                        message_id,
                        envelope_from,
                        envelope_to,
                        subject,
                        received_at,
                        raw_size,
                        raw_mime,
                        now,
                        now,
                    ),
                )
                return int(cursor.lastrowid), False
        except sqlite3.IntegrityError:
            with self.connection() as conn:
                row = conn.execute(
                    "SELECT id FROM emails WHERE message_id = ?", (message_id,)
                ).fetchone()
            if row is None:
                raise
            return int(row["id"]), True

    def get_email(self, email_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT id, message_id, envelope_from, envelope_to, subject,
                       received_at, raw_size, status, attempts, next_attempt_at,
                       error, created_at, updated_at, processed_at
                FROM emails WHERE id = ?
                """,
                (email_id,),
            ).fetchone()
        return dict(row) if row else None

    def claim_next_email(self, max_attempts: int) -> dict[str, Any] | None:
        """Atomically claim one queued/retryable email and count the attempt."""
        now = utcnow_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT id FROM emails
                WHERE attempts < ?
                  AND (
                      status = 'queued'
                      OR (
                          status = 'failed'
                          AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                      )
                  )
                ORDER BY received_at ASC, id ASC
                LIMIT 1
                """,
                (max_attempts, now),
            ).fetchone()
            if row is None:
                conn.commit()
                return None

            email_id = int(row["id"])
            conn.execute(
                """
                UPDATE emails
                SET status = 'processing',
                    attempts = attempts + 1,
                    error = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, email_id),
            )
            claimed = conn.execute(
                "SELECT * FROM emails WHERE id = ?", (email_id,)
            ).fetchone()
            conn.commit()
            return dict(claimed) if claimed else None
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def save_parsed_content(self, email_id: int, text_body: str, html_body: str | None) -> None:
        with self.connection() as conn, conn:
            conn.execute(
                """
                UPDATE emails
                SET text_body = ?, html_body = ?, updated_at = ?
                WHERE id = ?
                """,
                (text_body, html_body, utcnow_iso(), email_id),
            )

    def mark_processed(self, email_id: int) -> None:
        now = utcnow_iso()
        with self.connection() as conn, conn:
            conn.execute(
                """
                UPDATE emails
                SET status = 'processed', processed_at = ?, updated_at = ?,
                    error = NULL, next_attempt_at = NULL
                WHERE id = ?
                """,
                (now, now, email_id),
            )

    def mark_failed(self, email_id: int, error: str, max_attempts: int) -> None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT attempts FROM emails WHERE id = ?", (email_id,)
            ).fetchone()
            if row is None:
                return

            attempts = int(row["attempts"])
            next_attempt_at: str | None = None
            if attempts < max_attempts:
                delay_seconds = min(30 * (2 ** max(attempts - 1, 0)), 3600)
                next_attempt_at = (
                    datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)
                ).isoformat(timespec="seconds")

            with conn:
                conn.execute(
                    """
                    UPDATE emails
                    SET status = 'failed', error = ?, next_attempt_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (error[:4000], next_attempt_at, utcnow_iso(), email_id),
                )

    def reset_for_reprocess(self, email_id: int) -> bool:
        with self.connection() as conn, conn:
            row = conn.execute(
                "SELECT id FROM emails WHERE id = ?", (email_id,)
            ).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM digests WHERE email_id = ?", (email_id,))
            conn.execute(
                """
                UPDATE emails
                SET status = 'queued', attempts = 0, next_attempt_at = NULL,
                    error = NULL, processed_at = NULL, updated_at = ?
                WHERE id = ?
                """,
                (utcnow_iso(), email_id),
            )
            return True

    def requeue_interrupted(self) -> int:
        with self.connection() as conn, conn:
            cursor = conn.execute(
                """
                UPDATE emails
                SET status = 'queued',
                    error = 'Processing was interrupted; queued again.',
                    updated_at = ?
                WHERE status = 'processing'
                """,
                (utcnow_iso(),),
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
        now = utcnow_iso()
        with self.connection() as conn, conn:
            conn.execute("DELETE FROM digests WHERE email_id = ?", (email_id,))
            cursor = conn.execute(
                """
                INSERT INTO digests (
                    email_id, overview, model, prompt_tokens,
                    completion_tokens, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    email_id,
                    overview,
                    model,
                    prompt_tokens,
                    completion_tokens,
                    now,
                ),
            )
            digest_id = int(cursor.lastrowid)

            conn.executemany(
                """
                INSERT INTO news_items (
                    digest_id, title, summary, url, canonical_url,
                    position, tags, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        digest_id,
                        item["title"],
                        item["summary"],
                        item["url"],
                        item["canonical_url"],
                        position,
                        json.dumps(item.get("tags") or [], ensure_ascii=False),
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
                SELECT d.id, d.email_id, d.overview, d.model, d.prompt_tokens,
                       d.completion_tokens, d.created_at,
                       e.subject, e.envelope_from, e.envelope_to, e.received_at
                FROM digests d
                JOIN emails e ON e.id = d.email_id
                WHERE d.id = ?
                """,
                (digest_id,),
            ).fetchone()
            if row is None:
                return None

            item_rows = conn.execute(
                """
                SELECT id, title, summary, url, canonical_url, position, tags
                FROM news_items
                WHERE digest_id = ?
                ORDER BY position ASC
                """,
                (digest_id,),
            ).fetchall()

        digest = dict(row)
        digest["items"] = [
            {
                **dict(item),
                "tags": json.loads(item["tags"] or "[]"),
            }
            for item in item_rows
        ]
        return digest

    def get_digest_for_email(self, email_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT id FROM digests WHERE email_id = ?", (email_id,)
            ).fetchone()
        return self.get_digest(int(row["id"])) if row else None

    def list_digests(self, limit: int = 20, offset: int = 0) -> list[dict[str, Any]]:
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
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
        return [dict(row) for row in rows]

    # ---------------------------------------------------------------- events

    def create_sync_run_if_idle(self, stale_seconds: int) -> int | None:
        """Create a running sync row unless a fresh one already exists."""
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat(timespec="seconds")
        cutoff = (
            now_dt - timedelta(seconds=max(stale_seconds, 0))
        ).isoformat(timespec="seconds")

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                UPDATE sync_runs
                SET status = 'failed',
                    finished_at = ?,
                    error = COALESCE(
                        error,
                        'Sync was interrupted; marked stale.'
                    )
                WHERE status = 'running' AND started_at < ?
                """,
                (now, cutoff),
            )
            existing = conn.execute(
                "SELECT id FROM sync_runs WHERE status = 'running' LIMIT 1"
            ).fetchone()
            if existing is not None:
                conn.commit()
                return None

            cursor = conn.execute(
                "INSERT INTO sync_runs (started_at, status) VALUES (?, 'running')",
                (now,),
            )
            conn.commit()
            return int(cursor.lastrowid)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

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
                SET finished_at = ?, status = ?, sources_ok = ?,
                    sources_failed = ?, events_found = ?, events_new = ?,
                    events_updated = ?, error = ?
                WHERE id = ?
                """,
                (
                    utcnow_iso(),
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
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_sync_run(self, run_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM sync_runs WHERE id = ?", (run_id,)
            ).fetchone()
        return dict(row) if row else None

    def upsert_events(self, events: Sequence["Event"]) -> tuple[int, int]:
        """Insert/update events by luma_id. Returns (new, updated)."""
        now = utcnow_iso()
        new_count = 0
        updated_count = 0

        with self.connection() as conn, conn:
            for event in events:
                hosts_json = json.dumps(event.hosts, ensure_ascii=False)
                existing = conn.execute(
                    "SELECT content_hash FROM events WHERE luma_id = ?",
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
                            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                        )
                        """,
                        (
                            event.luma_id,
                            event.title,
                            event.start_at,
                            event.end_at,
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
                        SET title = ?, start_at = ?, end_at = ?, city = ?,
                            location = ?, address = ?, latitude = ?,
                            longitude = ?, url = ?, organizer = ?, source = ?,
                            timezone = ?, hosts_json = ?, content_hash = ?,
                            last_seen_at = ?, updated_at = ?
                        WHERE luma_id = ?
                        """,
                        (
                            event.title,
                            event.start_at,
                            event.end_at,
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
                        "UPDATE events SET last_seen_at = ? WHERE luma_id = ?",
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
            conditions.append("julianday(start_at) >= julianday(?)")
            params.append(utcnow_iso())
        if source:
            conditions.append("source = ?")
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
                ORDER BY julianday(start_at) ASC, id ASC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()

        return [_event_row_to_dict(row) for row in rows], int(total_row["count"])

    def get_event(self, event_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM events WHERE id = ?", (event_id,)
            ).fetchone()
        return _event_row_to_dict(row) if row else None

    def mark_event_posted(
        self,
        event_id: int,
        *,
        posted_at: str | None = None,
        message_id: str | None = None,
        channel_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Mark an event posted. Returns (event, already_posted)."""
        posted_at = posted_at or utcnow_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM events WHERE id = ?", (event_id,)
            ).fetchone()
            if row is None:
                conn.commit()
                return None, False
            if row["posted_at"] is not None:
                conn.commit()
                return _event_row_to_dict(row), True

            conn.execute(
                """
                UPDATE events
                SET posted_at = ?, posted_message_id = ?,
                    posted_channel_id = ?, updated_at = ?
                WHERE id = ? AND posted_at IS NULL
                """,
                (posted_at, message_id, channel_id, utcnow_iso(), event_id),
            )
            row = conn.execute(
                "SELECT * FROM events WHERE id = ?", (event_id,)
            ).fetchone()
            conn.commit()
            return (
                _event_row_to_dict(row) if row else None,
                False,
            )
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
