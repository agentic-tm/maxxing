from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.api.auth import AuthContext, require_admin_token, require_bot_token


def build_app(settings) -> FastAPI:
    app = FastAPI()
    app.state.settings = settings

    @app.get("/bot")
    def bot_route(ctx: AuthContext = Depends(require_bot_token)) -> dict:
        return {
            "actor_type": ctx.actor_type.value,
            "actor_id": ctx.actor_id,
            "interaction_id": ctx.interaction_id,
        }

    @app.get("/admin")
    def admin_route(ctx: AuthContext = Depends(require_admin_token)) -> dict:
        return {
            "actor_type": ctx.actor_type.value,
            "actor_id": ctx.actor_id,
            "interaction_id": ctx.interaction_id,
        }

    return app


def test_admin_token_works_on_bot_and_admin_routes(settings):
    with TestClient(build_app(settings)) as client:
        headers = {"Authorization": "Bearer test-admin-token"}
        bot = client.get("/bot", headers=headers)
        admin = client.get("/admin", headers=headers)

    assert bot.status_code == 200
    assert bot.json()["actor_type"] == "admin"
    assert admin.status_code == 200
    assert admin.json() == {
        "actor_type": "admin",
        "actor_id": None,
        "interaction_id": None,
    }


def test_bot_token_is_rejected_on_admin_route(settings):
    with TestClient(build_app(settings)) as client:
        headers = {"Authorization": "Bearer test-bot-token"}
        bot = client.get("/bot", headers=headers)
        admin = client.get("/admin", headers=headers)

    assert bot.status_code == 200
    assert bot.json()["actor_type"] == "bot"
    assert admin.status_code == 401
    assert admin.json()["detail"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer wrong-token"}],
)
def test_missing_or_wrong_token_returns_401(settings, headers):
    with TestClient(build_app(settings)) as client:
        for path in ("/bot", "/admin"):
            response = client.get(path, headers=headers)
            assert response.status_code == 401
            assert response.headers["www-authenticate"] == "Bearer"
            assert response.json()["detail"]["code"] == "unauthorized"


def test_empty_bot_token_is_server_misconfigured(settings):
    app = build_app(settings.model_copy(update={"bot_token": ""}))
    with TestClient(app) as client:
        response = client.get(
            "/bot",
            headers={"Authorization": "Bearer anything"},
        )

    detail = response.json()["detail"]
    assert response.status_code == 500
    assert detail["code"] == "server_misconfigured"
    assert detail["context"] == {"variable": "BOT_TOKEN"}


def test_empty_admin_token_is_server_misconfigured(settings):
    app = build_app(settings.model_copy(update={"admin_token": ""}))
    with TestClient(app) as client:
        response = client.get(
            "/admin",
            headers={"Authorization": "Bearer anything"},
        )

    detail = response.json()["detail"]
    assert response.status_code == 500
    assert detail["code"] == "server_misconfigured"
    assert detail["context"] == {"variable": "ADMIN_TOKEN"}


def test_admin_actor_and_interaction_headers_reach_context(settings):
    with TestClient(build_app(settings)) as client:
        response = client.get(
            "/admin",
            headers={
                "Authorization": "Bearer test-admin-token",
                "X-Actor-Id": "123456789012345678",
                "X-Interaction-Id": "1180000000000000000",
            },
        )

    assert response.json() == {
        "actor_type": "admin",
        "actor_id": "123456789012345678",
        "interaction_id": "1180000000000000000",
    }


def test_actor_and_interaction_headers_reach_context(settings):
    with TestClient(build_app(settings)) as client:
        response = client.get(
            "/bot",
            headers={
                "Authorization": "Bearer test-bot-token",
                "X-Actor-Id": "123456789012345678",
                "X-Interaction-Id": "1180000000000000000",
            },
        )

    assert response.json() == {
        "actor_type": "bot",
        "actor_id": "123456789012345678",
        "interaction_id": "1180000000000000000",
    }
