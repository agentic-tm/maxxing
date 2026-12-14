from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.ai.client import build_ai_client
from app.api import digests, emails, events, ingest, posts
from app.config import Settings, get_settings
from app.db import Database
from app.log_config import configure_logging, log_event, request_id_var
from app.services.digest import DigestService
from app.services.idempotency import IdempotencyStore
from app.services.posts import (
    BallotService,
    BodyService,
    PostLifecycle,
    PostRepository,
    ShortlistService,
)
from app.services.processor import Processor

logger = logging.getLogger(__name__)

_REQUEST_ID_MAX_CHARS = 200


def _resolve_request_id(value: str | None) -> str:
    candidate = (value or "").strip()
    if 1 <= len(candidate) <= _REQUEST_ID_MAX_CHARS and candidate.isprintable():
        return candidate
    return uuid.uuid4().hex


def _actor_fields(request: Request) -> dict[str, str]:
    fields: dict[str, str] = {}
    actor_type = getattr(request.state, "actor_type", None)
    actor_id = getattr(request.state, "actor_id", None)
    if actor_type is not None:
        fields["actor_type"] = actor_type
    if actor_id is not None:
        fields["actor_id"] = actor_id
    return fields


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_format)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(settings.database_url)
        db.initialize()
        interrupted = db.requeue_interrupted()
        if interrupted:
            logger.warning("Requeued %s interrupted email(s)", interrupted)

        post_repository = PostRepository(db)
        post_lifecycle = PostLifecycle(post_repository, settings)
        collecting = post_lifecycle.ensure_collecting_post()
        logger.info(
            "Collecting Post id=%s period=%s..%s",
            collecting["id"],
            collecting["period_start"],
            collecting["period_end"],
        )

        client = build_ai_client(settings)
        digest_service = DigestService(
            client,
            max_input_chars=settings.ai_max_input_chars,
            max_chunks=settings.ai_max_chunks,
            max_items=settings.ai_max_items,
        )
        processor = Processor(db, settings, digest_service, post_lifecycle)
        shortlist_service = ShortlistService(
            post_repository,
            post_lifecycle,
            client,
            settings,
        )
        ballot_service = BallotService(post_repository, settings)
        body_service = BodyService(post_repository, settings, client)
        idempotency_store = IdempotencyStore(db)

        app.state.db = db
        app.state.digest_service = digest_service
        app.state.processor = processor
        app.state.ai_client = client
        app.state.post_repository = post_repository
        app.state.post_lifecycle = post_lifecycle
        app.state.shortlist_service = shortlist_service
        app.state.ballot_service = ballot_service
        app.state.body_service = body_service
        app.state.idempotency_store = idempotency_store

        if not settings.disable_processor:
            await processor.start()
        else:
            logger.info("Email processor is disabled by configuration")

        try:
            yield
        finally:
            await processor.stop()
            await client.aclose()

    app = FastAPI(
        title="Discord Bot Backend",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = settings

    @app.middleware("http")
    async def log_request(request: Request, call_next):
        request_id = _resolve_request_id(request.headers.get("x-request-id"))
        request.state.request_id = request_id
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            log_event(
                logger,
                logging.ERROR,
                "http_request",
                method=request.method,
                path=request.url.path,
                status_code=500,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                error=f"{type(exc).__name__}: {exc}",
                exc_info=True,
                **_actor_fields(request),
            )
            raise
        else:
            level = (
                logging.DEBUG
                if request.url.path == "/healthz"
                else logging.INFO
            )
            log_event(
                logger,
                level,
                "http_request",
                method=request.method,
                path=request.url.path,
                status_code=response.status_code,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                **_actor_fields(request),
            )
            response.headers["X-Request-Id"] = request_id
            return response
        finally:
            request_id_var.reset(token)

    @app.get("/")
    async def root() -> dict:
        return {
            "service": "discord-bot-backend",
            "docs": "/docs",
            "health": "/healthz",
        }

    @app.get("/healthz")
    async def healthz(request: Request) -> dict:
        post_repository = request.app.state.post_repository
        active_post = post_repository.get_current_post()
        return {
            "status": "ok",
            "version": request.app.state.settings.app_version,
            "queue": request.app.state.db.count_by_status(),
            "processor_running": request.app.state.processor.running,
            "posts": post_repository.count_by_status(),
            "active_post_id": (
                int(active_post["id"]) if active_post is not None else None
            ),
        }

    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception) -> JSONResponse:
        response = JSONResponse(
            status_code=500,
            content={
                "detail": {
                    "code": "internal_error",
                    "message": "Internal server error",
                    "context": {},
                }
            },
        )
        request_id = getattr(request.state, "request_id", None)
        if request_id:
            response.headers["X-Request-Id"] = request_id
        return response

    app.include_router(ingest.router, prefix="/api/v1")
    app.include_router(digests.router, prefix="/api/v1")
    app.include_router(emails.router, prefix="/api/v1")
    app.include_router(events.router, prefix="/api/v1")
    app.include_router(posts.router, prefix="/api/v1")

    return app


app = create_app()
