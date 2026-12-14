from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from typing import Any

from app.ai.client import AIClient
from app.ai.prompts import BODY_PROMPT_VERSION
from app.ai.schemas import BodyItem, BodyRequest
from app.config import Settings
from app.db import utcnow
from app.services.posts.models import (
    BodyFailed,
    InvalidPostTransition,
    PostActor,
    PostNotFound,
    PostStatus,
)
from app.services.posts.repository import PostRepository

BODY_STATUSES = frozenset({PostStatus.SELECTED, PostStatus.READY})


def _cap_at_word(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    window = text[:max_chars]
    boundary = max(
        window.rfind(" "),
        window.rfind("\n"),
        window.rfind("\t"),
    )
    if boundary > 0:
        window = window[:boundary]
    return window.rstrip()


def _description(item: Mapping[str, Any]) -> str:
    return (item.get("blurb") or item.get("summary") or "").strip()


def _assemble(
    intro: str,
    items: Sequence[Mapping[str, Any]],
    descriptions: Sequence[str],
) -> str:
    blocks = []
    for item, description in zip(items, descriptions, strict=True):
        title = item.get("title") or ""
        url = item.get("url") or ""
        position = item.get("position")
        header = f"{position}. {title}" if position is not None else title
        block = f"{header}\n{url}" if url else header
        if description:
            block = f"{block}\n{description}"
        blocks.append(block)

    parts = [intro, *blocks] if intro else list(blocks)
    return "\n\n".join(parts)


def render_body(
    intro: str,
    items: Sequence[Mapping[str, Any]],
    *,
    intro_max_chars: int,
    item_max_chars: int,
    total_max_chars: int,
) -> str:
    intro = _cap_at_word(intro, intro_max_chars)
    descriptions = [
        _cap_at_word(_description(item), item_max_chars) for item in items
    ]
    body = _assemble(intro, items, descriptions)
    if len(body) <= total_max_chars:
        return body

    overflow = len(body) - total_max_chars
    if intro:
        allowed = len(intro) - overflow
        intro = _cap_at_word(intro, allowed) if allowed > 0 else ""
        body = _assemble(intro, items, descriptions)

    for index in range(len(descriptions) - 1, -1, -1):
        if len(body) <= total_max_chars:
            break
        overflow = len(body) - total_max_chars
        allowed = len(descriptions[index]) - overflow
        descriptions[index] = (
            _cap_at_word(descriptions[index], allowed) if allowed > 0 else ""
        )
        body = _assemble(intro, items, descriptions)

    if len(body) > total_max_chars:
        body = _cap_at_word(body, total_max_chars)
    return body


def fallback_intro(titles: Sequence[str], max_chars: int) -> str:
    cleaned = [title.strip() for title in titles if title and title.strip()]
    if not cleaned:
        intro = "This week in Timișoara tech."
    elif len(cleaned) == 1:
        intro = f"This week in Timișoara tech: {cleaned[0]}."
    elif len(cleaned) == 2:
        intro = f"This week in Timișoara tech: {cleaned[0]} and {cleaned[1]}."
    else:
        first, second, third = cleaned[:3]
        intro = (
            f"This week in Timișoara tech: {first}, {second}, and {third}."
        )
    return _cap_at_word(intro, max_chars)


class BodyService:
    def __init__(
        self,
        repository: PostRepository,
        settings: Settings,
        ai_client: AIClient,
    ) -> None:
        self.repository = repository
        self.settings = settings
        self.ai_client = ai_client

    async def generate(
        self,
        post_id: int,
        *,
        actor_type: PostActor,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        post = self.repository.get_post(post_id)
        if post is None:
            raise PostNotFound(post_id)

        status = PostStatus(post["status"])
        if status not in BODY_STATUSES:
            raise InvalidPostTransition(status, BODY_STATUSES)

        rows = self.repository.list_body_items(post_id)
        if not rows:
            raise InvalidPostTransition(status, frozenset())

        request = BodyRequest(
            period_start=date.fromisoformat(post["period_start"]),
            period_end=date.fromisoformat(post["period_end"]),
            tone=self.settings.post_body_tone,
            items=[self._to_item(row) for row in rows],
            intro_max_chars=self.settings.post_body_intro_max_chars,
            item_max_chars=self.settings.post_body_item_max_chars,
            temperature=self.settings.post_body_ai_temperature,
            max_attempts=self.settings.post_body_max_attempts,
            post_id=post_id,
        )

        error: str | None = None
        try:
            result = await self.ai_client.generate_body_intro(request)
        except Exception as exc:
            error = (str(exc) or type(exc).__name__)[:2000]
            if not self.settings.post_body_fallback_enabled:
                run_id = self.repository.insert_failed_body_run(
                    post_id,
                    model=self.ai_client.name,
                    prompt_version=BODY_PROMPT_VERSION,
                    prompt_tokens=0,
                    completion_tokens=0,
                    error=error,
                )
                raise BodyFailed(run_id, error) from exc
            intro = fallback_intro(
                [row["title"] for row in rows],
                self.settings.post_body_intro_max_chars,
            )
            mode = "fallback"
            model = self.ai_client.name
            prompt_tokens = 0
            completion_tokens = 0
        else:
            intro = _cap_at_word(
                result.draft.intro,
                self.settings.post_body_intro_max_chars,
            )
            mode = "ai"
            model = result.model or self.ai_client.name
            prompt_tokens = result.prompt_tokens
            completion_tokens = result.completion_tokens

        body = render_body(
            intro,
            rows,
            intro_max_chars=self.settings.post_body_intro_max_chars,
            item_max_chars=self.settings.post_body_item_max_chars,
            total_max_chars=self.settings.post_body_total_max_chars,
        )
        run = {
            "mode": mode,
            "model": model,
            "prompt_version": BODY_PROMPT_VERSION,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "error": error if mode == "fallback" else None,
        }
        updated_post, run_row = self.repository.apply_body(
            post_id,
            expected_status=status,
            run=run,
            body=body,
            body_mode=mode,
            body_intro=intro,
            generated_at=utcnow(),
            actor_type=actor_type,
            actor_id=actor_id,
        )

        return {
            "post_id": post_id,
            "status": updated_post["status"],
            "body_intro": updated_post["body_intro"],
            "body": updated_post["body"],
            "body_mode": updated_post["body_mode"],
            "body_run_id": updated_post["body_run_id"],
            "generated_at": updated_post["body_generated_at"],
            "model": updated_post["body_model"],
            "prompt_tokens": updated_post["body_prompt_tokens"],
            "completion_tokens": updated_post["body_completion_tokens"],
            "error": run_row["error"],
            "items": rows,
        }

    def publish(
        self,
        post_id: int,
        message_id: str,
        channel_id: str,
        *,
        actor_type: PostActor,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        return self.repository.publish_post(
            post_id,
            message_id=message_id,
            channel_id=channel_id,
            actor_type=actor_type,
            actor_id=actor_id,
        )

    @staticmethod
    def _to_item(row: Mapping[str, Any]) -> BodyItem:
        item_date = row["item_date"]
        if isinstance(item_date, str):
            item_date = datetime.fromisoformat(item_date)
        if item_date.tzinfo is None:
            item_date = item_date.replace(tzinfo=timezone.utc)
        return BodyItem(
            post_item_id=int(row["post_item_id"]),
            title=row["title"] or "",
            summary=row["summary"] or "",
            url=row["url"] or "",
            canonical_url=row["canonical_url"] or "",
            tags=list(row["tags"] or []),
            source=row["source"] or "",
            item_date=item_date,
            blurb=row.get("blurb"),
        )
