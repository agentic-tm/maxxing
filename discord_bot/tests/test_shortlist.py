from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.ai.schemas import (
    ShortlistDraft,
    ShortlistItem,
    ShortlistRankDraft,
)
from app.db import Database
from app.services.posts import (
    InvalidPostTransition,
    PostActor,
    PostStatus,
    PostLifecycle,
    PostRepository,
    ShortlistService,
)
from app.services.posts.models import ReviewMessageConflict
from app.services.posts.shortlist import (
    ShortlistFailed,
    canonical_key,
    dedupe_exact,
    normalize_title,
)
from tests.post_helpers import (
    FakeAIClient,
    add_post_item,
    decisions_for,
    events_for,
    fail_always,
    rank_all,
    runs_for,
)

UTC = timezone.utc


def build_service(postgres_url, settings, ai):
    db = Database(postgres_url)
    repository = PostRepository(db)
    lifecycle = PostLifecycle(repository, settings)
    return (
        ShortlistService(repository, lifecycle, ai, settings),
        repository,
        lifecycle,
        db,
    )


def generate(service, post_id):
    return asyncio.run(
        service.generate(
            post_id,
            actor_type=PostActor.ADMIN,
            actor_id="admin-1",
        )
    )


def make_item(
    post_item_id: int,
    *,
    title: str = "Story",
    url: str = "https://example.com/story",
    canonical_url: str = "",
    item_date: datetime | None = None,
    source: str = "Source",
    tags: list[str] | None = None,
) -> ShortlistItem:
    return ShortlistItem(
        post_item_id=post_item_id,
        news_item_id=post_item_id,
        title=title,
        summary="Summary",
        url=url,
        canonical_url=canonical_url,
        tags=tags or [],
        source=source,
        item_date=item_date or datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
    )


def test_canonical_key_normalizes_tracking_fragments_case_and_slash():
    item = make_item(
        1,
        url="https://Example.com/News/?utm_source=x&fbclid=1#section",
    )

    assert canonical_key(item) == "https://example.com/News"


def test_canonical_key_prefers_canonical_url_and_falls_back_to_raw():
    assert (
        canonical_key(
            make_item(
                1,
                url="https://a.example/x",
                canonical_url="https://b.example/y?utm_medium=z",
            )
        )
        == "https://b.example/y"
    )
    assert canonical_key(make_item(1, url="Not A URL")) == "not a url"


def test_title_normalization_handles_unicode_punctuation_and_whitespace():
    assert normalize_title("  Timișoara’s “AI” Lab!! ") == "timișoara s ai lab"
    assert normalize_title("AI -- Lab!!!") == "ai lab"
    assert normalize_title("   ") == ""


def test_dedupe_by_canonical_url_keeps_the_oldest_item():
    older = make_item(
        1,
        title="Older",
        url="https://example.com/a?utm_source=x",
        item_date=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
    )
    newer = make_item(
        2,
        title="Newer",
        url="https://example.com/a/#fragment",
        item_date=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
    )

    survivors, duplicates = dedupe_exact([newer, older])

    assert [item.post_item_id for item in survivors] == [1]
    assert len(duplicates) == 1
    assert duplicates[0].decision is not None
    assert duplicates[0].post_item_id == 2
    assert duplicates[0].duplicate_of_id == 1


def test_dedupe_by_title_keeps_the_oldest_item():
    older = make_item(
        1,
        title="Same Story!",
        url="https://example.com/a",
        item_date=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
    )
    newer = make_item(
        2,
        title="same story",
        url="https://example.com/b",
        item_date=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
    )

    survivors, duplicates = dedupe_exact([newer, older])

    assert [item.post_item_id for item in survivors] == [1]
    assert duplicates[0].duplicate_of_id == 1


def test_duplicate_keys_resolve_to_the_kept_representative():
    first = make_item(
        1,
        title="Shared title",
        url="https://example.com/a",
        item_date=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
    )
    duplicate = make_item(
        2,
        title="Shared title",
        url="https://example.com/b",
        item_date=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
    )
    third = make_item(
        3,
        title="Other title",
        url="https://example.com/b",
        item_date=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
    )
    fourth = make_item(
        4,
        title="Other title",
        url="https://example.com/c",
        item_date=datetime(2026, 12, 1, 11, 0, tzinfo=UTC),
    )

    survivors, duplicates = dedupe_exact([first, duplicate, third, fourth])

    assert [item.post_item_id for item in survivors] == [1]
    assert [decision.post_item_id for decision in duplicates] == [2, 3, 4]
    assert {decision.duplicate_of_id for decision in duplicates} == {1}


def test_batches_follow_the_configured_batch_size(postgres_url, settings):
    ai = FakeAIClient(rank_all())
    tuned = settings.model_copy(update={"shortlist_batch_size": 2})
    service, repository, lifecycle, db = build_service(postgres_url, tuned, ai)
    post = lifecycle.ensure_collecting_post()
    when = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    for index in range(5):
        add_post_item(
            db,
            post["id"],
            title=f"Story {index}",
            url=f"https://example.com/{index}",
            created_at=when,
        )

    generate(service, post["id"])

    assert [len(request.items) for request in ai.requests] == [2, 2, 1]


def test_ranking_assigns_ranks_filters_and_resolves_ai_duplicates(
    postgres_url,
    settings,
):
    ai = FakeAIClient(rank_all(duplicates={6: 1}))
    tuned = settings.model_copy(update={"shortlist_candidate_count": 2})
    service, repository, lifecycle, db = build_service(postgres_url, tuned, ai)
    post = lifecycle.ensure_collecting_post()
    when = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    ids = [
        add_post_item(
            db,
            post["id"],
            title=f"Story {index}",
            url=f"https://example.com/{index}",
            created_at=when,
        )
        for index in range(6)
    ]

    outcome = generate(service, post["id"])

    rows = {row["id"]: row for row in decisions_for(db, post["id"])}
    assert rows[ids[0]]["decision"] == "shortlisted"
    assert rows[ids[0]]["rank"] == 1
    assert rows[ids[1]]["decision"] == "shortlisted"
    assert rows[ids[1]]["rank"] == 2
    assert {rows[ids[index]]["decision"] for index in range(2, 5)} == {
        "filtered_out"
    }
    assert {rows[ids[index]]["rank"] for index in range(2, 6)} == {None}
    assert rows[ids[5]]["decision"] == "duplicate"
    assert rows[ids[5]]["duplicate_of_id"] == ids[0]
    assert outcome.run["mode"] == "ai"
    assert outcome.post["item_counts"]["shortlisted"] == 2


def test_duplicate_chains_resolve_to_the_root(postgres_url, settings):
    ai = FakeAIClient(rank_all(duplicates={2: 1, 3: 2}))
    service, repository, lifecycle, db = build_service(postgres_url, settings, ai)
    post = lifecycle.ensure_collecting_post()
    when = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    ids = [
        add_post_item(
            db,
            post["id"],
            title=f"Story {index}",
            url=f"https://example.com/{index}",
            created_at=when,
        )
        for index in range(3)
    ]

    generate(service, post["id"])

    rows = {row["id"]: row for row in decisions_for(db, post["id"])}
    assert rows[ids[1]]["duplicate_of_id"] == ids[0]
    assert rows[ids[2]]["duplicate_of_id"] == ids[0]


def test_duplicate_cycle_falls_back(postgres_url, settings):
    ai = FakeAIClient(rank_all(duplicates={1: 2, 2: 1}))
    service, repository, lifecycle, db = build_service(postgres_url, settings, ai)
    post = lifecycle.ensure_collecting_post()
    when = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    add_post_item(
        db,
        post["id"],
        title="One",
        url="https://example.com/one",
        created_at=when,
    )
    add_post_item(
        db,
        post["id"],
        title="Two",
        url="https://example.com/two",
        created_at=when,
    )

    outcome = generate(service, post["id"])

    assert outcome.run["mode"] == "fallback"
    rows = decisions_for(db, post["id"])
    assert {row["decision_reason"] for row in rows} == {"fallback"}


def _out_of_range(request, call):
    return ShortlistDraft(
        items=[
            ShortlistRankDraft(
                index=1,
                score=50,
                reason="a",
                duplicate_of=None,
            ),
            ShortlistRankDraft(
                index=3,
                score=50,
                reason="b",
                duplicate_of=None,
            ),
        ]
    )


def _missing(request, call):
    return ShortlistDraft(
        items=[
            ShortlistRankDraft(
                index=1,
                score=50,
                reason="a",
                duplicate_of=None,
            )
        ]
    )


def _duplicate_index(request, call):
    return ShortlistDraft(
        items=[
            ShortlistRankDraft(
                index=1,
                score=50,
                reason="a",
                duplicate_of=None,
            ),
            ShortlistRankDraft(
                index=1,
                score=40,
                reason="b",
                duplicate_of=None,
            ),
        ]
    )


def _self_duplicate(request, call):
    return ShortlistDraft(
        items=[
            ShortlistRankDraft(
                index=1,
                score=50,
                reason="a",
                duplicate_of=1,
            ),
            ShortlistRankDraft(
                index=2,
                score=40,
                reason="b",
                duplicate_of=None,
            ),
        ]
    )


def _out_of_bounds_score(request, call):
    return ShortlistDraft(
        items=[
            ShortlistRankDraft.model_construct(
                index=1,
                score=101,
                reason="a",
                duplicate_of=None,
            ),
            ShortlistRankDraft(
                index=2,
                score=40,
                reason="b",
                duplicate_of=None,
            ),
        ]
    )


@pytest.mark.parametrize(
    "responder",
    [
        _out_of_range,
        _missing,
        _duplicate_index,
        _self_duplicate,
        _out_of_bounds_score,
    ],
)
def test_invalid_batches_fall_back_for_the_whole_shortlist(
    postgres_url,
    settings,
    responder,
):
    ai = FakeAIClient(responder)
    service, repository, lifecycle, db = build_service(postgres_url, settings, ai)
    post = lifecycle.ensure_collecting_post()
    when = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    add_post_item(
        db,
        post["id"],
        title="One",
        url="https://example.com/one",
        created_at=when,
    )
    add_post_item(
        db,
        post["id"],
        title="Two",
        url="https://example.com/two",
        created_at=when,
    )

    outcome = generate(service, post["id"])

    assert outcome.run["mode"] == "fallback"
    assert outcome.run["error"]
    rows = decisions_for(db, post["id"])
    assert {row["decision_reason"] for row in rows} == {"fallback"}


def test_rank_model_rejects_out_of_bounds_scores():
    with pytest.raises(ValidationError):
        ShortlistRankDraft(
            index=1,
            score=101,
            reason="too high",
            duplicate_of=None,
        )


def test_snapshots_cover_every_decided_item(postgres_url, settings):
    ai = FakeAIClient(rank_all())
    tuned = settings.model_copy(update={"shortlist_candidate_count": 1})
    service, repository, lifecycle, db = build_service(postgres_url, tuned, ai)
    post = lifecycle.ensure_collecting_post()
    when = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    first = add_post_item(
        db,
        post["id"],
        title="Alpha",
        url="https://example.com/alpha?utm_source=x",
        source="Source One",
        created_at=when,
        tags=["ai", "local"],
    )
    duplicate = add_post_item(
        db,
        post["id"],
        title="Alpha duplicate",
        url="https://example.com/alpha#top",
        source="Source One",
        created_at=when,
    )
    filtered = add_post_item(
        db,
        post["id"],
        title="Beta",
        url="https://example.com/beta",
        source="Source One",
        created_at=when,
    )

    generate(service, post["id"])

    rows = {row["id"]: row for row in decisions_for(db, post["id"])}
    for post_item_id in (first, duplicate, filtered):
        row = rows[post_item_id]
        assert row["title_snapshot"] is not None
        assert row["summary_snapshot"] == "Summary"
        assert row["url_snapshot"]
        assert row["canonical_url_snapshot"]
        assert row["source_snapshot"] == "Source One"
        assert row["item_date_snapshot"] == when
        assert row["tags_snapshot"] is not None
        assert row["decided_at"] is not None
    assert rows[duplicate]["decision"] == "duplicate"
    assert rows[filtered]["decision"] == "filtered_out"


def test_one_failed_batch_falls_back_for_all_batches(postgres_url, settings):
    def responder(request, call):
        if call == 2:
            raise RuntimeError("boom")
        return rank_all()(request, call)

    ai = FakeAIClient(responder)
    tuned = settings.model_copy(update={"shortlist_batch_size": 1})
    service, repository, lifecycle, db = build_service(postgres_url, tuned, ai)
    post = lifecycle.ensure_collecting_post()
    when = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    for index in range(3):
        add_post_item(
            db,
            post["id"],
            title=f"Story {index}",
            url=f"https://example.com/{index}",
            created_at=when,
        )

    outcome = generate(service, post["id"])

    assert len(ai.requests) == 2
    assert outcome.run["mode"] == "fallback"
    assert "batch 2/3 failed" in outcome.run["error"]
    assert outcome.run["prompt_tokens"] == 10
    rows = decisions_for(db, post["id"])
    assert {row["decision_reason"] for row in rows} == {"fallback"}


def test_fallback_round_robins_sources_deterministically(
    postgres_url,
    settings,
):
    ai = FakeAIClient(fail_always)
    tuned = settings.model_copy(update={"shortlist_candidate_count": 4})
    service, repository, lifecycle, db = build_service(postgres_url, tuned, ai)
    post = lifecycle.ensure_collecting_post()
    base = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    a1 = add_post_item(
        db,
        post["id"],
        title="A1",
        url="https://example.com/a1",
        source="A",
        created_at=base,
    )
    a2 = add_post_item(
        db,
        post["id"],
        title="A2",
        url="https://example.com/a2",
        source="A",
        created_at=base - timedelta(days=3),
    )
    b1 = add_post_item(
        db,
        post["id"],
        title="B1",
        url="https://example.com/b1",
        source="B",
        created_at=base - timedelta(days=1),
    )
    add_post_item(
        db,
        post["id"],
        title="B2",
        url="https://example.com/b2",
        source="B",
        created_at=base - timedelta(days=4),
    )
    c1 = add_post_item(
        db,
        post["id"],
        title="C1",
        url="https://example.com/c1",
        source="C",
        created_at=base - timedelta(days=2),
    )

    outcome = generate(service, post["id"])

    ranks = {
        row["id"]: row["rank"]
        for row in decisions_for(db, post["id"])
        if row["decision"] == "shortlisted"
    }
    assert ranks == {a1: 1, b1: 2, c1: 3, a2: 4}
    assert outcome.run["mode"] == "fallback"


def test_fallback_disabled_leaves_the_post_unchanged(postgres_url, settings):
    ai = FakeAIClient(fail_always)
    tuned = settings.model_copy(update={"shortlist_fallback_enabled": False})
    service, repository, lifecycle, db = build_service(postgres_url, tuned, ai)
    post = lifecycle.ensure_collecting_post()
    when = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    for index in range(2):
        add_post_item(
            db,
            post["id"],
            title=f"Story {index}",
            url=f"https://example.com/{index}",
            created_at=when,
        )

    with pytest.raises(ShortlistFailed) as excinfo:
        generate(service, post["id"])

    assert repository.get_post(post["id"])["status"] == "collecting"
    assert repository.get_post(post["id"])["shortlist_run_id"] is None
    rows = decisions_for(db, post["id"])
    assert {row["decision"] for row in rows} == {"pending"}
    assert {row["title_snapshot"] for row in rows} == {None}
    runs = runs_for(db, post["id"])
    assert len(runs) == 1
    assert runs[0]["mode"] == "ai"
    assert runs[0]["error"]
    assert runs[0]["batch_count"] == 1
    assert runs[0]["item_count"] == 2
    assert excinfo.value.run_id == runs[0]["id"]


def test_zero_items_cancels_and_creates_the_next_post(postgres_url, settings):
    ai = FakeAIClient(rank_all())
    service, repository, lifecycle, db = build_service(postgres_url, settings, ai)
    post = lifecycle.ensure_collecting_post()

    outcome = generate(service, post["id"])

    assert ai.requests == []
    assert outcome.post["status"] == "cancelled"
    assert outcome.post["cancel_reason"] == "no_items"
    assert outcome.run is None
    assert outcome.candidates == []
    assert runs_for(db, post["id"]) == []
    next_post = repository.get_collecting_post()
    assert next_post is not None
    assert outcome.next_post_id == next_post["id"]
    cancelled = [
        event
        for event in events_for(db, post["id"])
        if event["event"] == "cancelled"
    ]
    assert len(cancelled) == 1
    assert cancelled[0]["metadata"] == {"reason": "no_items"}


def test_regeneration_recomputes_and_reuses_the_next_post(postgres_url, settings):
    ai = FakeAIClient(rank_all())
    service, repository, lifecycle, db = build_service(postgres_url, settings, ai)
    post = lifecycle.ensure_collecting_post()
    when = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    for index in range(2):
        add_post_item(
            db,
            post["id"],
            title=f"Story {index}",
            url=f"https://example.com/{index}",
            created_at=when,
        )
    first = generate(service, post["id"])
    third = add_post_item(
        db,
        post["id"],
        title="Late story",
        url="https://example.com/late",
        created_at=when + timedelta(hours=1),
    )

    second = generate(service, post["id"])

    runs = runs_for(db, post["id"])
    assert len(runs) == 2
    assert second.post["shortlist_run_id"] == runs[1]["id"]
    assert second.next_post_id == first.next_post_id
    assert repository.get_post(post["id"])["status"] == "review"
    rows = {row["id"]: row for row in decisions_for(db, post["id"])}
    assert rows[third]["decision"] == "shortlisted"
    assert rows[third]["title_snapshot"] == "Late story"
    assert second.post["item_counts"]["shortlisted"] == 3


def test_regeneration_blocked_after_the_review_message(postgres_url, settings):
    ai = FakeAIClient(rank_all())
    service, repository, lifecycle, db = build_service(postgres_url, settings, ai)
    post = lifecycle.ensure_collecting_post()
    add_post_item(
        db,
        post["id"],
        title="Story",
        url="https://example.com/story",
        created_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
    )
    generate(service, post["id"])
    lifecycle.record_review_message(
        post["id"],
        message_id="111",
        channel_id="222",
        actor_type=PostActor.BOT,
    )

    with pytest.raises(InvalidPostTransition) as excinfo:
        generate(service, post["id"])

    assert excinfo.value.current_status is PostStatus.REVIEW
    assert excinfo.value.allowed_statuses == frozenset()


def test_regeneration_racing_the_review_message_leaves_the_shortlist(
    postgres_url,
    settings,
):
    ai = FakeAIClient(rank_all())
    service, repository, lifecycle, db = build_service(postgres_url, settings, ai)
    post = lifecycle.ensure_collecting_post()
    when = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    first = add_post_item(
        db,
        post["id"],
        title="First story",
        url="https://example.com/first",
        created_at=when,
    )
    first_run = generate(service, post["id"])
    late = add_post_item(
        db,
        post["id"],
        title="Late story",
        url="https://example.com/late",
        created_at=when + timedelta(hours=1),
    )

    def responder(request, call):
        lifecycle.record_review_message(
            post["id"],
            message_id="111",
            channel_id="222",
            actor_type=PostActor.BOT,
        )
        return rank_all()(request, call)

    ai.responder = responder

    with pytest.raises(InvalidPostTransition) as excinfo:
        generate(service, post["id"])

    assert excinfo.value.current_status is PostStatus.REVIEW
    assert excinfo.value.allowed_statuses == frozenset()
    assert (
        repository.get_post(post["id"])["shortlist_run_id"]
        == first_run.run["id"]
    )
    assert len(runs_for(db, post["id"])) == 1
    rows = {row["id"]: row for row in decisions_for(db, post["id"])}
    assert rows[first]["decision"] == "shortlisted"
    assert rows[late]["decision"] == "pending"


def test_review_message_stores_repeats_and_conflicts(postgres_url, settings):
    ai = FakeAIClient(rank_all())
    service, repository, lifecycle, db = build_service(postgres_url, settings, ai)
    post = lifecycle.ensure_collecting_post()
    add_post_item(
        db,
        post["id"],
        title="Story",
        url="https://example.com/story",
        created_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
    )
    generate(service, post["id"])

    recorded, already = lifecycle.record_review_message(
        post["id"],
        message_id="111",
        channel_id="222",
        actor_type=PostActor.BOT,
        actor_id="bot-1",
    )
    assert already is False
    assert recorded["shortlist_message_id"] == "111"
    assert recorded["review_channel_id"] == "222"
    started = datetime.fromisoformat(recorded["review_started_at"])
    deadline = datetime.fromisoformat(recorded["ballot_deadline_at"])
    assert deadline - started == timedelta(hours=48)

    repeated, already = lifecycle.record_review_message(
        post["id"],
        message_id="111",
        channel_id="222",
    )
    assert already is True
    assert repeated["ballot_deadline_at"] == recorded["ballot_deadline_at"]

    with pytest.raises(ReviewMessageConflict) as excinfo:
        lifecycle.record_review_message(
            post["id"],
            message_id="999",
            channel_id="222",
        )
    assert excinfo.value.stored_message_id == "111"
    assert excinfo.value.stored_channel_id == "222"

    with pytest.raises(ReviewMessageConflict):
        lifecycle.record_review_message(
            post["id"],
            message_id="111",
            channel_id="999",
        )

    events = [
        event
        for event in events_for(db, post["id"])
        if event["event"] == "review_posted"
    ]
    assert len(events) == 1
    assert events[0]["metadata"]["message_id"] == "111"
    assert events[0]["metadata"]["channel_id"] == "222"
    assert (
        events[0]["metadata"]["ballot_deadline_at"]
        == recorded["ballot_deadline_at"]
    )
