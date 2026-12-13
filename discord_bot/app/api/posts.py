from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.auth import AuthContext, require_admin_token, require_bot_token
from app.api.errors import domain_error
from app.api.idempotency import IdempotentResult, run_idempotent
from app.services.idempotency import fingerprint_request
from app.services.posts.models import (
    InvalidPostTransition,
    PostNotFound,
    ReviewMessageConflict,
)
from app.services.posts.shortlist import ShortlistFailed

router = APIRouter(prefix="/posts", tags=["posts"])


class ReviewMessageBody(BaseModel):
    message_id: str = Field(min_length=1, max_length=100)
    channel_id: str = Field(min_length=1, max_length=100)


def _invalid_state(exc: InvalidPostTransition):
    return domain_error(
        409,
        "invalid_state",
        str(exc),
        {
            "current_status": exc.current_status.value,
            "allowed_statuses": sorted(
                status.value for status in exc.allowed_statuses
            ),
        },
    )


def _response(result: IdempotentResult) -> JSONResponse:
    response = JSONResponse(
        status_code=result.status_code,
        content=result.body,
    )
    if result.replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return response


@router.post("/{post_id}/shortlist")
async def generate_shortlist(
    post_id: int,
    request: Request,
    ctx: AuthContext = Depends(require_admin_token),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
) -> JSONResponse:
    settings = request.app.state.settings
    service = request.app.state.shortlist_service

    async def action():
        try:
            outcome = await service.generate(
                post_id,
                actor_type=ctx.actor_type,
                actor_id=ctx.actor_id,
            )
        except PostNotFound:
            raise domain_error(404, "not_found", "Post not found")
        except InvalidPostTransition as exc:
            raise _invalid_state(exc)
        except ShortlistFailed as exc:
            raise domain_error(
                502,
                "shortlist_failed",
                "Shortlist generation failed",
                {"run_id": exc.run_id, "error": exc.error},
            )
        return 200, outcome.body()

    result = await run_idempotent(
        request.app.state.idempotency_store,
        scope="posts.shortlist",
        key=idempotency_key,
        request_hash=fingerprint_request(
            "POST",
            f"/api/v1/posts/{post_id}/shortlist",
            None,
        ),
        ttl_hours=settings.idempotency_ttl_hours,
        action=action,
    )
    return _response(result)


@router.post("/{post_id}/review-message")
async def record_review_message(
    post_id: int,
    body: ReviewMessageBody,
    request: Request,
    ctx: AuthContext = Depends(require_bot_token),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
) -> JSONResponse:
    settings = request.app.state.settings
    lifecycle = request.app.state.post_lifecycle
    repository = request.app.state.post_repository

    async def action():
        try:
            _, already_recorded = lifecycle.record_review_message(
                post_id,
                message_id=body.message_id,
                channel_id=body.channel_id,
                actor_type=ctx.actor_type,
                actor_id=ctx.actor_id,
            )
        except PostNotFound:
            raise domain_error(404, "not_found", "Post not found")
        except InvalidPostTransition as exc:
            raise _invalid_state(exc)
        except ReviewMessageConflict as exc:
            raise domain_error(
                409,
                "review_message_conflict",
                "A different review message is already stored",
                {
                    "stored_message_id": exc.stored_message_id,
                    "stored_channel_id": exc.stored_channel_id,
                },
            )
        detail = repository.get_post_detail(post_id)
        return 200, {"post": detail, "already_recorded": already_recorded}

    result = await run_idempotent(
        request.app.state.idempotency_store,
        scope="posts.review_message",
        key=idempotency_key,
        request_hash=fingerprint_request(
            "POST",
            f"/api/v1/posts/{post_id}/review-message",
            body,
        ),
        ttl_hours=settings.idempotency_ttl_hours,
        action=action,
    )
    return _response(result)
