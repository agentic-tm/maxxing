from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from zoneinfo import ZoneInfo


class PostStatus(StrEnum):
    COLLECTING = "collecting"
    REVIEW = "review"
    SELECTED = "selected"
    READY = "ready"
    PUBLISHED = "published"
    CANCELLED = "cancelled"


class PostDecision(StrEnum):
    PENDING = "pending"
    SHORTLISTED = "shortlisted"
    SELECTED = "selected"
    NOT_CHOSEN = "not_chosen"
    FILTERED_OUT = "filtered_out"
    DUPLICATE = "duplicate"


class PostActor(StrEnum):
    BOT = "bot"
    ADMIN = "admin"
    SCHEDULER = "scheduler"
    SYSTEM = "system"


class PostEventType(StrEnum):
    CREATED = "created"
    SHORTLISTED = "shortlisted"
    REVIEW_POSTED = "review_posted"
    BALLOT_SUBMITTED = "ballot_submitted"
    BALLOT_WITHDRAWN = "ballot_withdrawn"
    EXTENDED = "extended"
    REMINDER_SENT = "reminder_sent"
    DEADLINE_ACTION = "deadline_action"
    CLOSED = "closed"
    BODY_GENERATED = "body_generated"
    PUBLISHED = "published"
    CANCELLED = "cancelled"
    FAILED = "failed"


ALLOWED_TRANSITIONS: Mapping[PostStatus, frozenset[PostStatus]] = {
    PostStatus.COLLECTING: frozenset({PostStatus.REVIEW, PostStatus.CANCELLED}),
    PostStatus.REVIEW: frozenset(
        {PostStatus.REVIEW, PostStatus.SELECTED, PostStatus.CANCELLED}
    ),
    PostStatus.SELECTED: frozenset({PostStatus.READY, PostStatus.CANCELLED}),
    PostStatus.READY: frozenset(
        {PostStatus.READY, PostStatus.PUBLISHED, PostStatus.CANCELLED}
    ),
    PostStatus.PUBLISHED: frozenset(),
    PostStatus.CANCELLED: frozenset(),
}


class InvalidPostTransition(Exception):
    def __init__(
        self,
        current_status: PostStatus,
        allowed_statuses: frozenset[PostStatus],
    ) -> None:
        self.current_status = current_status
        self.allowed_statuses = allowed_statuses
        allowed = (
            ", ".join(sorted(status.value for status in allowed_statuses))
            or "nothing"
        )
        super().__init__(
            f"Cannot transition from {current_status.value}; allowed: {allowed}"
        )


class PostNotFound(Exception):
    def __init__(self, post_id: int) -> None:
        self.post_id = post_id
        super().__init__(f"Post {post_id} not found")


class ReviewMessageConflict(Exception):
    def __init__(self, stored_message_id: str, stored_channel_id: str | None) -> None:
        self.stored_message_id = stored_message_id
        self.stored_channel_id = stored_channel_id
        super().__init__(
            f"Review message already stored as {stored_message_id!r}"
        )


def validate_transition(
    current_status: PostStatus | str,
    new_status: PostStatus | str,
) -> None:
    current = PostStatus(current_status)
    target = PostStatus(new_status)
    allowed = ALLOWED_TRANSITIONS[current]
    if target not in allowed:
        raise InvalidPostTransition(current, allowed)


def _zone(tz: str | ZoneInfo) -> ZoneInfo:
    return tz if isinstance(tz, ZoneInfo) else ZoneInfo(tz)


def _local_date(now: datetime, tz: ZoneInfo) -> date:
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(tz).date()


def week_start_for(day: date, start_day: int = 0) -> date:
    return day - timedelta(days=(day.weekday() - start_day) % 7)


def current_week_period(
    now: datetime | None = None,
    tz: str | ZoneInfo = "Europe/Bucharest",
    start_day: int = 0,
) -> tuple[date, date]:
    moment = now or datetime.now(timezone.utc)
    start = week_start_for(_local_date(moment, _zone(tz)), start_day)
    return start, start + timedelta(days=6)


def next_week_period(
    after_period_start: date,
    now: datetime | None = None,
    tz: str | ZoneInfo = "Europe/Bucharest",
    start_day: int = 0,
) -> tuple[date, date]:
    current_start, _ = current_week_period(now, tz, start_day)
    start = max(after_period_start + timedelta(days=7), current_start)
    return start, start + timedelta(days=6)
