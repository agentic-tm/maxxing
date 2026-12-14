from __future__ import annotations

import asyncio
import json
import logging
import sys

import httpx
from fastapi.testclient import TestClient

from app.ai.client import LiveAIClient
from app.log_config import StructuredFormatter, request_id_var
from app.services.posts import ShortlistService
from tests.post_helpers import create_review_post


def build_record(
    *,
    level: int = logging.INFO,
    event: str | None = None,
    fields: dict | None = None,
    exc_info: tuple | None = None,
) -> logging.LogRecord:
    record = logging.getLogger("test.formatter").makeRecord(
        "test.formatter",
        level,
        __file__,
        1,
        "hello world",
        None,
        exc_info,
    )
    if event is not None:
        record.event = event
    if fields is not None:
        record.fields = fields
    return record


def test_json_formatter_writes_required_keys_and_fields():
    formatter = StructuredFormatter("json")
    record = build_record(
        level=logging.INFO,
        event="ai_call",
        fields={
            "operation": "shortlist",
            "request_id": "req-json",
            "duration_ms": 12.5,
        },
    )

    output = formatter.format(record)
    payload = json.loads(output)

    assert payload["level"] == "INFO"
    assert payload["logger"] == "test.formatter"
    assert payload["message"] == "hello world"
    assert payload["request_id"] == "req-json"
    assert payload["event"] == "ai_call"
    assert payload["operation"] == "shortlist"
    assert payload["duration_ms"] == 12.5
    assert "\n" not in output


def test_json_formatter_falls_back_to_the_request_context():
    formatter = StructuredFormatter("json")
    record = build_record(event="http_request", fields={"method": "GET"})

    token = request_id_var.set("ctx-id")
    try:
        payload = json.loads(formatter.format(record))
    finally:
        request_id_var.reset(token)

    assert payload["request_id"] == "ctx-id"
    assert payload["event"] == "http_request"
    assert payload["method"] == "GET"


def test_json_formatter_serializes_exception_text():
    formatter = StructuredFormatter("json")
    try:
        raise ValueError("bad payload")
    except ValueError:
        exc_info = sys.exc_info()
    record = build_record(level=logging.ERROR, exc_info=exc_info)

    output = formatter.format(record)
    payload = json.loads(output)

    assert payload["level"] == "ERROR"
    assert "ValueError: bad payload" in payload["exception"]
    assert "\n" not in output


def test_text_formatter_writes_request_id_event_and_fields():
    formatter = StructuredFormatter("text")
    record = build_record(
        event="http_request",
        fields={
            "request_id": "req-text",
            "method": "POST",
            "status_code": 201,
        },
    )

    line = formatter.format(record)

    assert "\n" not in line
    assert "request_id=req-text" in line
    assert "event=http_request" in line
    assert "method=POST" in line
    assert "status_code=201" in line
    assert line.count("request_id=") == 1
    assert line.endswith("hello world")


def test_incoming_request_id_is_echoed(client):
    response = client.get("/", headers={"X-Request-Id": "bot-abc-123"})

    assert response.status_code == 200
    assert response.headers["x-request-id"] == "bot-abc-123"


def test_missing_request_id_is_generated_and_returned(client):
    response = client.get("/")

    generated = response.headers["x-request-id"]
    assert len(generated) == 32
    assert all(character in "0123456789abcdef" for character in generated)


def test_invalid_request_id_is_replaced(client):
    response = client.get("/", headers={"X-Request-Id": "   "})

    generated = response.headers["x-request-id"]
    assert generated
    assert generated.strip() == generated


def test_http_request_logs_fields_and_actor(client, bot_headers, caplog):
    with caplog.at_level(logging.INFO, logger="app.main"):
        response = client.get(
            "/api/v1/posts/current",
            headers={**bot_headers, "X-Actor-Id": "123456789012345678"},
        )

    assert response.status_code == 200
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "http_request"
    ]
    assert records
    fields = records[-1].fields
    assert fields["method"] == "GET"
    assert fields["path"] == "/api/v1/posts/current"
    assert fields["status_code"] == 200
    assert fields["duration_ms"] >= 0
    assert fields["request_id"] == response.headers["x-request-id"]
    assert fields["actor_type"] == "bot"
    assert fields["actor_id"] == "123456789012345678"


def test_healthz_logs_at_debug(client, caplog):
    with caplog.at_level(logging.DEBUG, logger="app.main"):
        response = client.get("/healthz")

    assert response.status_code == 200
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "http_request"
    ]
    assert records
    assert records[-1].levelno == logging.DEBUG
    assert records[-1].fields["path"] == "/healthz"


def test_unhandled_error_logs_at_error_and_returns_request_id(
    client,
    bot_headers,
    monkeypatch,
    caplog,
):
    def boom():
        raise RuntimeError("boom")

    monkeypatch.setattr(
        client.app.state.post_repository,
        "get_current_post",
        boom,
    )
    failing_client = TestClient(client.app, raise_server_exceptions=False)

    with caplog.at_level(logging.ERROR, logger="app.main"):
        response = failing_client.get(
            "/api/v1/posts/current",
            headers={**bot_headers, "X-Request-Id": "err-123"},
        )

    assert response.status_code == 500
    assert response.headers["x-request-id"] == "err-123"
    records = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "http_request"
    ]
    assert records
    fields = records[-1].fields
    assert records[-1].levelno == logging.ERROR
    assert fields["status_code"] == 500
    assert fields["error"] == "RuntimeError: boom"
    assert fields["request_id"] == "err-123"
    assert "body" not in fields
    assert response.json()["detail"]["code"] == "internal_error"


def test_request_id_correlates_the_http_and_ai_call_logs(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
    caplog,
):
    post_id, _ = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
        count=1,
        record=False,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "trace-model",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "items": [
                                        {
                                            "index": 1,
                                            "score": 90,
                                            "reason": "ok",
                                            "duplicate_of": None,
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 7, "completion_tokens": 4},
            },
        )

    ai_client = LiveAIClient(
        base_url="https://example.com/v1",
        api_key="key",
        model="trace-model",
        timeout_seconds=1,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    client.app.state.shortlist_service = ShortlistService(
        client.app.state.post_repository,
        client.app.state.post_lifecycle,
        ai_client,
        client.app.state.settings,
    )

    try:
        with caplog.at_level(logging.INFO):
            response = client.post(
                f"/api/v1/posts/{post_id}/shortlist",
                headers={
                    **admin_headers,
                    "X-Request-Id": "trace-ai-1",
                    "X-Actor-Id": "admin-7",
                },
            )
    finally:
        asyncio.run(ai_client.aclose())

    assert response.status_code == 200, response.text

    requests = [
        record.fields
        for record in caplog.records
        if getattr(record, "event", None) == "http_request"
        and record.fields["request_id"] == "trace-ai-1"
    ]
    calls = [
        record.fields
        for record in caplog.records
        if getattr(record, "event", None) == "ai_call"
        and record.fields["request_id"] == "trace-ai-1"
    ]

    assert len(requests) == 1
    assert requests[0]["path"] == f"/api/v1/posts/{post_id}/shortlist"
    assert requests[0]["actor_id"] == "admin-7"
    assert len(calls) == 1
    assert calls[0]["operation"] == "shortlist"
    assert calls[0]["post_id"] == post_id
    assert calls[0]["model"] == "trace-model"
    assert calls[0]["response_format"] == "json_schema"
    assert calls[0]["outcome"] == "ok"
    assert calls[0]["prompt_tokens"] == 7
    assert calls[0]["completion_tokens"] == 4
