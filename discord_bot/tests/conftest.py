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
            "TRUNCATE emails, digests, news_items, events, sync_runs "
            "RESTART IDENTITY CASCADE"
        )
    yield


@pytest.fixture
def settings(postgres_url) -> Settings:
    return Settings(
        database_url=postgres_url,
        app_version="test",
        ingest_token="test-token",
        allowed_senders="*",
        ai_mode="mock",
        disable_processor=True,
        processing_poll_seconds=0.01,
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
