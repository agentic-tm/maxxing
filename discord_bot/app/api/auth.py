from __future__ import annotations

import secrets
from dataclasses import dataclass

from fastapi import Header, HTTPException, Request

from app.api.errors import domain_error
from app.services.posts.models import PostActor


@dataclass
class AuthContext:
    actor_type: PostActor
    actor_id: str | None = None
    interaction_id: str | None = None


def _bearer_token(authorization: str | None) -> str | None:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return token


def _unauthorized() -> HTTPException:
    return domain_error(
        401,
        "unauthorized",
        "Invalid or missing bearer token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_bot_token(
    request: Request,
    authorization: str | None = Header(default=None),
    x_actor_id: str | None = Header(default=None),
    x_interaction_id: str | None = Header(default=None),
) -> AuthContext:
    settings = request.app.state.settings
    if not settings.bot_token:
        raise domain_error(
            500,
            "server_misconfigured",
            "BOT_TOKEN is not configured",
            {"variable": "BOT_TOKEN"},
        )

    token = _bearer_token(authorization)
    if token is not None and secrets.compare_digest(token, settings.bot_token):
        actor_type = PostActor.BOT
    elif (
        settings.admin_token
        and token is not None
        and secrets.compare_digest(token, settings.admin_token)
    ):
        actor_type = PostActor.ADMIN
    else:
        raise _unauthorized()

    request.state.actor_type = actor_type.value
    request.state.actor_id = x_actor_id
    return AuthContext(
        actor_type=actor_type,
        actor_id=x_actor_id,
        interaction_id=x_interaction_id,
    )


def require_admin_token(
    request: Request,
    authorization: str | None = Header(default=None),
    x_actor_id: str | None = Header(default=None),
    x_interaction_id: str | None = Header(default=None),
) -> AuthContext:
    settings = request.app.state.settings
    if not settings.admin_token:
        raise domain_error(
            500,
            "server_misconfigured",
            "ADMIN_TOKEN is not configured",
            {"variable": "ADMIN_TOKEN"},
        )

    token = _bearer_token(authorization)
    if token is None or not secrets.compare_digest(token, settings.admin_token):
        raise _unauthorized()
    request.state.actor_type = PostActor.ADMIN.value
    request.state.actor_id = x_actor_id
    return AuthContext(
        actor_type=PostActor.ADMIN,
        actor_id=x_actor_id,
        interaction_id=x_interaction_id,
    )


def require_token(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    expected = request.app.state.settings.ingest_token
    if not expected:
        raise HTTPException(
            status_code=500,
            detail="INGEST_TOKEN is not configured",
        )

    scheme, _, token = (authorization or "").partition(" ")
    if (
        scheme.lower() != "bearer"
        or not token
        or not secrets.compare_digest(token, expected)
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
