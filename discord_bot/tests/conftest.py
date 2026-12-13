from __future__ import annotations

import os

import psycopg
import pytest
from fastapi.testclient import TestClient
from testcontainers.community.postgres import PostgresContainer

from app.config import Settings
from app.db import Database
from app.main import create_app


@pytest.fixture(scope="session")
def postgres_url():
    with PostgresContainer(
        "postgres:15-alpine",
        username="discord_bot",
        password="discord_bot",
        dbname="discord_bot",
    ) as postgres:
        url = postgres.get_connection_url().replace(
            "postgresql+psycopg2://",
            "postgresql://",
        )
        Database(url).initialize()
        yield url


@pytest.fixture(autouse=True)
def clean_database(postgres_url):
    os.environ["TEST_DATABASE_URL"] = postgres_url
    with psycopg.connect(postgres_url) as conn, conn:
        conn.execute(
            "TRUNCATE emails, digests, news_items, events, sync_runs, "
            "posts, post_items, post_ballots, post_ballot_items, "
            "post_ballot_events, post_shortlist_runs, post_body_runs, "
            "post_events, idempotency_keys "
            "RESTART IDENTITY CASCADE"
        )
    yield


@pytest.fixture
def settings(postgres_url) -> Settings:
    return Settings(
        database_url=postgres_url,
        app_version="test",
        ingest_token="test-token",
        bot_token="test-bot-token",
        admin_token="test-admin-token",
        idempotency_ttl_hours=24,
        allowed_senders="*",
        ai_mode="mock",
        disable_processor=True,
        processing_poll_seconds=0.01,
        shortlist_candidate_count=10,
        shortlist_batch_size=50,
        shortlist_summary_max_chars=500,
        shortlist_ai_temperature=0.2,
        shortlist_max_attempts=3,
        shortlist_fallback_enabled=True,
        shortlist_max_reason_chars=200,
        ballot_window_hours=48,
        log_level="WARNING",
    )


@pytest.fixture
def app(settings: Settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-admin-token"}


@pytest.fixture
def bot_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-bot-token"}
