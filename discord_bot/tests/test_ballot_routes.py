from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.db import Database
from app.services.posts import (
    BallotService,
    PostActor,
    PostEventType,
    PostStatus,
    ShortlistService,
)
from tests.post_helpers import (
    FakeAIClient,
    add_post_item,
    events_for,
    rank_all,
)

UTC = timezone.utc
REVIEW_MESSAGE = {
    "message_id": "1180000000000000000",
    "channel_id": "1170000000000000000",
}


def install_ballot_service(client, settings):
    service = BallotService(client.app.state.post_repository, settings)
    client.app.state.ballot_service = service
    return service


def create_review_post(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
    *,
    count=3,
    scores=None,
    record=True,
):
    post = client.app.state.post_repository.get_collecting_post()
    for index in range(1, count + 1):
        add_post_item(
            Database(postgres_url),
            post["id"],
            title=f"Item {index}",
            url=f"https://example.com/item-{index}",
            created_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        )
    ai = FakeAIClient(rank_all(scores=scores))
    client.app.state.shortlist_service = ShortlistService(
        client.app.state.post_repository,
        client.app.state.post_lifecycle,
        ai,
        client.app.state.settings,
    )
    response = client.post(
        f"/api/v1/posts/{post['id']}/shortlist",
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    post_id = body["post"]["id"]
    candidates = [candidate["post_item_id"] for candidate in body["candidates"]]
    if record:
        recorded = client.post(
            f"/api/v1/posts/{post_id}/review-message",
            json=REVIEW_MESSAGE,
            headers=bot_headers,
        )
        assert recorded.status_code == 200, recorded.text
    return post_id, candidates


def submit(client, post_id, user_id, picks, headers):
    return client.put(
        f"/api/v1/posts/{post_id}/ballots/{user_id}",
        json={"post_item_ids": picks},
        headers=headers,
    )


def withdraw(client, post_id, user_id, headers):
    return client.delete(
        f"/api/v1/posts/{post_id}/ballots/{user_id}",
        headers=headers,
    )


def set_deadline(postgres_url, post_id, when):
    db = Database(postgres_url)
    with db.connection() as conn, conn:
        conn.execute(
            "UPDATE posts SET ballot_deadline_at = %s WHERE id = %s",
            (when, post_id),
        )


def ballot_events_for(db, post_id):
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM post_ballot_events
            WHERE post_id = %s
            ORDER BY id ASC
            """,
            (post_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def parse(value):
    return datetime.fromisoformat(value)


def test_ballot_min_ballots_must_be_at_least_one():
    with pytest.raises(ValidationError):
        Settings(ballot_min_ballots=0)


def test_current_prefers_the_review_post(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = create_review_post(client, admin_headers, bot_headers, postgres_url)
    assert client.app.state.post_repository.get_collecting_post() is not None

    response = client.get("/api/v1/posts/current", headers=bot_headers)

    assert response.status_code == 200
    assert response.json()["id"] == post_id
    assert response.json()["status"] == "review"


def test_collecting_returns_the_collecting_post(client, bot_headers):
    post = client.app.state.post_repository.get_collecting_post()

    response = client.get("/api/v1/posts/collecting", headers=bot_headers)

    assert response.status_code == 200
    assert response.json()["id"] == post["id"]
    assert response.json()["status"] == "collecting"


def test_current_falls_back_to_the_collecting_post(client, bot_headers):
    post = client.app.state.post_repository.get_collecting_post()

    response = client.get("/api/v1/posts/current", headers=bot_headers)

    assert response.status_code == 200
    assert response.json()["id"] == post["id"]
    assert response.json()["status"] == "collecting"


def test_post_detail_missing_returns_404(client, bot_headers):
    response = client.get("/api/v1/posts/999999", headers=bot_headers)

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"


def test_candidates_missing_returns_404(client, bot_headers):
    response = client.get("/api/v1/posts/999999/candidates", headers=bot_headers)

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"


def test_candidates_empty_for_collecting_post(client, bot_headers):
    post = client.app.state.post_repository.get_collecting_post()

    response = client.get(
        f"/api/v1/posts/{post['id']}/candidates",
        headers=bot_headers,
    )

    body = response.json()
    assert response.status_code == 200
    assert body["post_id"] == post["id"]
    assert body["status"] == "collecting"
    assert body["items"] == []


def test_candidates_return_shortlisted_items_with_counts(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
        count=2,
    )

    response = client.get(
        f"/api/v1/posts/{post_id}/candidates",
        headers=bot_headers,
    )

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "review"
    assert body["ballot_extensions"] == 0
    assert [item["post_item_id"] for item in body["items"]] == candidates
    assert all(item["vote_count"] == 0 for item in body["items"])


def test_results_returns_ballots_and_all_items(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
        count=3,
    )
    submit(client, post_id, "user-2", candidates[:2], bot_headers)
    submit(client, post_id, "user-1", [candidates[0]], bot_headers)

    response = client.get(
        f"/api/v1/posts/{post_id}/results",
        headers=admin_headers,
    )

    body = response.json()
    assert response.status_code == 200
    assert body["post_id"] == post_id
    assert body["status"] == "review"
    assert body["ballot_count"] == 2
    assert [ballot["user_id"] for ballot in body["ballots"]] == [
        "user-1",
        "user-2",
    ]
    assert body["ballots"][0]["post_item_ids"] == [candidates[0]]
    assert body["ballots"][1]["post_item_ids"] == sorted(candidates[:2])
    items = {item["post_item_id"]: item for item in body["items"]}
    assert items[candidates[0]]["decision"] == "shortlisted"
    assert items[candidates[0]]["rank"] == 1
    assert items[candidates[0]]["vote_count"] == 2
    assert items[candidates[1]]["vote_count"] == 1
    assert items[candidates[2]]["vote_count"] == 0


def test_results_after_close_include_selected_and_not_chosen(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
        count=3,
    )
    submit(client, post_id, "user-1", candidates[:2], bot_headers)
    client.post(f"/api/v1/posts/{post_id}/close", headers=bot_headers)

    response = client.get(
        f"/api/v1/posts/{post_id}/results",
        headers=admin_headers,
    )

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "selected"
    assert [item["decision"] for item in body["items"]] == [
        "selected",
        "selected",
        "not_chosen",
    ]
    assert [item["position"] for item in body["items"]] == [1, 2, None]
    assert [item["vote_count"] for item in body["items"]] == [1, 1, 0]


def test_results_include_pending_items(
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
        count=2,
    )
    pending_id = add_post_item(
        Database(postgres_url),
        post_id,
        title="Late item",
        url="https://example.com/late",
    )

    response = client.get(
        f"/api/v1/posts/{post_id}/results",
        headers=admin_headers,
    )

    body = response.json()
    assert response.status_code == 200
    assert body["items"][0]["post_item_id"] == pending_id
    assert body["items"][0]["decision"] == "pending"
    assert body["items"][0]["title"] == "Late item"
    assert body["items"][0]["url"] == "https://example.com/late"
    assert body["items"][0]["vote_count"] == 0


def test_results_requires_the_admin_token(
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

    response = client.get(
        f"/api/v1/posts/{post_id}/results",
        headers=bot_headers,
    )

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthorized"


def test_results_missing_returns_404(client, admin_headers):
    response = client.get(
        "/api/v1/posts/999999/results",
        headers=admin_headers,
    )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"


def test_empty_ballot_is_rejected(client, admin_headers, bot_headers, postgres_url):
    post_id, _ = create_review_post(client, admin_headers, bot_headers, postgres_url)

    response = submit(client, post_id, "1", [], bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 422
    assert detail["code"] == "validation_error"
    assert detail["context"]["reason"] == "empty"


def test_too_many_picks_is_rejected(client, admin_headers, bot_headers, postgres_url):
    post_id, _ = create_review_post(client, admin_headers, bot_headers, postgres_url)

    response = submit(client, post_id, "1", [1, 2, 3, 4, 5, 6], bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 422
    assert detail["code"] == "validation_error"
    assert detail["context"]["reason"] == "too_many"


def test_duplicate_picks_is_rejected(client, admin_headers, bot_headers, postgres_url):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )

    response = submit(
        client,
        post_id,
        "1",
        [candidates[0], candidates[0]],
        bot_headers,
    )

    detail = response.json()["detail"]
    assert response.status_code == 422
    assert detail["code"] == "validation_error"
    assert detail["context"]["duplicate_post_item_ids"] == [candidates[0]]


def test_pick_from_another_post_is_rejected(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = create_review_post(client, admin_headers, bot_headers, postgres_url)
    db = Database(postgres_url)
    with db.connection() as conn, conn:
        other = conn.execute(
            """
            INSERT INTO posts (status, period_start, period_end, created_at)
            VALUES ('cancelled', '2026-11-23', '2026-11-29', %s)
            RETURNING id
            """,
            (datetime(2026, 11, 23, tzinfo=UTC),),
        ).fetchone()
    other_item = add_post_item(
        db,
        int(other["id"]),
        title="Elsewhere",
        url="https://example.com/elsewhere",
    )

    response = submit(client, post_id, "1", [other_item], bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 422
    assert detail["code"] == "validation_error"
    assert detail["context"]["missing_post_item_ids"] == [other_item]


def test_non_shortlisted_pick_is_rejected(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = create_review_post(client, admin_headers, bot_headers, postgres_url)
    pending_item = add_post_item(
        Database(postgres_url),
        post_id,
        title="Late item",
        url="https://example.com/late",
    )

    response = submit(client, post_id, "1", [pending_item], bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 422
    assert detail["code"] == "validation_error"
    assert detail["context"]["invalid_post_item_ids"] == [pending_item]


def test_ballot_on_collecting_post_returns_409(client, bot_headers):
    post = client.app.state.post_repository.get_collecting_post()

    response = submit(client, post["id"], "1", [1], bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "collecting"
    assert detail["context"]["allowed_statuses"] == ["review"]


def test_ballot_before_review_message_returns_409(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
        record=False,
    )

    response = submit(client, post_id, "1", [candidates[0]], bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["allowed_statuses"] == []


def test_ballot_after_deadline_returns_409(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )
    past = datetime(2026, 1, 1, tzinfo=UTC)
    set_deadline(postgres_url, post_id, past)

    response = submit(client, post_id, "1", [candidates[0]], bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "ballot_closed"
    assert detail["context"]["ballot_deadline_at"] == past.isoformat(
        timespec="seconds"
    )


def test_latest_ballot_wins_and_writes_events(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
        count=3,
    )
    user_id = "123456789012345678"

    first = submit(client, post_id, user_id, candidates[:2], bot_headers)
    second = submit(
        client,
        post_id,
        user_id,
        candidates[1:],
        {**bot_headers, "X-Interaction-Id": "interaction-1"},
    )

    first_body = first.json()
    body = second.json()
    assert first.status_code == 200
    assert second.status_code == 200
    assert first_body["ballot"]["post_item_ids"] == candidates[:2]
    assert body["ballot"]["user_id"] == user_id
    assert body["ballot"]["post_item_ids"] == candidates[1:]
    assert body["ballot"]["created_at"] == first_body["ballot"]["created_at"]
    assert parse(body["ballot"]["updated_at"]) >= parse(
        body["ballot"]["created_at"]
    )
    assert body["ballot_count"] == 1

    counts = {
        item["post_item_id"]: item["vote_count"] for item in body["counts"]
    }
    assert list(counts) == candidates
    assert counts[candidates[0]] == 0
    assert counts[candidates[1]] == 1
    assert counts[candidates[2]] == 1

    db = Database(postgres_url)
    ballot_events = ballot_events_for(db, post_id)
    assert [event["action"] for event in ballot_events] == ["submit", "submit"]
    assert ballot_events[-1]["picks"] == candidates[1:]
    assert ballot_events[-1]["interaction_id"] == "interaction-1"

    submitted = [
        event
        for event in events_for(db, post_id)
        if event["event"] == "ballot_submitted"
    ]
    assert len(submitted) == 2
    assert submitted[-1]["actor_id"] == user_id
    assert submitted[-1]["metadata"] == {
        "picks": candidates[1:],
        "interaction_id": "interaction-1",
    }


def test_withdraw_removes_the_ballot_and_writes_one_event(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )
    user_id = "123456789012345678"
    submit(client, post_id, user_id, candidates[:2], bot_headers)

    first = withdraw(client, post_id, user_id, bot_headers)
    second = withdraw(client, post_id, user_id, bot_headers)

    body = first.json()
    assert first.status_code == 200
    assert body["ballot"] is None
    assert body["ballot_count"] == 0
    assert all(item["vote_count"] == 0 for item in body["counts"])
    assert second.status_code == 200
    assert second.json() == body

    db = Database(postgres_url)
    ballot_events = ballot_events_for(db, post_id)
    assert [event["action"] for event in ballot_events] == ["submit", "withdraw"]
    assert ballot_events[-1]["picks"] == sorted(candidates[:2])
    withdrawn = [
        event
        for event in events_for(db, post_id)
        if event["event"] == "ballot_withdrawn"
    ]
    assert len(withdrawn) == 1
    assert withdrawn[0]["metadata"] == {
        "picks": sorted(candidates[:2]),
        "interaction_id": None,
    }


def test_withdraw_after_deadline_returns_409(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )
    submit(client, post_id, "1", [candidates[0]], bot_headers)
    set_deadline(postgres_url, post_id, datetime(2026, 1, 1, tzinfo=UTC))

    response = withdraw(client, post_id, "1", bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "ballot_closed"
    detail = client.app.state.post_repository.get_post_detail(post_id)
    assert detail["ballot_count"] == 1


def test_extend_before_review_message_returns_409(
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
        record=False,
    )

    response = client.post(f"/api/v1/posts/{post_id}/extend", headers=bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "review"
    assert detail["context"]["allowed_statuses"] == []


def test_extend_adds_the_default_window(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = create_review_post(client, admin_headers, bot_headers, postgres_url)
    original = parse(
        client.get(
            f"/api/v1/posts/{post_id}",
            headers=bot_headers,
        ).json()["ballot_deadline_at"]
    )

    response = client.post(f"/api/v1/posts/{post_id}/extend", headers=bot_headers)

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "review"
    assert body["ballot_extensions"] == 1
    assert body["max_extensions"] == 0
    assert parse(body["ballot_deadline_at"]) == original + timedelta(hours=24)


def test_extend_is_unlimited_by_default(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = create_review_post(client, admin_headers, bot_headers, postgres_url)
    original = parse(
        client.get(
            f"/api/v1/posts/{post_id}",
            headers=bot_headers,
        ).json()["ballot_deadline_at"]
    )

    client.post(f"/api/v1/posts/{post_id}/extend", headers=bot_headers)
    response = client.post(f"/api/v1/posts/{post_id}/extend", headers=bot_headers)

    body = response.json()
    assert response.status_code == 200
    assert body["ballot_extensions"] == 2
    assert parse(body["ballot_deadline_at"]) == original + timedelta(hours=48)


def test_extend_cap_returns_409(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
    settings,
):
    post_id, _ = create_review_post(client, admin_headers, bot_headers, postgres_url)
    install_ballot_service(
        client,
        settings.model_copy(update={"ballot_max_extensions": 1}),
    )
    client.post(f"/api/v1/posts/{post_id}/extend", headers=bot_headers)

    response = client.post(f"/api/v1/posts/{post_id}/extend", headers=bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "extension_limit_reached"
    assert detail["context"] == {
        "max_extensions": 1,
        "ballot_extensions": 1,
    }


def test_extend_after_deadline_moves_the_past_deadline(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = create_review_post(client, admin_headers, bot_headers, postgres_url)
    past = datetime(2026, 1, 1, tzinfo=UTC)
    set_deadline(postgres_url, post_id, past)

    response = client.post(f"/api/v1/posts/{post_id}/extend", headers=bot_headers)

    body = response.json()
    assert response.status_code == 200
    assert body["ballot_extensions"] == 1
    assert parse(body["ballot_deadline_at"]) == past + timedelta(hours=24)


def test_bot_state_reminder_is_first_wins(client, bot_headers, postgres_url):
    post = client.app.state.post_repository.get_collecting_post()

    first = client.post(
        f"/api/v1/posts/{post['id']}/bot-state",
        json={"reminder_sent": True},
        headers=bot_headers,
    )
    second = client.post(
        f"/api/v1/posts/{post['id']}/bot-state",
        json={"reminder_sent": True},
        headers=bot_headers,
    )

    assert first.status_code == 200
    assert first.json()["changed"] == ["reminder_sent_at"]
    stored = first.json()["post"]["reminder_sent_at"]
    assert stored is not None
    assert second.status_code == 200
    assert second.json()["changed"] == []
    assert second.json()["post"]["reminder_sent_at"] == stored

    events = [
        event
        for event in events_for(Database(postgres_url), post["id"])
        if event["event"] == "reminder_sent"
    ]
    assert len(events) == 1


def test_bot_state_deadline_action_is_first_wins(
    client,
    bot_headers,
    postgres_url,
):
    post = client.app.state.post_repository.get_collecting_post()

    first = client.post(
        f"/api/v1/posts/{post['id']}/bot-state",
        json={"deadline_action": "notify"},
        headers=bot_headers,
    )
    second = client.post(
        f"/api/v1/posts/{post['id']}/bot-state",
        json={"deadline_action": "close"},
        headers=bot_headers,
    )

    assert first.status_code == 200
    assert first.json()["changed"] == ["deadline_action_at"]
    stored = first.json()["post"]["deadline_action_at"]
    assert stored is not None
    assert second.status_code == 200
    assert second.json()["changed"] == []
    assert second.json()["post"]["deadline_action_at"] == stored

    events = [
        event
        for event in events_for(Database(postgres_url), post["id"])
        if event["event"] == "deadline_action"
    ]
    assert len(events) == 1
    assert events[0]["metadata"] == {
        "action": "notify",
        "interaction_id": None,
    }


def test_bot_state_invalid_action_returns_domain_422(client, bot_headers):
    post = client.app.state.post_repository.get_collecting_post()

    response = client.post(
        f"/api/v1/posts/{post['id']}/bot-state",
        json={"deadline_action": "explode"},
        headers=bot_headers,
    )

    detail = response.json()["detail"]
    assert response.status_code == 422
    assert detail["code"] == "validation_error"
    assert detail["context"]["deadline_action"] == "explode"


def test_bot_state_empty_body_returns_domain_422(client, bot_headers):
    post = client.app.state.post_repository.get_collecting_post()

    response = client.post(
        f"/api/v1/posts/{post['id']}/bot-state",
        json={},
        headers=bot_headers,
    )

    detail = response.json()["detail"]
    assert response.status_code == 422
    assert detail["code"] == "validation_error"


def test_close_before_review_message_returns_409(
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
        record=False,
    )

    response = client.post(f"/api/v1/posts/{post_id}/close", headers=bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "review"
    assert detail["context"]["allowed_statuses"] == []


def test_close_below_quorum_returns_409_and_changes_nothing(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, _ = create_review_post(client, admin_headers, bot_headers, postgres_url)

    response = client.post(f"/api/v1/posts/{post_id}/close", headers=bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "no_quorum"
    assert detail["context"] == {"ballot_count": 0, "min_ballots": 1}
    post = client.app.state.post_repository.get_post(post_id)
    assert post["status"] == "review"
    assert post["closed_at"] is None


def test_close_tallies_by_votes_then_rank(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
        count=3,
    )
    submit(client, post_id, "1", candidates[:2], bot_headers)
    submit(client, post_id, "2", [candidates[0], candidates[2]], bot_headers)

    response = client.post(f"/api/v1/posts/{post_id}/close", headers=bot_headers)

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "selected"
    assert body["ballot_count"] == 2
    assert body["already_closed"] is False
    assert body["closed_at"] is not None
    assert [item["post_item_id"] for item in body["selected"]] == candidates
    assert [item["position"] for item in body["selected"]] == [1, 2, 3]
    assert [item["vote_count"] for item in body["selected"]] == [2, 1, 1]
    assert body["not_chosen"] == []

    post = client.app.state.post_repository.get_post(post_id)
    assert post["status"] == "selected"
    assert post["closed_at"] is not None
    assert post["selected_at"] is not None
    decisions = [
        event
        for event in events_for(Database(postgres_url), post_id)
        if event["event"] == "closed"
    ]
    assert len(decisions) == 1
    assert decisions[0]["metadata"] == {
        "ballot_count": 2,
        "selected_count": 3,
        "selected_post_item_ids": candidates,
        "min_ballots": 1,
    }


def test_close_does_not_fill_empty_slots(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
        count=6,
    )
    submit(client, post_id, "1", [candidates[0], candidates[2]], bot_headers)

    response = client.post(f"/api/v1/posts/{post_id}/close", headers=bot_headers)

    body = response.json()
    assert response.status_code == 200
    assert [item["post_item_id"] for item in body["selected"]] == [
        candidates[0],
        candidates[2],
    ]
    assert [item["position"] for item in body["selected"]] == [1, 2]
    assert body["not_chosen"] == [
        candidates[1],
        candidates[3],
        candidates[4],
        candidates[5],
    ]


def test_repeat_close_returns_the_same_selection(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )
    submit(client, post_id, "1", candidates[:2], bot_headers)
    first = client.post(f"/api/v1/posts/{post_id}/close", headers=bot_headers)

    second = client.post(f"/api/v1/posts/{post_id}/close", headers=bot_headers)

    body = second.json()
    assert second.status_code == 200
    assert body["already_closed"] is True
    assert body["status"] == "selected"
    assert body["closed_at"] == first.json()["closed_at"]
    assert body["selected"] == first.json()["selected"]
    assert body["not_chosen"] == first.json()["not_chosen"]
    closed = [
        event
        for event in events_for(Database(postgres_url), post_id)
        if event["event"] == "closed"
    ]
    assert len(closed) == 1


def test_candidates_after_close_include_selected_and_not_chosen(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )
    submit(client, post_id, "1", candidates[:2], bot_headers)
    client.post(f"/api/v1/posts/{post_id}/close", headers=bot_headers)

    response = client.get(
        f"/api/v1/posts/{post_id}/candidates",
        headers=bot_headers,
    )

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "selected"
    assert [item["decision"] for item in body["items"]] == [
        "selected",
        "selected",
        "not_chosen",
    ]
    assert [item["position"] for item in body["items"]] == [1, 2, None]
    assert [item["vote_count"] for item in body["items"]] == [1, 1, 0]


def test_close_after_ready_or_published_returns_the_stored_selection(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )
    submit(client, post_id, "1", candidates[:2], bot_headers)
    first = client.post(f"/api/v1/posts/{post_id}/close", headers=bot_headers)
    lifecycle = client.app.state.post_lifecycle

    lifecycle.transition(
        post_id,
        PostStatus.READY,
        expected_status=PostStatus.SELECTED,
        event=PostEventType.BODY_GENERATED,
        actor_type=PostActor.BOT,
    )
    ready = client.post(f"/api/v1/posts/{post_id}/close", headers=bot_headers)
    assert ready.status_code == 200
    assert ready.json()["already_closed"] is True
    assert ready.json()["status"] == "ready"
    assert ready.json()["selected"] == first.json()["selected"]

    lifecycle.transition(
        post_id,
        PostStatus.PUBLISHED,
        expected_status=PostStatus.READY,
        event=PostEventType.PUBLISHED,
        actor_type=PostActor.BOT,
    )
    published = client.post(f"/api/v1/posts/{post_id}/close", headers=bot_headers)
    assert published.status_code == 200
    assert published.json()["already_closed"] is True
    assert published.json()["status"] == "published"
    assert published.json()["selected"] == first.json()["selected"]


def test_close_on_collecting_post_returns_409(client, bot_headers):
    post = client.app.state.post_repository.get_collecting_post()

    response = client.post(f"/api/v1/posts/{post['id']}/close", headers=bot_headers)

    detail = response.json()["detail"]
    assert response.status_code == 409
    assert detail["code"] == "invalid_state"
    assert detail["context"]["current_status"] == "collecting"
    assert detail["context"]["allowed_statuses"] == ["review"]


def test_ballot_submit_idempotent_replay(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )
    headers = {**bot_headers, "Idempotency-Key": "ballot-key"}
    request = {"post_item_ids": candidates[:2]}

    first = client.put(
        f"/api/v1/posts/{post_id}/ballots/1",
        json=request,
        headers=headers,
    )
    second = client.put(
        f"/api/v1/posts/{post_id}/ballots/1",
        json=request,
        headers=headers,
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()
    assert second.headers["idempotency-replayed"] == "true"
    events = ballot_events_for(Database(postgres_url), post_id)
    assert len(events) == 1


def test_close_idempotent_replay(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )
    submit(client, post_id, "1", candidates[:2], bot_headers)
    headers = {**bot_headers, "Idempotency-Key": "close-key"}

    first = client.post(
        f"/api/v1/posts/{post_id}/close",
        headers=headers,
    )
    second = client.post(
        f"/api/v1/posts/{post_id}/close",
        headers=headers,
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()
    assert second.headers["idempotency-replayed"] == "true"
    closed = [
        event
        for event in events_for(Database(postgres_url), post_id)
        if event["event"] == "closed"
    ]
    assert len(closed) == 1


def test_ballot_routes_require_the_bot_token(
    client,
    admin_headers,
    bot_headers,
    postgres_url,
):
    post_id, candidates = create_review_post(
        client,
        admin_headers,
        bot_headers,
        postgres_url,
    )

    response = client.put(
        f"/api/v1/posts/{post_id}/ballots/1",
        json={"post_item_ids": candidates[:1]},
    )

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthorized"


def test_bot_state_unknown_post_returns_404(client, bot_headers):
    response = client.post(
        "/api/v1/posts/999999/bot-state",
        json={"reminder_sent": True},
        headers=bot_headers,
    )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"
