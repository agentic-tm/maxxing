from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from app.config import Settings
from app.services.posts.models import (
    ALLOWED_TRANSITIONS,
    InvalidPostTransition,
    PostNotFound,
    PostStatus,
    current_week_period,
    next_week_period,
)
from app.services.posts.repository import PostRepository


def _period_start_of(post: Mapping[str, Any]) -> date:
    value = post["period_start"]
    return date.fromisoformat(value) if isinstance(value, str) else value


class PostLifecycle:
    def __init__(self, repository: PostRepository, settings: Settings) -> None:
        self.repository = repository
        self.settings = settings

    def _current_period(self, now: datetime | None) -> tuple[date, date]:
        return current_week_period(
            now,
            self.settings.week_timezone,
            self.settings.week_start_day,
        )

    def ensure_collecting_post(
        self,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        period_start, period_end = self._current_period(now)
        return self.repository.ensure_collecting_post(period_start, period_end)

    def create_next_collecting_post(
        self,
        post: Mapping[str, Any],
        now: datetime | None = None,
    ) -> dict[str, Any]:
        status = PostStatus(post["status"])
        if status is not PostStatus.REVIEW:
            raise InvalidPostTransition(status, ALLOWED_TRANSITIONS[status])

        period_start, period_end = next_week_period(
            _period_start_of(post),
            now,
            self.settings.week_timezone,
            self.settings.week_start_day,
        )
        return self.repository.ensure_collecting_post(period_start, period_end)

    def attach_digest(self, digest_id: int) -> int:
        post = self.repository.get_collecting_post()
        if post is None:
            post = self.ensure_collecting_post()
        return self.repository.attach_digest(int(post["id"]), digest_id)

    def locked_post_for_email(self, email_id: int) -> dict[str, Any] | None:
        return self.repository.locked_post_for_email(email_id)

    def transition(
        self,
        post_id: int,
        new_status: PostStatus | str,
        *,
        expected_status: PostStatus | str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        if expected_status is None:
            post = self.repository.get_post(post_id)
            if post is None:
                raise PostNotFound(post_id)
            expected_status = post["status"]
        return self.repository.transition(
            post_id,
            expected_status,
            new_status,
            fields,
        )
