from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from app.services.posts.models import (
    ALLOWED_TRANSITIONS,
    InvalidPostTransition,
    PostStatus,
    current_week_period,
    next_week_period,
    validate_transition,
    week_start_for,
)

BUCHAREST = "Europe/Bucharest"


def test_week_boundary_uses_local_monday():
    sunday_late = datetime(2026, 12, 6, 21, 30, tzinfo=timezone.utc)
    monday_early = datetime(2026, 12, 6, 23, 30, tzinfo=timezone.utc)

    assert current_week_period(sunday_late, BUCHAREST, 0) == (
        date(2026, 11, 30),
        date(2026, 12, 6),
    )
    assert current_week_period(monday_early, BUCHAREST, 0) == (
        date(2026, 12, 7),
        date(2026, 12, 13),
    )


def test_week_boundary_exactly_at_local_midnight():
    assert current_week_period(
        datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc),
        BUCHAREST,
        0,
    ) == (date(2026, 12, 7), date(2026, 12, 13))


def test_naive_now_is_treated_as_utc():
    assert current_week_period(datetime(2026, 12, 6, 23, 30), BUCHAREST, 0) == (
        date(2026, 12, 7),
        date(2026, 12, 13),
    )


def test_next_week_period_follows_the_source_post():
    assert next_week_period(
        date(2026, 11, 30),
        datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc),
        BUCHAREST,
        0,
    ) == (date(2026, 12, 7), date(2026, 12, 13))


def test_next_week_period_skips_a_stale_source_week():
    assert next_week_period(
        date(2026, 11, 9),
        datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc),
        BUCHAREST,
        0,
    ) == (date(2026, 12, 7), date(2026, 12, 13))


def test_week_start_day_moves_the_boundary():
    assert week_start_for(date(2026, 12, 7), 2) == date(2026, 12, 2)
    assert current_week_period(
        datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc),
        BUCHAREST,
        2,
    ) == (date(2026, 12, 2), date(2026, 12, 8))


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (PostStatus.COLLECTING, PostStatus.REVIEW),
        (PostStatus.COLLECTING, PostStatus.CANCELLED),
        (PostStatus.REVIEW, PostStatus.REVIEW),
        (PostStatus.REVIEW, PostStatus.SELECTED),
        (PostStatus.REVIEW, PostStatus.CANCELLED),
        (PostStatus.SELECTED, PostStatus.READY),
        (PostStatus.SELECTED, PostStatus.CANCELLED),
        (PostStatus.READY, PostStatus.READY),
        (PostStatus.READY, PostStatus.PUBLISHED),
        (PostStatus.READY, PostStatus.CANCELLED),
    ],
)
def test_allowed_transitions(current, target):
    validate_transition(current, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (PostStatus.COLLECTING, PostStatus.COLLECTING),
        (PostStatus.COLLECTING, PostStatus.SELECTED),
        (PostStatus.COLLECTING, PostStatus.PUBLISHED),
        (PostStatus.SELECTED, PostStatus.SELECTED),
        (PostStatus.SELECTED, PostStatus.PUBLISHED),
        (PostStatus.PUBLISHED, PostStatus.PUBLISHED),
        (PostStatus.PUBLISHED, PostStatus.CANCELLED),
        (PostStatus.CANCELLED, PostStatus.CANCELLED),
        (PostStatus.CANCELLED, PostStatus.COLLECTING),
    ],
)
def test_rejected_transitions(current, target):
    with pytest.raises(InvalidPostTransition):
        validate_transition(current, target)


def test_invalid_transition_reports_current_state_and_allowed():
    with pytest.raises(InvalidPostTransition) as excinfo:
        validate_transition(PostStatus.COLLECTING, PostStatus.PUBLISHED)

    error = excinfo.value
    assert error.current_status is PostStatus.COLLECTING
    assert error.allowed_statuses == ALLOWED_TRANSITIONS[PostStatus.COLLECTING]
    assert error.allowed_statuses == frozenset(
        {PostStatus.REVIEW, PostStatus.CANCELLED}
    )
    assert "collecting" in str(error)


def test_terminal_statuses_allow_nothing():
    assert ALLOWED_TRANSITIONS[PostStatus.PUBLISHED] == frozenset()
    assert ALLOWED_TRANSITIONS[PostStatus.CANCELLED] == frozenset()
