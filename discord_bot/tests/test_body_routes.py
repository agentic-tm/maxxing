from __future__ import annotations

from app.db import Database
from app.services.posts import (
    BodyService,
    PostActor,
    PostEventType,
    PostStatus,
)
from tests.post_helpers import (
    FakeBodyAIClient,
    add_post_item,
    body_changes,
    body_runs_for,
    body_says,
    create_review_post,
    create_selected_post,
    events_for,
    fail_body,
)

PUBLISH = {
    "message_id": "1180000000000000000",
    "channel_id": "1170000000000000000",
}


def install_body(client, ai, settings=None):
    service = BodyService(
        client.app.state.post_repository,
        settings or client.app.state.settings,
        ai,
    )
    client.app.state.body_service = service
    return service


def generate(client, post_id, headers):
    return client.post(f"/api/v1/posts/{post_id}/body", headers=headers)


def publish(client, post_id, headers, **overrides):
    payload = {**PUBLISH, **overrides}
    return client.post(
        f"/api/v1/posts/{post_id}/publish",
        json=payload,
        headers=headers,
    )


def cancel(client, post_id, headers, reason=None):
    if reason is None:
        return client.post(f"/api/v1/posts/{post_id}/cancel", headers=headers)
    return client.post(
        f"/api/v1/posts/{post_id}/cancel",
        json={"reason": reason},
        headers=headers,
    )


def selected_post(client, admin_headers, bot_headers, postgres_url, **kwargs):
    return create_selected_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
        **kwargs,
    )


def test_body_success_for_one_item(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    ai = FakeBodyAIClient(body_says("A big week for Timișoara."))
    install_body(client, ai)

    response = generate(client, post_id, bot_headers)

    body = response.json()
    assert response.status_code == 200
    assert body["post_id"] == post_id
    assert body["status"] == "ready"
    assert body["body_intro"] == "A big week for Timișoara."
    assert "1. Item 1" in body["body"]
    assert "https://example.com/item-1" in body["body"]
    assert body["body_mode"] == "ai"
    assert body["body_run_id"] is not None
    assert body["generated_at"] is not None
    assert body["model"] == "fake-body-model"
    assert body["prompt_tokens"] == 20
    assert body["completion_tokens"] == 8
    assert body["error"] is None
    assert len(body["items"]) == 1
    assert body["items"][0]["blurb"] is None
    assert body["items"][0]["position"] == 1

    stored = client.app.state.post_repository.get_post(post_id)
    assert stored["status"] == "ready"
    assert stored["body_intro"] == "A big week for Timișoara."
    assert stored["body"] == body["body"]
    assert stored["body_run_id"] == body["body_run_id"]

    run = body_runs_for(Database(postgres_url), post_id)[0]
    assert run["mode"] == "ai"
    assert run["intro"] == "A big week for Timișoara."

    events = [
        event
        for event in events_for(Database(postgres_url), post_id)
        if event["event"] == "body_generated"
    ]
    assert len(events) == 1
    assert events[0]["metadata"] == {
        "run_id": body["body_run_id"],
        "mode": "ai",
        "item_count": 1,
    }


def test_body_success_for_five_items(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
        count=5,
    )
    install_body(client, FakeBodyAIClient(body_says("Five stories this week.")))

    response = generate(client, post_id, bot_headers)

    body = response.json()
    assert response.status_code == 200
    assert [item["position"] for item in body["items"]] == [1, 2, 3, 4, 5]
    assert [item["title"] for item in body["items"]] == [
        f"Item {index}" for index in range(1, 6)
    ]
    assert "5. Item 5" in body["body"]


def test_body_uses_only_selected_snapshots(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = selected_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
        count=3,
        pick_count=1,
    )
    ai = FakeBodyAIClient(body_says("One selected story."))
    install_body(client, ai)

    response = generate(client, post_id, bot_headers)

    body = response.json()
    assert response.status_code == 200
    assert [item["post_item_id"] for item in body["items"]] == candidates[:1]
    assert len(ai.requests) == 1
    assert [item.post_item_id for item in ai.requests[0].items] == candidates[:1]


def test_body_falls_back_when_ai_fails(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    install_body(client, FakeBodyAIClient(fail_body))

    response = generate(client, post_id, bot_headers)

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "ready"
    assert body["body_mode"] == "fallback"
    assert body["body_intro"] == "This week in Timișoara tech: Item 1."
    assert body["error"]
    assert body["items"][0]["title"] == "Item 1"

    run = body_runs_for(Database(postgres_url), post_id)[0]
    assert run["mode"] == "fallback"
    assert run["intro"] == body["body_intro"]
    assert run["error"]


def test_body_failure_without_fallback_leaves_prior_body(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
    settings,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    install_body(client, FakeBodyAIClient(body_says("First intro.")))
    first = generate(client, post_id, bot_headers)
    assert first.status_code == 200
    original = client.app.state.post_repository.get_post(post_id)

    tuned = settings.model_copy(
        update={"post_body_fallback_enabled": False}
    )
    install_body(client, FakeBodyAIClient(fail_body), tuned)
    response = generate(client, post_id, bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 502
    assert detail["code"] == "body_failed"
    assert detail["context"]["error"]
    runs = body_runs_for(Database(postgres_url), post_id)
    assert detail["context"]["run_id"] == runs[-1]["id"]
    assert len(runs) == 2
    assert runs[-1]["mode"] == "ai"
    assert runs[-1]["intro"] is None
    assert runs[-1]["error"]

    stored = client.app.state.post_repository.get_post(post_id)
    assert stored["status"] == "ready"
    assert stored["body_intro"] == original["body_intro"]
    assert stored["body"] == original["body"]
    assert stored["body_run_id"] == original["body_run_id"]

    events = [
        event
        for event in events_for(Database(postgres_url), post_id)
        if event["event"] == "body_generated"
    ]
    assert len(events) == 1


def test_body_failure_without_fallback_on_selected_leaves_post(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
    settings,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    tuned = settings.model_copy(
        update={"post_body_fallback_enabled": False}
    )
    install_body(client, FakeBodyAIClient(fail_body), tuned)

    response = generate(client, post_id, bot_headers)

    assert response.status_code == 502
    stored = client.app.state.post_repository.get_post(post_id)
    assert stored["status"] == "selected"
    assert stored["body"] is None
    assert stored["body_intro"] is None
    assert len(body_runs_for(Database(postgres_url), post_id)) == 1


def test_regeneration_replaces_body_and_appends_run(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    install_body(client, FakeBodyAIClient(body_changes("First.", "Second.")))

    first = generate(client, post_id, bot_headers)
    second = generate(client, post_id, bot_headers)

    first_body = first.json()
    body = second.json()
    assert first.status_code == 200
    assert second.status_code == 200
    assert body["status"] == "ready"
    assert body["body_intro"] == "Second."
    assert body["body_run_id"] != first_body["body_run_id"]
    runs = body_runs_for(Database(postgres_url), post_id)
    assert len(runs) == 2
    assert [run["mode"] for run in runs] == ["ai", "ai"]


def test_body_on_collecting_post_returns_409(client, bot_headers):
    post = client.app.state.post_repository.get_collecting_post()

    response = generate(client, post["id"], bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "collecting"


def test_body_on_review_post_returns_409(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )

    response = generate(client, post_id, bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "review"


def test_body_on_selected_without_items_returns_409(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )
    client.app.state.post_lifecycle.transition(
        post_id,
        PostStatus.SELECTED,
        expected_status=PostStatus.REVIEW,
        event=PostEventType.CLOSED,
        actor_type=PostActor.BOT,
    )

    response = generate(client, post_id, bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "selected"
    assert detail["context"]["allowed_statuses"] == []


def test_publish_success_stores_ids_and_writes_event(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    install_body(client, FakeBodyAIClient(body_says("Ready to ship.")))
    generate(client, post_id, bot_headers)
    approver = {**bot_headers, "X-Actor-Id": "123456789012345678"}

    response = publish(client, post_id, approver)

    body = response.json()
    assert response.status_code == 200
    assert body["post_id"] == post_id
    assert body["status"] == "published"
    assert body["published_message_id"] == PUBLISH["message_id"]
    assert body["published_channel_id"] == PUBLISH["channel_id"]
    assert body["published_at"] is not None
    assert body["already_published"] is False

    stored = client.app.state.post_repository.get_post(post_id)
    assert stored["status"] == "published"
    assert stored["published_message_id"] == PUBLISH["message_id"]
    assert stored["published_channel_id"] == PUBLISH["channel_id"]

    events = [
        event
        for event in events_for(Database(postgres_url), post_id)
        if event["event"] == "published"
    ]
    assert len(events) == 1
    assert events[0]["actor_id"] == "123456789012345678"
    assert events[0]["metadata"] == PUBLISH


def test_publish_replay_same_pair(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    install_body(client, FakeBodyAIClient(body_says("Ready.")))
    generate(client, post_id, bot_headers)

    first = publish(client, post_id, bot_headers)
    second = publish(client, post_id, bot_headers)

    body = second.json()
    assert first.status_code == 200
    assert second.status_code == 200
    assert body["already_published"] is True
    assert body["published_at"] == first.json()["published_at"]
    assert body["published_message_id"] == PUBLISH["message_id"]
    events = [
        event
        for event in events_for(Database(postgres_url), post_id)
        if event["event"] == "published"
    ]
    assert len(events) == 1


def test_publish_different_pair_conflicts(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    install_body(client, FakeBodyAIClient(body_says("Ready.")))
    generate(client, post_id, bot_headers)
    publish(client, post_id, bot_headers)

    response = publish(client, post_id, bot_headers, message_id="999")

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "already_published"
    assert detail["context"] == {
        "published_message_id": PUBLISH["message_id"],
        "published_channel_id": PUBLISH["channel_id"],
    }


def test_publish_on_selected_post_returns_409(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)

    response = publish(client, post_id, bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "selected"


def test_publish_ready_without_body_returns_409(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    client.app.state.post_lifecycle.transition(
        post_id,
        PostStatus.READY,
        expected_status=PostStatus.SELECTED,
        event=PostEventType.BODY_GENERATED,
        actor_type=PostActor.BOT,
    )

    response = publish(client, post_id, bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "ready"
    assert detail["context"]["allowed_statuses"] == []


def test_body_after_publish_returns_409(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    install_body(client, FakeBodyAIClient(body_says("Ready.")))
    generate(client, post_id, bot_headers)
    publish(client, post_id, bot_headers)

    response = generate(client, post_id, bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "published"


def test_cancel_collecting_creates_replacement_and_keeps_items(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post = client.app.state.post_repository.get_collecting_post()
    item_id = add_post_item(
        Database(postgres_url),
        post["id"],
        title="Kept item",
        url="https://example.com/kept",
    )

    response = cancel(client, post["id"], admin_headers)

    body = response.json()
    assert response.status_code == 200
    assert body["post_id"] == post["id"]
    assert body["status"] == "cancelled"
    assert body["cancel_reason"] == "admin"
    assert body["cancelled_at"] is not None
    assert body["already_cancelled"] is False
    replacement_id = body["replacement_post_id"]
    assert replacement_id not in (None, post["id"])

    replacement = client.app.state.post_repository.get_post(replacement_id)
    assert replacement["status"] == "collecting"
    assert replacement["period_start"] == post["period_start"]
    assert replacement["period_end"] == post["period_end"]

    with Database(postgres_url).connection() as conn:
        row = conn.execute(
            "SELECT post_id FROM post_items WHERE id = %s",
            (item_id,),
        ).fetchone()
    assert row["post_id"] == post["id"]

    events = [
        event
        for event in events_for(Database(postgres_url), post["id"])
        if event["event"] == "cancelled"
    ]
    assert len(events) == 1
    assert events[0]["metadata"] == {"reason": "admin"}


def test_cancel_review_has_no_replacement(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )

    response = cancel(client, post_id, admin_headers)

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "cancelled"
    assert body["replacement_post_id"] is None
    assert client.app.state.post_repository.count_by_status()["collecting"] == 1


def test_cancel_selected_has_no_replacement(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)

    response = cancel(client, post_id, admin_headers)

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "cancelled"
    assert body["replacement_post_id"] is None


def test_cancel_ready_has_no_replacement(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    install_body(client, FakeBodyAIClient(body_says("Ready.")))
    generate(client, post_id, bot_headers)

    response = cancel(client, post_id, admin_headers)

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "cancelled"
    assert body["replacement_post_id"] is None


def test_double_cancel_returns_original_timestamp_and_reason(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    first = cancel(client, post_id, admin_headers, reason="first reason")
    second = cancel(client, post_id, admin_headers, reason="second reason")

    first_body = first.json()
    body = second.json()
    assert first.status_code == 200
    assert second.status_code == 200
    assert body["already_cancelled"] is True
    assert body["cancelled_at"] == first_body["cancelled_at"]
    assert body["cancel_reason"] == "first reason"
    events = [
        event
        for event in events_for(Database(postgres_url), post_id)
        if event["event"] == "cancelled"
    ]
    assert len(events) == 1


def test_cancel_published_returns_409(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    install_body(client, FakeBodyAIClient(body_says("Ready.")))
    generate(client, post_id, bot_headers)
    publish(client, post_id, bot_headers)

    response = cancel(client, post_id, admin_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "published"
    assert detail["context"]["allowed_statuses"] == []


def test_cancel_custom_reason_is_stored(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )

    response = cancel(client, post_id, admin_headers, reason="duplicate week")

    body = response.json()
    assert response.status_code == 200
    assert body["cancel_reason"] == "duplicate week"
    stored = client.app.state.post_repository.get_post(post_id)
    assert stored["cancel_reason"] == "duplicate week"


def test_body_idempotent_replay(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    ai = FakeBodyAIClient(body_says("Once."))
    install_body(client, ai)
    headers = {**bot_headers, "Idempotency-Key": "body-key"}

    first = generate(client, post_id, headers)
    second = generate(client, post_id, headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()
    assert second.headers["idempotency-replayed"] == "true"
    assert len(ai.requests) == 1
    assert len(body_runs_for(Database(postgres_url), post_id)) == 1


def test_publish_idempotent_replay(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = selected_post(client, admin_headers, bot_headers, postgres_url)
    install_body(client, FakeBodyAIClient(body_says("Ready.")))
    generate(client, post_id, bot_headers)
    headers = {**bot_headers, "Idempotency-Key": "publish-key"}

    first = publish(client, post_id, headers)
    second = publish(client, post_id, headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()
    assert second.headers["idempotency-replayed"] == "true"
    events = [
        event
        for event in events_for(Database(postgres_url), post_id)
        if event["event"] == "published"
    ]
    assert len(events) == 1


def test_cancel_idempotent_replay(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post = client.app.state.post_repository.get_collecting_post()
    headers = {**admin_headers, "Idempotency-Key": "cancel-key"}

    first = cancel(client, post["id"], headers)
    second = cancel(client, post["id"], headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()
    assert second.headers["idempotency-replayed"] == "true"
    counts = client.app.state.post_repository.count_by_status()
    assert counts["collecting"] == 1
    events = [
        event
        for event in events_for(Database(postgres_url), post["id"])
        if event["event"] == "cancelled"
    ]
    assert len(events) == 1


def test_body_trims_total_to_the_cap(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
    settings,
):
    post_id, _ = selected_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
        count=5,
    )
    tuned = settings.model_copy(update={"post_body_total_max_chars": 300})
    install_body(client, FakeBodyAIClient(body_says("word " * 100)), tuned)

    response = generate(client, post_id, bot_headers)

    body = response.json()
    assert response.status_code == 200
    assert len(body["body"]) <= 300
    assert "5. Item 5" in body["body"]
    stored = client.app.state.post_repository.get_post(post_id)
    assert stored["body"] == body["body"]
