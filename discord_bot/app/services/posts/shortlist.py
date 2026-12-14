from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.ai.client import AIClient
from app.ai.prompts import SHORTLIST_PROMPT_VERSION
from app.ai.schemas import (
    ShortlistDraft,
    ShortlistItem,
    ShortlistRankDraft,
    ShortlistRequest,
    ShortlistResult,
)
from app.config import Settings
from app.db import utcnow
from app.services.links import canonicalize_url
from app.services.posts.lifecycle import PostLifecycle, log_post_transition
from app.services.posts.models import (
    InvalidPostTransition,
    PostActor,
    PostDecision,
    PostEventType,
    PostNotFound,
    PostStatus,
)
from app.services.posts.repository import PostRepository

EXACT_DUPLICATE_REASON = "exact_duplicate"
FALLBACK_REASON = "fallback"


class ShortlistBatchError(Exception):
    pass


class ShortlistFailed(RuntimeError):
    def __init__(self, run_id: int, error: str) -> None:
        self.run_id = run_id
        self.error = error
        super().__init__(error)


@dataclass(frozen=True)
class ItemDecision:
    post_item_id: int
    decision: PostDecision
    rank: int | None = None
    duplicate_of_id: int | None = None
    reason: str | None = None


@dataclass(frozen=True)
class ShortlistOutcome:
    post: dict[str, Any]
    run: dict[str, Any] | None
    candidates: list[dict[str, Any]]
    next_post_id: int

    def body(self) -> dict[str, Any]:
        return {
            "post": self.post,
            "run": self.run,
            "candidates": self.candidates,
            "next_post_id": self.next_post_id,
        }


def normalize_title(title: str) -> str:
    normalized = unicodedata.normalize("NFKC", title or "").casefold()
    kept = "".join(
        character if character.isalnum() or character.isspace() else " "
        for character in normalized
    )
    return re.sub(r"\s+", " ", kept).strip()


def canonical_key(item: ShortlistItem) -> str | None:
    raw = item.canonical_url or item.url
    canonical = canonicalize_url(raw)
    if canonical:
        return canonical
    fallback = (raw or "").strip().lower()
    return fallback or None


def dedupe_exact(
    items: Sequence[ShortlistItem],
) -> tuple[list[ShortlistItem], list[ItemDecision]]:
    ordered = sorted(
        items,
        key=lambda item: (item.item_date, item.post_item_id),
    )
    kept_by_url: dict[str, ShortlistItem] = {}
    kept_by_title: dict[str, ShortlistItem] = {}
    survivors: list[ShortlistItem] = []
    duplicates: list[ItemDecision] = []

    for item in ordered:
        url_key = canonical_key(item)
        title_key = normalize_title(item.title)
        representative = None
        if url_key is not None:
            representative = kept_by_url.get(url_key)
        if representative is None and title_key:
            representative = kept_by_title.get(title_key)

        if representative is not None:
            duplicates.append(
                ItemDecision(
                    post_item_id=item.post_item_id,
                    decision=PostDecision.DUPLICATE,
                    duplicate_of_id=representative.post_item_id,
                    reason=EXACT_DUPLICATE_REASON,
                )
            )
            if url_key is not None:
                kept_by_url.setdefault(url_key, representative)
            if title_key:
                kept_by_title.setdefault(title_key, representative)
            continue

        if url_key is not None:
            kept_by_url[url_key] = item
        if title_key:
            kept_by_title[title_key] = item
        survivors.append(item)

    return survivors, duplicates


def allowed_shortlist_statuses(post: Mapping[str, Any]) -> frozenset[PostStatus]:
    status = PostStatus(post["status"])
    if status is PostStatus.COLLECTING:
        return frozenset({PostStatus.COLLECTING, PostStatus.REVIEW})
    if status is PostStatus.REVIEW and post["shortlist_message_id"] is None:
        return frozenset({PostStatus.REVIEW})
    return frozenset()


def _resolve_root(
    index: int,
    seen: Mapping[int, ShortlistRankDraft],
    memo: dict[int, int],
) -> int:
    if index in memo:
        return memo[index]

    visited: set[int] = set()
    current = index
    while True:
        if current in visited:
            raise ShortlistBatchError(f"duplicate cycle at index {index}")
        visited.add(current)
        rank = seen[current]
        if rank.duplicate_of is None:
            root = current
            break
        current = rank.duplicate_of

    for node in visited:
        memo[node] = root
    return root


def validate_batch(
    items: Sequence[ShortlistItem],
    draft: ShortlistDraft,
) -> list[tuple[ShortlistRankDraft, int | None]]:
    expected = set(range(1, len(items) + 1))
    seen: dict[int, ShortlistRankDraft] = {}
    for rank in draft.items:
        if rank.index in seen:
            raise ShortlistBatchError(f"duplicate index {rank.index}")
        if rank.index not in expected:
            raise ShortlistBatchError(f"out-of-range index {rank.index}")
        seen[rank.index] = rank

    if set(seen) != expected:
        missing = sorted(expected - set(seen))
        raise ShortlistBatchError(f"missing indices {missing}")

    for rank in seen.values():
        if not 0 <= rank.score <= 100:
            raise ShortlistBatchError(
                f"score out of range at index {rank.index}"
            )
        if rank.duplicate_of is None:
            continue
        if rank.duplicate_of not in expected:
            raise ShortlistBatchError(
                f"duplicate_of out of range at index {rank.index}"
            )
        if rank.duplicate_of == rank.index:
            raise ShortlistBatchError(
                f"index {rank.index} duplicates itself"
            )

    memo: dict[int, int] = {}
    resolved: list[tuple[ShortlistRankDraft, int | None]] = []
    for index in range(1, len(items) + 1):
        rank = seen[index]
        if rank.duplicate_of is None:
            resolved.append((rank, None))
        else:
            resolved.append((rank, _resolve_root(index, seen, memo)))
    return resolved


def merge_ai_decisions(
    merged: Sequence[tuple[ShortlistItem, ShortlistRankDraft, ShortlistItem | None]],
    candidate_count: int,
    max_reason_chars: int,
) -> list[ItemDecision]:
    ranked = [entry for entry in merged if entry[2] is None]
    ranked.sort(key=lambda entry: entry[0].post_item_id)
    ranked.sort(key=lambda entry: entry[0].item_date, reverse=True)
    ranked.sort(key=lambda entry: entry[1].score, reverse=True)

    selected = ranked[:candidate_count]
    decisions: list[ItemDecision] = []
    for rank, (item, draft, _) in enumerate(selected, start=1):
        decisions.append(
            ItemDecision(
                post_item_id=item.post_item_id,
                decision=PostDecision.SHORTLISTED,
                rank=rank,
                reason=_truncate_reason(draft.reason, max_reason_chars),
            )
        )
    for item, draft, _ in ranked[len(selected):]:
        decisions.append(
            ItemDecision(
                post_item_id=item.post_item_id,
                decision=PostDecision.FILTERED_OUT,
                reason=_truncate_reason(draft.reason, max_reason_chars),
            )
        )
    for item, draft, root in merged:
        if root is not None:
            decisions.append(
                ItemDecision(
                    post_item_id=item.post_item_id,
                    decision=PostDecision.DUPLICATE,
                    duplicate_of_id=root.post_item_id,
                    reason=_truncate_reason(draft.reason, max_reason_chars),
                )
            )
    return decisions


def fallback_decisions(
    survivors: Sequence[ShortlistItem],
    candidate_count: int,
) -> list[ItemDecision]:
    groups: dict[str, list[ShortlistItem]] = {}
    for item in survivors:
        groups.setdefault(item.source, []).append(item)
    for group in groups.values():
        group.sort(key=lambda item: item.post_item_id)
        group.sort(key=lambda item: normalize_title(item.title))
        group.sort(key=lambda item: item.item_date, reverse=True)

    sources = sorted(groups)
    sources.sort(key=lambda source: groups[source][0].item_date, reverse=True)

    selected: list[ShortlistItem] = []
    round_index = 0
    while len(selected) < candidate_count:
        added = False
        for source in sources:
            group = groups[source]
            if round_index >= len(group):
                continue
            selected.append(group[round_index])
            added = True
            if len(selected) >= candidate_count:
                break
        if not added:
            break
        round_index += 1

    selected_ids = {item.post_item_id for item in selected}
    decisions: list[ItemDecision] = []
    for rank, item in enumerate(selected, start=1):
        decisions.append(
            ItemDecision(
                post_item_id=item.post_item_id,
                decision=PostDecision.SHORTLISTED,
                rank=rank,
                reason=FALLBACK_REASON,
            )
        )
    for item in survivors:
        if item.post_item_id not in selected_ids:
            decisions.append(
                ItemDecision(
                    post_item_id=item.post_item_id,
                    decision=PostDecision.FILTERED_OUT,
                    reason=FALLBACK_REASON,
                )
            )
    return decisions


def _truncate_reason(reason: str | None, max_chars: int) -> str | None:
    return (reason or "")[:max_chars].strip() or None


class ShortlistService:
    def __init__(
        self,
        repository: PostRepository,
        lifecycle: PostLifecycle,
        ai_client: AIClient,
        settings: Settings,
    ) -> None:
        self.repository = repository
        self.lifecycle = lifecycle
        self.ai_client = ai_client
        self.settings = settings

    async def generate(
        self,
        post_id: int,
        *,
        actor_type: PostActor,
        actor_id: str | None,
    ) -> ShortlistOutcome:
        started = time.perf_counter()
        try:
            outcome, status = await self._generate(
                post_id,
                actor_type=actor_type,
                actor_id=actor_id,
            )
        except InvalidPostTransition as exc:
            self._log(
                post_id,
                exc.current_status.value,
                actor_type,
                actor_id,
                "rejected",
                started,
            )
            raise
        except PostNotFound:
            self._log(
                post_id,
                "missing",
                actor_type,
                actor_id,
                "rejected",
                started,
            )
            raise
        except ShortlistFailed:
            post = self.repository.get_post(post_id)
            status = post["status"] if post is not None else "missing"
            self._log(post_id, status, actor_type, actor_id, "rejected", started)
            raise

        self._log(post_id, status, actor_type, actor_id, "ok", started)
        return outcome

    async def _generate(
        self,
        post_id: int,
        *,
        actor_type: PostActor,
        actor_id: str | None,
    ) -> tuple[ShortlistOutcome, str]:
        post = self.repository.get_post(post_id)
        if post is None:
            raise PostNotFound(post_id)

        status = PostStatus(post["status"])
        regenerated = status is PostStatus.REVIEW
        allowed = status is PostStatus.COLLECTING or (
            status is PostStatus.REVIEW and post["shortlist_message_id"] is None
        )
        if not allowed:
            raise InvalidPostTransition(
                status,
                allowed_shortlist_statuses(post),
            )

        items = [
            self._to_item(row)
            for row in self.repository.list_post_items(post_id)
        ]

        if not items:
            return await self._cancel_empty(post_id, status, actor_type, actor_id)

        items_by_id = {item.post_item_id: item for item in items}
        survivors, duplicate_decisions = dedupe_exact(items)
        ordered = sorted(survivors, key=lambda item: item.post_item_id)
        ordered.sort(key=lambda item: item.item_date, reverse=True)

        batch_size = self.settings.shortlist_batch_size
        batches = [
            ordered[index:index + batch_size]
            for index in range(0, len(ordered), batch_size)
        ]

        prompt_tokens = 0
        completion_tokens = 0
        model = self.ai_client.name
        error: str | None = None
        merged: list[
            tuple[ShortlistItem, ShortlistRankDraft, ShortlistItem | None]
        ] = []

        for batch_index, batch in enumerate(batches, start=1):
            request = ShortlistRequest(
                period_start=date.fromisoformat(post["period_start"]),
                period_end=date.fromisoformat(post["period_end"]),
                current_date=self._current_date(),
                items=batch,
                summary_max_chars=self.settings.shortlist_summary_max_chars,
                max_reason_chars=self.settings.shortlist_max_reason_chars,
                temperature=self.settings.shortlist_ai_temperature,
                max_attempts=self.settings.shortlist_max_attempts,
                post_id=post_id,
                batch=batch_index,
            )
            try:
                result: ShortlistResult = await self.ai_client.rank_shortlist(
                    request
                )
                resolved = validate_batch(batch, result.draft)
            except Exception as exc:
                error = (
                    f"batch {batch_index}/{len(batches)} failed: {exc}"
                )[:2000]
                break

            prompt_tokens += result.prompt_tokens
            completion_tokens += result.completion_tokens
            model = result.model or model
            for local_index, (draft, root_index) in enumerate(
                resolved,
                start=1,
            ):
                item = batch[local_index - 1]
                root = batch[root_index - 1] if root_index is not None else None
                merged.append((item, draft, root))

        mode = "ai"
        if error is not None:
            if not self.settings.shortlist_fallback_enabled:
                run_id = self.repository.insert_failed_shortlist_run(
                    post_id,
                    mode="ai",
                    model=model,
                    prompt_version=SHORTLIST_PROMPT_VERSION,
                    batch_size=batch_size,
                    batch_count=len(batches),
                    item_count=len(items),
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    error=error,
                )
                raise ShortlistFailed(run_id, error)

            mode = "fallback"
            decisions = [
                *duplicate_decisions,
                *fallback_decisions(
                    ordered,
                    self.settings.shortlist_candidate_count,
                ),
            ]
        else:
            ai_decisions = merge_ai_decisions(
                merged,
                self.settings.shortlist_candidate_count,
                self.settings.shortlist_max_reason_chars,
            )
            decisions = [*duplicate_decisions, *ai_decisions]

        candidate_count = sum(
            1
            for decision in decisions
            if decision.decision is PostDecision.SHORTLISTED
        )
        run = {
            "mode": mode,
            "model": model,
            "prompt_version": SHORTLIST_PROMPT_VERSION,
            "batch_size": batch_size,
            "batch_count": len(batches),
            "item_count": len(items),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "error": error if mode == "fallback" else None,
        }
        decision_rows = [
            self._snapshot_row(items_by_id[decision.post_item_id], decision)
            for decision in decisions
        ]

        updated_post, run_row = self.repository.apply_shortlist(
            post_id,
            expected_status=status,
            new_status=PostStatus.REVIEW,
            run=run,
            decisions=decision_rows,
            actor_type=actor_type,
            actor_id=actor_id,
            regenerated=regenerated,
            candidate_count=candidate_count,
        )
        next_post = self.lifecycle.create_next_collecting_post(
            updated_post,
            expected_status=PostStatus.REVIEW,
        )
        detail = self.repository.get_post_detail(post_id)
        if detail is None:
            raise PostNotFound(post_id)
        return (
            ShortlistOutcome(
                post=detail,
                run=run_row,
                candidates=self.repository.list_candidates(post_id),
                next_post_id=int(next_post["id"]),
            ),
            PostStatus.REVIEW.value,
        )

    async def _cancel_empty(
        self,
        post_id: int,
        status: PostStatus,
        actor_type: PostActor,
        actor_id: str | None,
    ) -> tuple[ShortlistOutcome, str]:
        cancelled = self.lifecycle.transition(
            post_id,
            PostStatus.CANCELLED,
            expected_status=status,
            event=PostEventType.CANCELLED,
            actor_type=actor_type,
            actor_id=actor_id,
            metadata={"reason": "no_items"},
            cancel_reason="no_items",
            cancelled_at=utcnow(),
        )
        next_post = self.lifecycle.create_next_collecting_post(
            cancelled,
            expected_status=PostStatus.CANCELLED,
        )
        detail = self.repository.get_post_detail(post_id)
        if detail is None:
            raise PostNotFound(post_id)
        return (
            ShortlistOutcome(
                post=detail,
                run=None,
                candidates=[],
                next_post_id=int(next_post["id"]),
            ),
            PostStatus.CANCELLED.value,
        )

    def _current_date(self) -> date:
        zone = ZoneInfo(self.settings.week_timezone)
        return datetime.now(timezone.utc).astimezone(zone).date()

    @staticmethod
    def _to_item(row: Mapping[str, Any]) -> ShortlistItem:
        item_date = row["item_date"]
        if isinstance(item_date, str):
            item_date = datetime.fromisoformat(item_date)
        if item_date.tzinfo is None:
            item_date = item_date.replace(tzinfo=timezone.utc)
        return ShortlistItem(
            post_item_id=int(row["post_item_id"]),
            news_item_id=int(row["news_item_id"]),
            title=row["title"] or "",
            summary=row["summary"] or "",
            url=row["url"] or "",
            canonical_url=row["canonical_url"] or "",
            tags=list(row["tags"] or []),
            source=row["source"] or "",
            item_date=item_date,
        )

    @staticmethod
    def _snapshot_row(
        item: ShortlistItem,
        decision: ItemDecision,
    ) -> dict[str, Any]:
        return {
            "post_item_id": item.post_item_id,
            "decision": decision.decision.value,
            "rank": decision.rank,
            "duplicate_of_id": decision.duplicate_of_id,
            "decision_reason": decision.reason,
            "title_snapshot": item.title,
            "summary_snapshot": item.summary,
            "url_snapshot": item.url,
            "canonical_url_snapshot": item.canonical_url,
            "tags_snapshot": list(item.tags),
            "source_snapshot": item.source,
            "item_date_snapshot": item.item_date,
        }

    @staticmethod
    def _log(
        post_id: int,
        status: str,
        actor_type: PostActor,
        actor_id: str | None,
        outcome: str,
        started: float,
    ) -> None:
        log_post_transition(
            post_id=post_id,
            status=status,
            action="shortlisted",
            actor_type=actor_type,
            actor_id=actor_id,
            outcome=outcome,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
