from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timezone

import httpx
import pytest

from app.ai.client import AIError, LiveAIClient
from app.ai.schemas import ShortlistItem, ShortlistRequest


def make_request() -> ShortlistRequest:
    return ShortlistRequest(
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


def run(client: LiveAIClient):
    async def inner():
        try:
            return await client.rank_shortlist(make_request())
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
        return httpx.Response(
            200,
            json={
                "model": "test-model",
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

    client = build_client(handler)

    with caplog.at_level(logging.ERROR, logger="app.ai.client"):
        result = run(client)

    assert result.draft.items[0].score == 90
    assert result.prompt_tokens == 3
    assert result.completion_tokens == 2
    assert [request["response_format"]["type"] for request in requests] == [
        "json_schema",
        "json_object",
    ]
    assert "rejected response_format" in caplog.text


def test_all_response_formats_rejected_never_sends_an_unformatted_request():
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(400, json={"model": "test-model"})

    client = build_client(handler)

    with pytest.raises(AIError) as excinfo:
        run(client)

    assert "every response_format" in str(excinfo.value)
    assert [request["response_format"]["type"] for request in requests] == [
        "json_schema",
        "json_object",
    ]
    assert all("response_format" in request for request in requests)
