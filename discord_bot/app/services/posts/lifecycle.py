from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from app.config import Settings
from app.log_config import current_request_id, log_event
from app.services.posts.models import (
    ALLOWED_TRANSITIONS,
    InvalidPostTransition,
    PostActor,
    PostEventType,
    PostNotFound,
    PostStatus,
    current_week_period,
    next_week_period,
)
from app.services.posts.repository import PostRepository

logger = logging.getLogger(__name__)


def _period_start_of(post: Mapping[str, Any]) -> date:
    value = post["period_start"]
    return date.fromisoformat(value) if isinstance(value, str) else value


def log_post_transition(
    *,
    post_id: int,
    status: str,
    action: str,
    actor_type: PostActor,
    actor_id: str | None,
    outcome: str,
    duration_ms: float,
) -> None:
    log_event(
        logger,
        logging.INFO,
        "post_transition",
        post_id=post_id,
        status=status,
        action=action,
        actor_type=actor_type.value,
        actor_id=actor_id,
        outcome=outcome,
        duration_ms=duration_ms,
    )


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
        *,
        reason: str = "bootstrap",
    ) -> dict[str, Any]:
        period_start, period_end = self._current_period(now)
        return self.repository.ensure_collecting_post(
            period_start,
            period_end,
            reason=reason,
        )

    def create_next_collecting_post(
        self,
        post: Mapping[str, Any],
        now: datetime | None = None,
        *,
        expected_status: PostStatus | str = PostStatus.REVIEW,
    ) -> dict[str, Any]:
        status = PostStatus(post["status"])
        expected = PostStatus(expected_status)
        if status is not expected:
            raise InvalidPostTransition(status, ALLOWED_TRANSITIONS[status])

        period_start, period_end = next_week_period(
            _period_start_of(post),
            now,
            self.settings.week_timezone,
            self.settings.week_start_day,
        )
        return self.repository.ensure_collecting_post(
            period_start,
            period_end,
            reason="next_week",
        )

    def attach_digest(self, digest_id: int) -> int:
        post = self.repository.get_collecting_post()
        if post is None:
            post = self.ensure_collecting_post()
        return self.repository.attach_digest(int(post["id"]), digest_id)

    def locked_post_for_email(self, email_id: int) -> dict[str, Any] | None:
        return self.repository.locked_post_for_email(email_id)

    def record_review_message(
        self,
        post_id: int,
        *,
        message_id: str,
        channel_id: str,
        actor_type: PostActor = PostActor.BOT,
        actor_id: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        return self.repository.record_review_message(
            post_id,
            message_id=message_id,
            channel_id=channel_id,
            ballot_window_hours=self.settings.ballot_window_hours,
            actor_type=actor_type,
            actor_id=actor_id,
        )

    def cancel(
        self,
        post_id: int,
        *,
        reason: str,
        actor_type: PostActor = PostActor.ADMIN,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        result = self.repository.cancel_post(
            post_id,
            reason=reason,
            actor_type=actor_type,
            actor_id=actor_id,
        )
        previous_status = result.pop("previous_status")
        replacement_post_id = None
        if (
            previous_status == PostStatus.COLLECTING.value
            and not result["already_cancelled"]
        ):
            replacement = self.ensure_collecting_post(reason="cancel")
            replacement_post_id = int(replacement["id"])
        result["replacement_post_id"] = replacement_post_id
        return result

    def transition(
        self,
        post_id: int,
        new_status: PostStatus | str,
        *,
        expected_status: PostStatus | str | None = None,
        event: PostEventType,
        actor_type: PostActor = PostActor.SYSTEM,
        actor_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        action = event.value
        try:
            if expected_status is None:
                post = self.repository.get_post(post_id)
                if post is None:
                    raise PostNotFound(post_id)
                expected_status = post["status"]
            result = self.repository.transition(
                post_id,
                expected_status,
                new_status,
                fields,
                event=event,
                actor_type=actor_type,
                actor_id=actor_id,
                metadata=metadata,
            )
        except InvalidPostTransition as exc:
            log_post_transition(
                post_id=post_id,
                status=exc.current_status.value,
                action=action,
                actor_type=actor_type,
                actor_id=actor_id,
                outcome="rejected",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            raise
        except PostNotFound:
            log_post_transition(
                post_id=post_id,
                status="missing",
                action=action,
                actor_type=actor_type,
                actor_id=actor_id,
                outcome="rejected",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            raise
        except Exception as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            try:
                self.repository.record_failure(
                    post_id,
                    action=action,
                    actor_type=actor_type,
                    actor_id=actor_id,
                    error=str(exc)[:2000],
                    request_id=current_request_id(),
                )
            except Exception:
                logger.warning(
                    "Failed to record failed Post event post_id=%s",
                    post_id,
                    exc_info=True,
                )
            log_post_transition(
                post_id=post_id,
                status="unknown",
                action=action,
                actor_type=actor_type,
                actor_id=actor_id,
                outcome="error",
                duration_ms=duration_ms,
            )
            raise

        log_post_transition(
            post_id=post_id,
            status=result["status"],
            action=action,
            actor_type=actor_type,
            actor_id=actor_id,
            outcome="ok",
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return result
