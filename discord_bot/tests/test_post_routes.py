from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.db import Database
from app.services.posts import (
    PostActor,
    PostEventType,
    PostStatus,
    ShortlistService,
)
from tests.post_helpers import (
    FakeAIClient,
    add_post_item,
    fail_always,
    rank_all,
    runs_for,
)

UTC = timezone.utc


def install_service(client, ai, settings=None):
    service = ShortlistService(
        client.app.state.post_repository,
        client.app.state.post_lifecycle,
        ai,
        settings or client.app.state.settings,
    )
    client.app.state.shortlist_service = service
    return service


def seed_item(postgres_url, post_id, *, title="Story"):
    return add_post_item(
        Database(postgres_url),
        post_id,
        title=title,
        url=f"https://example.com/{title.lower().replace(' ', '-')}",
        created_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
    )


def shortlist(client, admin_headers):
    post = client.app.state.post_repository.get_collecting_post()
    response = client.post(
        f"/api/v1/posts/{post['id']}/shortlist",
        headers=admin_headers,
    )
    assert response.status_code == 200
    return response.json()


def shortlist_with_item(client, admin_headers, postgres_url):
    post = client.app.state.post_repository.get_collecting_post()
    seed_item(postgres_url, post["id"])
    return shortlist(client, admin_headers)


def test_shortlist_requires_the_admin_token(client, bot_headers):
    post = client.app.state.post_repository.get_collecting_post()

    response = client.post(
        f"/api/v1/posts/{post['id']}/shortlist",
        headers=bot_headers,
    )

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthorized"


def test_shortlist_returns_full_post_candidates_and_next_post(
    client,
    admin_headers,
    postgres_url,
):
    post = client.app.state.post_repository.get_collecting_post()
    seed_item(postgres_url, post["id"])

    body = shortlist(client, admin_headers)

    assert body["post"]["status"] == "review"
    assert body["post"]["shortlist_run_id"] == body["run"]["id"]
    assert body["post"]["shortlist_mode"] == "ai"
    assert set(body["post"]["item_counts"]) == {
        "pending",
        "shortlisted",
        "selected",
        "not_chosen",
        "filtered_out",
        "duplicate",
    }
    assert body["post"]["item_counts"]["shortlisted"] == 1
    assert body["post"]["ballot_count"] == 0
    assert len(body["candidates"]) == 1
    candidate = body["candidates"][0]
    assert candidate["decision"] == "shortlisted"
    assert candidate["rank"] == 1
    assert candidate["source"] == "Weekly newsletter"
    assert candidate["item_date"] == "2026-12-01T12:00:00+00:00"
    assert candidate["vote_count"] == 0
    assert isinstance(body["next_post_id"], int)
    assert body["next_post_id"] != body["post"]["id"]


def test_shortlist_missing_post_returns_404(client, admin_headers):
    response = client.post(
        "/api/v1/posts/999999/shortlist",
        headers=admin_headers,
    )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"


def test_shortlist_invalid_state_returns_409(client, admin_headers):
    lifecycle = client.app.state.post_lifecycle
    post = client.app.state.post_repository.get_collecting_post()
    lifecycle.transition(
        post["id"],
        PostStatus.REVIEW,
        expected_status=PostStatus.COLLECTING,
        event=PostEventType.SHORTLISTED,
        actor_type=PostActor.ADMIN,
    )
    lifecycle.transition(
        post["id"],
        PostStatus.SELECTED,
        expected_status=PostStatus.REVIEW,
        event=PostEventType.CLOSED,
        actor_type=PostActor.ADMIN,
    )

    response = client.post(
        f"/api/v1/posts/{post['id']}/shortlist",
        headers=admin_headers,
    )

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "selected"
    assert detail["context"]["allowed_statuses"] == []


def test_shortlist_failed_returns_502(client, admin_headers, postgres_url, settings):
    post = client.app.state.post_repository.get_collecting_post()
    seed_item(postgres_url, post["id"])
    tuned = settings.model_copy(update={"shortlist_fallback_enabled": False})
    install_service(client, FakeAIClient(fail_always), tuned)

    response = client.post(
        f"/api/v1/posts/{post['id']}/shortlist",
        headers=admin_headers,
    )

    detail = response.json()["detail"]
    assert response.status_code == 502
    assert detail["code"] == "shortlist_failed"
    assert detail["context"]["error"]
    assert detail["context"]["run_id"] == runs_for(
        Database(postgres_url),
        post["id"],
    )[0]["id"]
    assert (
        client.app.state.post_repository.get_post(post["id"])["status"]
        == "collecting"
    )


def test_shortlist_idempotent_replay_does_not_call_ai_twice(
    client,
    admin_headers,
    postgres_url,
):
    post = client.app.state.post_repository.get_collecting_post()
    seed_item(postgres_url, post["id"])
    ai = FakeAIClient(rank_all())
    install_service(client, ai)
    headers = {**admin_headers, "Idempotency-Key": "shortlist-key"}

    first = client.post(
        f"/api/v1/posts/{post['id']}/shortlist",
        headers=headers,
    )
    second = client.post(
        f"/api/v1/posts/{post['id']}/shortlist",
        headers=headers,
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert len(ai.requests) == 1
    assert second.json() == first.json()
    assert "idempotency-replayed" not in first.headers
    assert second.headers["idempotency-replayed"] == "true"


def test_review_message_records_and_requires_the_bot_token(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    body = shortlist_with_item(client, admin_headers, postgres_url)
    post_id = body["post"]["id"]

    missing = client.post(
        f"/api/v1/posts/{post_id}/review-message",
        json={"message_id": "111", "channel_id": "222"},
    )
    assert missing.status_code == 401

    response = client.post(
        f"/api/v1/posts/{post_id}/review-message",
        json={"message_id": "111", "channel_id": "222"},
        headers=bot_headers,
    )

    payload = response.json()
    assert response.status_code == 200
    assert payload["already_recorded"] is False
    assert payload["post"]["shortlist_message_id"] == "111"
    assert payload["post"]["review_channel_id"] == "222"
    assert payload["post"]["ballot_deadline_at"] is not None


def test_review_message_replay_returns_the_stored_response(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    body = shortlist_with_item(client, admin_headers, postgres_url)
    post_id = body["post"]["id"]
    headers = {**bot_headers, "Idempotency-Key": "review-key"}
    request = {"message_id": "111", "channel_id": "222"}

    first = client.post(
        f"/api/v1/posts/{post_id}/review-message",
        json=request,
        headers=headers,
    )
    second = client.post(
        f"/api/v1/posts/{post_id}/review-message",
        json=request,
        headers=headers,
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()
    assert second.headers["idempotency-replayed"] == "true"
    assert (
        second.json()["post"]["ballot_deadline_at"]
        == first.json()["post"]["ballot_deadline_at"]
    )


def test_review_message_conflict_returns_409(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    body = shortlist_with_item(client, admin_headers, postgres_url)
    post_id = body["post"]["id"]
    client.post(
        f"/api/v1/posts/{post_id}/review-message",
        json={"message_id": "111", "channel_id": "222"},
        headers=bot_headers,
    )

    response = client.post(
        f"/api/v1/posts/{post_id}/review-message",
        json={"message_id": "999", "channel_id": "222"},
        headers=bot_headers,
    )

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "review_message_conflict"
    assert detail["context"] == {
        "stored_message_id": "111",
        "stored_channel_id": "222",
    }


def test_review_message_on_collecting_post_returns_409(
    client,
    bot_headers,
):
    post = client.app.state.post_repository.get_collecting_post()

    response = client.post(
        f"/api/v1/posts/{post['id']}/review-message",
        json={"message_id": "111", "channel_id": "222"},
        headers=bot_headers,
    )

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "collecting"
    assert detail["context"]["allowed_statuses"] == ["review"]


def test_unhandled_error_returns_the_domain_shape(
    client,
    bot_headers,
    monkeypatch,
):
    def boom():
        raise RuntimeError("boom")

    monkeypatch.setattr(
        client.app.state.post_repository,
        "get_current_post",
        boom,
    )
    failing_client = TestClient(
        client.app,
        raise_server_exceptions=False,
    )

    response = failing_client.get(
        "/api/v1/posts/current",
        headers=bot_headers,
    )

    detail = response.json()["detail"]
    assert response.status_code == 500
    assert detail["code"] == "internal_error"
    assert detail["context"] == {}
