from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timezone

import httpx
import pytest

from app.ai.client import AIError, LiveAIClient
from app.ai.schemas import ShortlistItem, ShortlistRequest


def make_request(**overrides) -> ShortlistRequest:
    values = dict(
        period_start=date(2026, 12, 7),
        period_end=date(2026, 12, 13),
        current_date=date(2026, 12, 13),
        items=[
            ShortlistItem(
                post_item_id=1,
                news_item_id=1,
                title="Story",
                summary="Summary",
                url="https://example.com/story",
                canonical_url="https://example.com/story",
                tags=[],
                source="Source",
                item_date=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
            )
        ],
    )
    values.update(overrides)
    return ShortlistRequest(**values)


def shortlist_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "served-model",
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
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        },
    )


def run(client: LiveAIClient):
    return run_with(client, make_request())


def run_with(client: LiveAIClient, request: ShortlistRequest):
    async def inner():
        try:
            return await client.rank_shortlist(request)
        finally:
            await client.aclose()

    return asyncio.run(inner())


def build_client(handler) -> LiveAIClient:
    return LiveAIClient(
        base_url="https://example.com/v1",
        api_key="key",
        model="test-model",
        timeout_seconds=1,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def test_json_schema_rejection_logs_error_and_falls_back_to_json_object(caplog):
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(400, json={"model": "test-model"})
        return shortlist_response()

    client = build_client(handler)

    with caplog.at_level(logging.INFO, logger="app.ai.client"):
        result = run(client)

    assert result.draft.items[0].score == 90
    assert result.prompt_tokens == 3
    assert result.completion_tokens == 2
    assert [request["response_format"]["type"] for request in requests] == [
        "json_schema",
        "json_object",
    ]
    assert "rejected response_format" in caplog.text

    rejections = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "ai_response_format_rejected"
    ]
    assert len(rejections) == 1
    rejection = rejections[0].fields
    assert rejection["operation"] == "shortlist"
    assert rejection["response_format"] == "json_schema"
    assert rejection["fallback"] == "json_object"
    assert rejection["error"]

    calls = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "ai_call"
    ]
    assert len(calls) == 1
    assert calls[0].levelno == logging.INFO
    assert calls[0].fields["outcome"] == "ok"
    assert calls[0].fields["response_format"] == "json_object"


def test_all_response_formats_rejected_never_sends_an_unformatted_request(caplog):
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(400, json={"model": "test-model"})

    client = build_client(handler)

    with caplog.at_level(logging.ERROR, logger="app.ai.client"):
        with pytest.raises(AIError) as excinfo:
            run(client)

    assert "every response_format" in str(excinfo.value)
    assert [request["response_format"]["type"] for request in requests] == [
        "json_schema",
        "json_object",
    ]
    assert all("response_format" in request for request in requests)

    calls = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "ai_call"
    ]
    assert len(calls) == 1
    assert calls[0].levelno == logging.ERROR
    assert calls[0].fields["outcome"] == "error"
    assert calls[0].fields["response_format"] is None
    assert "every response_format" in calls[0].fields["error"]


def test_successful_call_logs_one_ai_call_with_request_context(caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        return shortlist_response()

    client = build_client(handler)
    request = make_request(post_id=42, batch=2)

    with caplog.at_level(logging.INFO, logger="app.ai.client"):
        result = run_with(client, request)

    assert result.draft.items[0].score == 90
    calls = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "ai_call"
    ]
    assert len(calls) == 1
    record = calls[0]
    assert record.levelno == logging.INFO
    assert record.fields["operation"] == "shortlist"
    assert record.fields["model"] == "served-model"
    assert record.fields["response_format"] == "json_schema"
    assert record.fields["post_id"] == 42
    assert record.fields["batch"] == 2
    assert record.fields["outcome"] == "ok"
    assert record.fields["duration_ms"] >= 0
    assert record.fields["prompt_tokens"] == 3
    assert record.fields["completion_tokens"] == 2
    assert "error" not in record.fields
