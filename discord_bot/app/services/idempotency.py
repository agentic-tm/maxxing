from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from psycopg.types.json import Jsonb

from app.db import Database, utcnow

_MAX_KEY_LENGTH = 200


@dataclass(frozen=True)
class StoredResponse:
    status_code: int
    body: Any


class IdempotencyConflict(Exception):
    def __init__(self, scope: str, key: str) -> None:
        self.scope = scope
        self.key = key
        super().__init__(
            f"Idempotency key {key!r} was reused with a different request"
        )


class IdempotencyInProgress(Exception):
    def __init__(self, scope: str, key: str) -> None:
        self.scope = scope
        self.key = key
        super().__init__(f"Idempotency key {key!r} is still in progress")


class InvalidIdempotencyKey(Exception):
    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(
            f"Idempotency key must be 1 to {_MAX_KEY_LENGTH} printable characters"
        )


def validate_key(key: str) -> None:
    if (
        not isinstance(key, str)
        or not 1 <= len(key) <= _MAX_KEY_LENGTH
        or not key.isprintable()
    ):
        raise InvalidIdempotencyKey(key)


def _canonical_body(body: Any) -> Any:
    if body is None:
        return None
    if hasattr(body, "model_dump"):
        return body.model_dump(mode="json")
    return body


def fingerprint_request(method: str, path: str, body: Any) -> str:
    payload = json.dumps(
        _canonical_body(body),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    digest = hashlib.sha256(
        f"{method.upper()} {path} {payload}".encode("utf-8")
    ).hexdigest()
    return digest


def is_storable_response(status_code: int) -> bool:
    return 200 <= status_code < 300 or status_code in (409, 422)


class IdempotencyStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def begin(
        self,
        scope: str,
        key: str,
        request_hash: str,
        ttl_hours: int,
    ) -> StoredResponse | None:
        now = utcnow()
        expires_at = now + timedelta(hours=ttl_hours)
        with self.db.connection() as conn, conn:
            conn.execute(
                """
                DELETE FROM idempotency_keys
                WHERE scope = %s AND key = %s AND expires_at <= %s
                """,
                (scope, key, now),
            )
            row = conn.execute(
                """
                SELECT request_hash, response_status, response_body
                FROM idempotency_keys
                WHERE scope = %s AND key = %s
                FOR UPDATE
                """,
                (scope, key),
            ).fetchone()

            if row is None:
                inserted = conn.execute(
                    """
                    INSERT INTO idempotency_keys (
                        scope, key, request_hash, created_at, expires_at
                    ) VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (scope, key) DO NOTHING
                    RETURNING id
                    """,
                    (scope, key, request_hash, now, expires_at),
                ).fetchone()
                if inserted is not None:
                    return None
                row = conn.execute(
                    """
                    SELECT request_hash, response_status, response_body
                    FROM idempotency_keys
                    WHERE scope = %s AND key = %s
                    FOR UPDATE
                    """,
                    (scope, key),
                ).fetchone()
                if row is None:
                    raise RuntimeError(
                        "Idempotency key conflicted but no row exists"
                    )

            if row["request_hash"] != request_hash:
                raise IdempotencyConflict(scope, key)
            if row["response_status"] is None:
                raise IdempotencyInProgress(scope, key)
            return StoredResponse(int(row["response_status"]), row["response_body"])

    def complete(
        self,
        scope: str,
        key: str,
        request_hash: str,
        status_code: int,
        body: Any,
    ) -> None:
        if not is_storable_response(status_code):
            return
        with self.db.connection() as conn, conn:
            conn.execute(
                """
                UPDATE idempotency_keys
                SET response_status = %s, response_body = %s
                WHERE scope = %s AND key = %s AND request_hash = %s
                  AND response_status IS NULL
                """,
                (status_code, Jsonb(body), scope, key, request_hash),
            )

    def abort(self, scope: str, key: str, request_hash: str) -> None:
        with self.db.connection() as conn, conn:
            conn.execute(
                """
                DELETE FROM idempotency_keys
                WHERE scope = %s AND key = %s AND request_hash = %s
                  AND response_status IS NULL
                """,
                (scope, key, request_hash),
            )
