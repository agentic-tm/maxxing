from __future__ import annotations

from typing import Any

from app.config import Settings
from app.services.posts.models import (
    BallotValidationError,
    BotStateValidationError,
    PostActor,
)
from app.services.posts.repository import PostRepository

DEADLINE_ACTIONS = frozenset({"notify", "close", "extend", "wait", "cancel"})


class BallotService:
    def __init__(self, repository: PostRepository, settings: Settings) -> None:
        self.repository = repository
        self.settings = settings

    def submit_ballot(
        self,
        post_id: int,
        user_id: str,
        post_item_ids: list[int],
        *,
        actor_type: PostActor,
        actor_id: str | None = None,
        interaction_id: str | None = None,
    ) -> dict[str, Any]:
        picks = self._validate_picks(post_item_ids)
        return self.repository.submit_ballot(
            post_id,
            user_id,
            picks,
            actor_type=actor_type,
            actor_id=actor_id,
            interaction_id=interaction_id,
        )

    def withdraw_ballot(
        self,
        post_id: int,
        user_id: str,
        *,
        actor_type: PostActor,
        actor_id: str | None = None,
        interaction_id: str | None = None,
    ) -> dict[str, Any]:
        return self.repository.withdraw_ballot(
            post_id,
            user_id,
            actor_type=actor_type,
            actor_id=actor_id,
            interaction_id=interaction_id,
        )

    def extend_ballot_deadline(
        self,
        post_id: int,
        *,
        actor_type: PostActor,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        return self.repository.extend_ballot_deadline(
            post_id,
            extension_hours=self.settings.ballot_extension_hours,
            max_extensions=self.settings.ballot_max_extensions,
            actor_type=actor_type,
            actor_id=actor_id,
        )

    def close_ballots(
        self,
        post_id: int,
        *,
        actor_type: PostActor,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        return self.repository.close_ballots(
            post_id,
            max_picks=self.settings.ballot_max_picks,
            min_ballots=self.settings.ballot_min_ballots,
            actor_type=actor_type,
            actor_id=actor_id,
        )

    def record_bot_state(
        self,
        post_id: int,
        *,
        reminder_sent: bool | None,
        deadline_action: str | None,
        actor_type: PostActor,
        actor_id: str | None = None,
        interaction_id: str | None = None,
    ) -> dict[str, Any]:
        if reminder_sent is None and deadline_action is None:
            raise BotStateValidationError(
                "At least one of reminder_sent or deadline_action is required",
                {"reason": "empty"},
            )
        if (
            deadline_action is not None
            and deadline_action not in DEADLINE_ACTIONS
        ):
            raise BotStateValidationError(
                "deadline_action must be one of "
                + ", ".join(sorted(DEADLINE_ACTIONS)),
                {
                    "deadline_action": deadline_action,
                    "allowed": sorted(DEADLINE_ACTIONS),
                },
            )
        return self.repository.record_bot_state(
            post_id,
            reminder_sent=reminder_sent,
            deadline_action=deadline_action,
            actor_type=actor_type,
            actor_id=actor_id,
            interaction_id=interaction_id,
        )

    def _validate_picks(self, post_item_ids: list[int]) -> list[int]:
        picks = list(post_item_ids)
        max_picks = self.settings.ballot_max_picks
        if not picks:
            raise BallotValidationError(
                "A ballot needs at least one pick",
                {"reason": "empty"},
            )
        if len(picks) > max_picks:
            raise BallotValidationError(
                f"A ballot allows at most {max_picks} picks",
                {"reason": "too_many", "max_picks": max_picks},
            )
        seen: set[int] = set()
        duplicates: set[int] = set()
        for pick in picks:
            if pick in seen:
                duplicates.add(pick)
            seen.add(pick)
        if duplicates:
            raise BallotValidationError(
                "A ballot cannot repeat a pick",
                {
                    "reason": "duplicate",
                    "duplicate_post_item_ids": sorted(duplicates),
                },
            )
        return picks
