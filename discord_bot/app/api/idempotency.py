from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from app.api.errors import domain_error
from app.services.idempotency import (
    IdempotencyConflict,
    IdempotencyInProgress,
    IdempotencyStore,
    InvalidIdempotencyKey,
    is_storable_response,
    validate_key,
)


@dataclass(frozen=True)
class IdempotentResult:
    status_code: int
    body: Any
    replayed: bool


def _is_idempotency_error(exc: HTTPException) -> bool:
    detail = exc.detail
    return isinstance(detail, dict) and detail.get("code") in {
        "idempotency_conflict",
        "idempotency_in_progress",
    }


async def run_idempotent(
    store: IdempotencyStore,
    *,
    scope: str,
    key: str | None,
    request_hash: str,
    ttl_hours: int,
    action: Callable[
        [], tuple[int, Any] | Awaitable[tuple[int, Any]]
    ],
) -> IdempotentResult:
    if key is None:
        status_code, body = await _call(action)
        return IdempotentResult(
            status_code=status_code,
            body=jsonable_encoder(body),
            replayed=False,
        )

    try:
        validate_key(key)
    except InvalidIdempotencyKey:
        raise domain_error(
            422,
            "validation_error",
            "Idempotency-Key must be 1 to 200 printable characters",
            {"reason": "invalid_idempotency_key"},
        )

    try:
        stored = store.begin(scope, key, request_hash, ttl_hours)
    except IdempotencyConflict:
        raise domain_error(
            409,
            "idempotency_conflict",
            "Idempotency-Key was reused with a different request",
        )
    except IdempotencyInProgress:
        raise domain_error(
            409,
            "idempotency_in_progress",
            "A request with this Idempotency-Key is still running",
            headers={"Retry-After": "1"},
        )

    if stored is not None:
        return IdempotentResult(
            status_code=stored.status_code,
            body=stored.body,
            replayed=True,
        )

    try:
        status_code, body = await _call(action)
    except HTTPException as exc:
        encoded = jsonable_encoder({"detail": exc.detail})
        if is_storable_response(exc.status_code) and not _is_idempotency_error(
            exc
        ):
            store.complete(scope, key, request_hash, exc.status_code, encoded)
        else:
            store.abort(scope, key, request_hash)
        raise
    except Exception:
        store.abort(scope, key, request_hash)
        raise

    encoded = jsonable_encoder(body)
    if is_storable_response(status_code):
        store.complete(scope, key, request_hash, status_code, encoded)
    else:
        store.abort(scope, key, request_hash)
    return IdempotentResult(
        status_code=status_code,
        body=encoded,
        replayed=False,
    )


async def _call(
    action: Callable[[], tuple[int, Any] | Awaitable[tuple[int, Any]]],
) -> tuple[int, Any]:
    result = action()
    if inspect.isawaitable(result):
        return await result
    return result
