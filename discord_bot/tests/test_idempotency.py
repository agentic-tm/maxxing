from __future__ import annotations

import asyncio
import itertools

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.api.errors import domain_error
from app.api.idempotency import run_idempotent
from app.db import Database
from app.services.idempotency import (
    IdempotencyInProgress,
    IdempotencyStore,
    StoredResponse,
    fingerprint_request,
    validate_key,
)


def make_store(postgres_url: str) -> IdempotencyStore:
    return IdempotencyStore(Database(postgres_url))


def run(store, key, body, action):
    return asyncio.run(
        run_idempotent(
            store,
            scope="test",
            key=key,
            request_hash=fingerprint_request("POST", "/thing", body),
            ttl_hours=24,
            action=action,
        )
    )


def test_replay_returns_stored_response_without_rerunning(postgres_url):
    store = make_store(postgres_url)
    calls: list[int] = []

    def action():
        calls.append(1)
        return 201, {"value": len(calls)}

    first = run(store, "key-1", {"a": 1}, action)
    second = run(store, "key-1", {"a": 1}, action)

    assert first.replayed is False
    assert (first.status_code, first.body) == (201, {"value": 1})
    assert second.replayed is True
    assert (second.status_code, second.body) == (201, {"value": 1})
    assert len(calls) == 1


def test_same_key_with_different_body_is_a_conflict(postgres_url):
    store = make_store(postgres_url)
    run(store, "key-2", {"a": 1}, lambda: (200, {"ok": True}))

    with pytest.raises(HTTPException) as excinfo:
        run(store, "key-2", {"a": 2}, lambda: (200, {"ok": True}))

    assert excinfo.value.status_code == 409
    assert excinfo.value.detail["code"] == "idempotency_conflict"


def test_in_progress_key_returns_conflict_with_retry_after(postgres_url):
    store = make_store(postgres_url)
    request_hash = fingerprint_request("POST", "/thing", {"a": 1})
    assert store.begin("test", "key-3", request_hash, 24) is None

    with pytest.raises(HTTPException) as excinfo:
        run(store, "key-3", {"a": 1}, lambda: (200, {"ok": True}))

    assert excinfo.value.status_code == 409
    assert excinfo.value.detail["code"] == "idempotency_in_progress"
    assert excinfo.value.headers["Retry-After"] == "1"


def test_expired_rows_are_replaced(postgres_url):
    db = Database(postgres_url)
    store = IdempotencyStore(db)
    old_hash = fingerprint_request("POST", "/thing", {"old": True})
    with db.connection() as conn, conn:
        conn.execute(
            """
            INSERT INTO idempotency_keys (
                scope, key, request_hash, response_status, response_body,
                created_at, expires_at
            ) VALUES (
                'test', 'key-4', %s, 200, '{"old": true}'::jsonb,
                now() - interval '2 hours', now() - interval '1 hour'
            )
            """,
            (old_hash,),
        )

    result = run(store, "key-4", {"new": True}, lambda: (200, {"new": True}))

    assert result.replayed is False
    assert result.body == {"new": True}


@pytest.mark.parametrize("key", ["", "x" * 201, "bad\nkey"])
def test_invalid_keys_are_rejected(postgres_url, key):
    store = make_store(postgres_url)

    with pytest.raises(HTTPException) as excinfo:
        run(store, key, {}, lambda: (200, {}))

    assert excinfo.value.status_code == 422
    assert excinfo.value.detail["code"] == "validation_error"
    assert (
        excinfo.value.detail["context"]["reason"]
        == "invalid_idempotency_key"
    )


def test_validate_key_accepts_a_single_character():
    validate_key("x")


def test_domain_error_409_is_stored(postgres_url):
    store = make_store(postgres_url)
    calls: list[int] = []

    def action():
        calls.append(1)
        raise domain_error(
            409,
            "invalid_state",
            "The Post is not collecting.",
            {"current_status": "review"},
        )

    with pytest.raises(HTTPException):
        run(store, "key-6", {"a": 1}, action)

    replay = run(store, "key-6", {"a": 1}, action)

    assert replay.replayed is True
    assert replay.status_code == 409
    assert replay.body == {
        "detail": {
            "code": "invalid_state",
            "message": "The Post is not collecting.",
            "context": {"current_status": "review"},
        }
    }
    assert len(calls) == 1


def test_404_is_not_stored(postgres_url):
    store = make_store(postgres_url)
    calls: list[int] = []

    def action():
        calls.append(1)
        raise HTTPException(status_code=404, detail="not found")

    for _ in range(2):
        with pytest.raises(HTTPException):
            run(store, "key-7", {}, action)

    assert len(calls) == 2


def test_unexpected_exception_aborts_the_in_progress_row(postgres_url):
    db = Database(postgres_url)
    store = IdempotencyStore(db)

    def action():
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        run(store, "key-8", {}, action)

    with db.connection() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS count FROM idempotency_keys
            WHERE scope = 'test' AND key = 'key-8'
            """
        ).fetchone()
    assert int(row["count"]) == 0


def test_stale_complete_does_not_overwrite_a_new_reservation(postgres_url):
    db = Database(postgres_url)
    store = IdempotencyStore(db)
    old_hash = fingerprint_request("POST", "/thing", {"old": True})
    new_hash = fingerprint_request("POST", "/thing", {"new": True})

    assert store.begin("test", "key-9", old_hash, 24) is None
    with db.connection() as conn, conn:
        conn.execute(
            """
            UPDATE idempotency_keys
            SET expires_at = now() - interval '1 hour'
            WHERE scope = 'test' AND key = 'key-9'
            """
        )
    assert store.begin("test", "key-9", new_hash, 24) is None

    store.complete("test", "key-9", old_hash, 200, {"old": True})
    with pytest.raises(IdempotencyInProgress):
        store.begin("test", "key-9", new_hash, 24)

    store.complete("test", "key-9", new_hash, 200, {"new": True})
    assert store.begin("test", "key-9", new_hash, 24) == StoredResponse(
        200,
        {"new": True},
    )


def test_idempotency_error_is_not_stored(postgres_url):
    store = make_store(postgres_url)
    calls: list[int] = []

    def action():
        calls.append(1)
        raise domain_error(
            409,
            "idempotency_conflict",
            "A request with this key is already running.",
        )

    for _ in range(2):
        with pytest.raises(HTTPException):
            run(store, "key-10", {}, action)

    assert len(calls) == 2


def test_http_route_replays_a_stored_response(postgres_url):
    store = make_store(postgres_url)
    counter = itertools.count(1)
    app = FastAPI()

    @app.post("/thing")
    async def thing(
        body: dict,
        idempotency_key: str | None = Header(
            default=None,
            alias="Idempotency-Key",
        ),
    ):
        result = await run_idempotent(
            store,
            scope="http",
            key=idempotency_key,
            request_hash=fingerprint_request("POST", "/thing", body),
            ttl_hours=24,
            action=lambda: (200, {"n": next(counter)}),
        )
        response = JSONResponse(
            status_code=result.status_code,
            content=result.body,
        )
        if result.replayed:
            response.headers["Idempotency-Replayed"] = "true"
        return response

    headers = {"Idempotency-Key": "http-key"}
    with TestClient(app) as client:
        first = client.post("/thing", json={"a": 1}, headers=headers)
        second = client.post("/thing", json={"a": 1}, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()
    assert "idempotency-replayed" not in first.headers
    assert second.headers["idempotency-replayed"] == "true"
