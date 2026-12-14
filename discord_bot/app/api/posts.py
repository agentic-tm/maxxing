from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.auth import AuthContext, require_admin_token, require_bot_token
from app.api.errors import domain_error
from app.api.idempotency import IdempotentResult, run_idempotent
from app.services.idempotency import fingerprint_request
from app.services.posts.models import (
    AlreadyPublished,
    BallotClosed,
    BallotValidationError,
    BodyFailed,
    BotStateValidationError,
    ExtensionLimitReached,
    InvalidPostTransition,
    NoQuorum,
    PostDecision,
    PostNotFound,
    PostStatus,
    ReviewMessageConflict,
)
from app.services.posts.shortlist import ShortlistFailed

router = APIRouter(prefix="/posts", tags=["posts"])


class ReviewMessageBody(BaseModel):
    message_id: str = Field(min_length=1, max_length=100)
    channel_id: str = Field(min_length=1, max_length=100)


class BallotBody(BaseModel):
    post_item_ids: list[int]


class BotStateBody(BaseModel):
    reminder_sent: bool | None = None
    deadline_action: str | None = None


class PublishBody(BaseModel):
    message_id: str = Field(min_length=1, max_length=100)
    channel_id: str = Field(min_length=1, max_length=100)


class CancelBody(BaseModel):
    reason: str | None = None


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


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _not_found():
    return domain_error(404, "not_found", "Post not found")


def _validation_error(exc: BallotValidationError | BotStateValidationError):
    return domain_error(422, "validation_error", str(exc), dict(exc.context))


def _ballot_closed(exc: BallotClosed):
    return domain_error(
        409,
        "ballot_closed",
        "The ballot deadline has passed",
        {"ballot_deadline_at": _iso(exc.deadline)},
    )


def _extension_limit(exc: ExtensionLimitReached):
    return domain_error(
        409,
        "extension_limit_reached",
        "The extension limit is reached",
        {
            "max_extensions": exc.max_extensions,
            "ballot_extensions": exc.used,
        },
    )


def _no_quorum(exc: NoQuorum):
    return domain_error(
        409,
        "no_quorum",
        f"Close requires at least {exc.min_ballots} ballot(s)",
        {
            "ballot_count": exc.ballot_count,
            "min_ballots": exc.min_ballots,
        },
    )


def _body_failed(exc: BodyFailed):
    return domain_error(
        502,
        "body_failed",
        "Body generation failed",
        {"run_id": exc.run_id, "error": exc.error},
    )


def _already_published(exc: AlreadyPublished):
    return domain_error(
        409,
        "already_published",
        "The Post is already published",
        {
            "published_message_id": exc.stored_message_id,
            "published_channel_id": exc.stored_channel_id,
        },
    )


def _cancel_reason(reason: str | None) -> str:
    cleaned = (reason or "").strip()
    return cleaned[:200] or "admin"


@router.get("/current")
async def get_current_post(
    request: Request,
    ctx: AuthContext = Depends(require_bot_token),
) -> dict:
    repository = request.app.state.post_repository
    post = repository.get_current_post()
    if post is None:
        raise _not_found()
    detail = repository.get_post_detail(int(post["id"]))
    if detail is None:
        raise _not_found()
    return detail


@router.get("/collecting")
async def get_collecting_post(
    request: Request,
    ctx: AuthContext = Depends(require_bot_token),
) -> dict:
    repository = request.app.state.post_repository
    post = repository.get_collecting_post()
    if post is None:
        raise _not_found()
    detail = repository.get_post_detail(int(post["id"]))
    if detail is None:
        raise _not_found()
    return detail


@router.get("/{post_id}/candidates")
async def get_candidates(
    post_id: int,
    request: Request,
    ctx: AuthContext = Depends(require_bot_token),
) -> dict:
    repository = request.app.state.post_repository
    post = repository.get_post(post_id)
    if post is None:
        raise _not_found()
    detail = repository.get_post_detail(post_id)
    if detail is None:
        raise _not_found()
    items = (
        []
        if post["status"] == PostStatus.COLLECTING
        else repository.list_candidates(
            post_id,
            decisions=(
                PostDecision.SHORTLISTED,
                PostDecision.SELECTED,
                PostDecision.NOT_CHOSEN,
            ),
        )
    )
    return {
        "post_id": post_id,
        "status": post["status"],
        "ballot_count": detail["ballot_count"],
        "ballot_deadline_at": detail["ballot_deadline_at"],
        "ballot_extensions": detail["ballot_extensions"],
        "items": items,
    }


@router.get("/{post_id}/results")
async def get_results(
    post_id: int,
    request: Request,
    ctx: AuthContext = Depends(require_admin_token),
) -> dict:
    result = request.app.state.post_repository.get_results(post_id)
    if result is None:
        raise _not_found()
    return result


@router.get("/{post_id}")
async def get_post(
    post_id: int,
    request: Request,
    ctx: AuthContext = Depends(require_bot_token),
) -> dict:
    repository = request.app.state.post_repository
    detail = repository.get_post_detail(post_id)
    if detail is None:
        raise _not_found()
    return detail


@router.put("/{post_id}/ballots/{user_id}")
async def submit_ballot(
    post_id: int,
    user_id: str,
    body: BallotBody,
    request: Request,
    ctx: AuthContext = Depends(require_bot_token),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
) -> JSONResponse:
    settings = request.app.state.settings
    service = request.app.state.ballot_service

    async def action():
        try:
            result = service.submit_ballot(
                post_id,
                user_id,
                body.post_item_ids,
                actor_type=ctx.actor_type,
                actor_id=user_id,
                interaction_id=ctx.interaction_id,
            )
        except PostNotFound:
            raise _not_found()
        except InvalidPostTransition as exc:
            raise _invalid_state(exc)
        except BallotClosed as exc:
            raise _ballot_closed(exc)
        except BallotValidationError as exc:
            raise _validation_error(exc)
        return 200, result

    result = await run_idempotent(
        request.app.state.idempotency_store,
        scope="posts.ballot_submit",
        key=idempotency_key,
        request_hash=fingerprint_request(
            "PUT",
            f"/api/v1/posts/{post_id}/ballots/{user_id}",
            body,
        ),
        ttl_hours=settings.idempotency_ttl_hours,
        action=action,
    )
    return _response(result)


@router.delete("/{post_id}/ballots/{user_id}")
async def withdraw_ballot(
    post_id: int,
    user_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_bot_token),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
) -> JSONResponse:
    settings = request.app.state.settings
    service = request.app.state.ballot_service

    async def action():
        try:
            result = service.withdraw_ballot(
                post_id,
                user_id,
                actor_type=ctx.actor_type,
                actor_id=user_id,
                interaction_id=ctx.interaction_id,
            )
        except PostNotFound:
            raise _not_found()
        except InvalidPostTransition as exc:
            raise _invalid_state(exc)
        except BallotClosed as exc:
            raise _ballot_closed(exc)
        return 200, result

    result = await run_idempotent(
        request.app.state.idempotency_store,
        scope="posts.ballot_withdraw",
        key=idempotency_key,
        request_hash=fingerprint_request(
            "DELETE",
            f"/api/v1/posts/{post_id}/ballots/{user_id}",
            None,
        ),
        ttl_hours=settings.idempotency_ttl_hours,
        action=action,
    )
    return _response(result)


@router.post("/{post_id}/extend")
async def extend_ballot(
    post_id: int,
    request: Request,
    ctx: AuthContext = Depends(require_bot_token),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
) -> JSONResponse:
    settings = request.app.state.settings
    service = request.app.state.ballot_service

    async def action():
        try:
            result = service.extend_ballot_deadline(
                post_id,
                actor_type=ctx.actor_type,
                actor_id=ctx.actor_id,
            )
        except PostNotFound:
            raise _not_found()
        except InvalidPostTransition as exc:
            raise _invalid_state(exc)
        except ExtensionLimitReached as exc:
            raise _extension_limit(exc)
        return 200, result

    result = await run_idempotent(
        request.app.state.idempotency_store,
        scope="posts.extend",
        key=idempotency_key,
        request_hash=fingerprint_request(
            "POST",
            f"/api/v1/posts/{post_id}/extend",
            None,
        ),
        ttl_hours=settings.idempotency_ttl_hours,
        action=action,
    )
    return _response(result)


@router.post("/{post_id}/close")
async def close_ballots(
    post_id: int,
    request: Request,
    ctx: AuthContext = Depends(require_bot_token),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
) -> JSONResponse:
    settings = request.app.state.settings
    service = request.app.state.ballot_service

    async def action():
        try:
            result = service.close_ballots(
                post_id,
                actor_type=ctx.actor_type,
                actor_id=ctx.actor_id,
            )
        except PostNotFound:
            raise _not_found()
        except InvalidPostTransition as exc:
            raise _invalid_state(exc)
        except NoQuorum as exc:
            raise _no_quorum(exc)
        return 200, result

    result = await run_idempotent(
        request.app.state.idempotency_store,
        scope="posts.close",
        key=idempotency_key,
        request_hash=fingerprint_request(
            "POST",
            f"/api/v1/posts/{post_id}/close",
            None,
        ),
        ttl_hours=settings.idempotency_ttl_hours,
        action=action,
    )
    return _response(result)


@router.post("/{post_id}/bot-state")
async def record_bot_state(
    post_id: int,
    body: BotStateBody,
    request: Request,
    ctx: AuthContext = Depends(require_bot_token),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
) -> JSONResponse:
    settings = request.app.state.settings
    service = request.app.state.ballot_service

    async def action():
        try:
            result = service.record_bot_state(
                post_id,
                reminder_sent=body.reminder_sent,
                deadline_action=body.deadline_action,
                actor_type=ctx.actor_type,
                actor_id=ctx.actor_id,
                interaction_id=ctx.interaction_id,
            )
        except PostNotFound:
            raise _not_found()
        except BotStateValidationError as exc:
            raise _validation_error(exc)
        return 200, result

    result = await run_idempotent(
        request.app.state.idempotency_store,
        scope="posts.bot_state",
        key=idempotency_key,
        request_hash=fingerprint_request(
            "POST",
            f"/api/v1/posts/{post_id}/bot-state",
            body,
        ),
        ttl_hours=settings.idempotency_ttl_hours,
        action=action,
    )
    return _response(result)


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


@router.post("/{post_id}/body")
async def generate_body(
    post_id: int,
    request: Request,
    ctx: AuthContext = Depends(require_bot_token),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
) -> JSONResponse:
    settings = request.app.state.settings
    service = request.app.state.body_service

    async def action():
        try:
            result = await service.generate(
                post_id,
                actor_type=ctx.actor_type,
                actor_id=ctx.actor_id,
            )
        except PostNotFound:
            raise _not_found()
        except InvalidPostTransition as exc:
            raise _invalid_state(exc)
        except BodyFailed as exc:
            raise _body_failed(exc)
        return 200, result

    result = await run_idempotent(
        request.app.state.idempotency_store,
        scope="posts.body",
        key=idempotency_key,
        request_hash=fingerprint_request(
            "POST",
            f"/api/v1/posts/{post_id}/body",
            None,
        ),
        ttl_hours=settings.idempotency_ttl_hours,
        action=action,
    )
    return _response(result)


@router.post("/{post_id}/publish")
async def publish_post(
    post_id: int,
    body: PublishBody,
    request: Request,
    ctx: AuthContext = Depends(require_bot_token),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
) -> JSONResponse:
    settings = request.app.state.settings
    service = request.app.state.body_service

    async def action():
        try:
            result = service.publish(
                post_id,
                body.message_id,
                body.channel_id,
                actor_type=ctx.actor_type,
                actor_id=ctx.actor_id,
            )
        except PostNotFound:
            raise _not_found()
        except InvalidPostTransition as exc:
            raise _invalid_state(exc)
        except AlreadyPublished as exc:
            raise _already_published(exc)
        return 200, result

    result = await run_idempotent(
        request.app.state.idempotency_store,
        scope="posts.publish",
        key=idempotency_key,
        request_hash=fingerprint_request(
            "POST",
            f"/api/v1/posts/{post_id}/publish",
            body,
        ),
        ttl_hours=settings.idempotency_ttl_hours,
        action=action,
    )
    return _response(result)


@router.post("/{post_id}/cancel")
async def cancel_post(
    post_id: int,
    request: Request,
    body: CancelBody | None = None,
    ctx: AuthContext = Depends(require_admin_token),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
) -> JSONResponse:
    settings = request.app.state.settings
    lifecycle = request.app.state.post_lifecycle
    reason = _cancel_reason(body.reason if body else None)

    async def action():
        try:
            result = lifecycle.cancel(
                post_id,
                reason=reason,
                actor_type=ctx.actor_type,
                actor_id=ctx.actor_id,
            )
        except PostNotFound:
            raise _not_found()
        except InvalidPostTransition as exc:
            raise _invalid_state(exc)
        return 200, result

    result = await run_idempotent(
        request.app.state.idempotency_store,
        scope="posts.cancel",
        key=idempotency_key,
        request_hash=fingerprint_request(
            "POST",
            f"/api/v1/posts/{post_id}/cancel",
            body,
        ),
        ttl_hours=settings.idempotency_ttl_hours,
        action=action,
    )
    return _response(result)
