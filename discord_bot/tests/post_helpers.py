from __future__ import annotations

import itertools
from datetime import datetime, timezone
from typing import Any

from app.ai.schemas import ShortlistDraft, ShortlistRankDraft, ShortlistResult
from app.db import Database
from app.services.posts.repository import PostRepository

_counter = itertools.count(1)


def add_post_item(
    db: Database,
    post_id: int,
    *,
    title: str,
    url: str,
    summary: str = "Summary",
    source: str = "Weekly newsletter",
    created_at: datetime | None = None,
    tags: list[str] | None = None,
    canonical_url: str | None = None,
) -> int:
    number = next(_counter)
    email_id, _ = db.insert_email(
        message_id=f"<item-{number}@example.com>",
        envelope_from="news@example.com",
        envelope_to="news@local.test",
        subject=source,
        received_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        raw_size=1,
        raw_mime=b"item",
    )
    digest_id = db.save_digest(
        email_id=email_id,
        overview="Overview",
        model="mock",
        prompt_tokens=0,
        completion_tokens=0,
        items=[
            {
                "title": title,
                "summary": summary,
                "url": url,
                "canonical_url": canonical_url or url,
                "tags": tags or [],
            }
        ],
    )
    with db.connection() as conn, conn:
        conn.execute(
            "UPDATE news_items SET created_at = %s WHERE digest_id = %s",
            (created_at or datetime.now(timezone.utc), digest_id),
        )
    PostRepository(db).attach_digest(post_id, digest_id)
    with db.connection() as conn:
        row = conn.execute(
            """
            SELECT pi.id
            FROM post_items pi
            JOIN news_items ni ON ni.id = pi.news_item_id
            WHERE pi.post_id = %s AND ni.digest_id = %s
            """,
            (post_id, digest_id),
        ).fetchone()
    return int(row["id"])


class FakeAIClient:
    name = "fake-model"

    def __init__(self, responder) -> None:
        self.responder = responder
        self.requests = []

    async def rank_shortlist(self, request) -> ShortlistResult:
        self.requests.append(request)
        outcome = self.responder(request, len(self.requests))
        if isinstance(outcome, Exception):
            raise outcome
        return ShortlistResult(
            draft=outcome,
            model=self.name,
            prompt_tokens=10,
            completion_tokens=5,
        )

    async def summarize(self, request):  # pragma: no cover - unused
        raise NotImplementedError

    async def aclose(self) -> None:
        return None


def rank_all(
    *,
    scores: dict[int, int] | None = None,
    duplicates: dict[int, int] | None = None,
    reason: str = "ranked",
):
    def responder(request, call):
        items = [
            ShortlistRankDraft(
                index=index,
                score=(scores or {}).get(index, 100 - index),
                reason=f"{reason} {index}",
                duplicate_of=(duplicates or {}).get(index),
            )
            for index in range(1, len(request.items) + 1)
        ]
        return ShortlistDraft(items=items)

    return responder


def fail_always(request, call):
    raise RuntimeError("model unavailable")


def decisions_for(db: Database, post_id: int) -> list[dict[str, Any]]:
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM post_items
            WHERE post_id = %s
            ORDER BY id ASC
            """,
            (post_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def runs_for(db: Database, post_id: int) -> list[dict[str, Any]]:
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM post_shortlist_runs
            WHERE post_id = %s
            ORDER BY id ASC
            """,
            (post_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def events_for(db: Database, post_id: int) -> list[dict[str, Any]]:
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM post_events
            WHERE post_id = %s
            ORDER BY id ASC
            """,
            (post_id,),
        ).fetchall()
    return [dict(row) for row in rows]
