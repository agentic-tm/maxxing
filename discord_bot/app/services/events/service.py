from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from datetime import datetime

import httpx

from app.config import Settings
from app.db import Database
from app.services.events.models import Event, Source, SyncError, SyncResult
from app.services.events.normalize import BUCHAREST_TZ, normalize_items
from app.services.events.sources import (
    USER_AGENT,
    fetch_source,
    select_sources,
)

logger = logging.getLogger(__name__)


class SyncBusyError(RuntimeError):
    """Raised when another sync is already running."""


async def _fetch_with_timeout(
    source: Source,
    client: httpx.AsyncClient,
    timeout_seconds: float,
) -> list[dict]:
    return await asyncio.wait_for(
        fetch_source(source, client),
        timeout=timeout_seconds,
    )


async def sync_events(
    db: Database,
    settings: Settings,
    *,
    source_names: Iterable[str] | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> SyncResult:
    sources = select_sources(source_names)
    run_id: int | None = None

    if not dry_run:
        run_id = await asyncio.to_thread(
            db.create_sync_run_if_idle,
            settings.event_sync_stale_seconds,
        )
        if run_id is None:
            raise SyncBusyError("An event sync is already running")

    now = now or datetime.now(BUCHAREST_TZ)
    timeout_seconds = settings.event_sync_timeout_seconds
    errors: list[SyncError] = []
    events_by_id: dict[str, Event] = {}
    sources_ok = 0

    try:
        timeout = httpx.Timeout(timeout_seconds)
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        ) as client:
            results = await asyncio.gather(
                *(
                    _fetch_with_timeout(source, client, timeout_seconds)
                    for source in sources
                ),
                return_exceptions=True,
            )

        for source, result in zip(sources, results):
            if isinstance(result, Exception):
                message = f"{type(result).__name__}: {result}"
                logger.warning(
                    "Event source %s failed: %s", source.name, message
                )
                errors.append(SyncError(source=source.name, error=message))
                continue

            sources_ok += 1
            for event in normalize_items(result, source.name, now=now):
                events_by_id.setdefault(event.luma_id, event)

        sources_failed = len(sources) - sources_ok
        status = (
            "failed"
            if sources_ok == 0
            else ("partial" if errors else "ok")
        )
        events_found = len(events_by_id)

        if dry_run:
            return SyncResult(
                run_id=None,
                status=status,
                sources_ok=sources_ok,
                sources_failed=sources_failed,
                events_found=events_found,
                events_new=0,
                events_updated=0,
                errors=errors,
                dry_run=True,
            )

        events_new, events_updated = await asyncio.to_thread(
            db.upsert_events,
            list(events_by_id.values()),
        )
        await asyncio.to_thread(
            db.finish_sync_run,
            run_id,
            status=status,
            sources_ok=sources_ok,
            sources_failed=sources_failed,
            events_found=events_found,
            events_new=events_new,
            events_updated=events_updated,
            error="; ".join(error.error for error in errors) or None,
        )

        logger.info(
            "Event sync %s: status=%s sources=%s/%s found=%s new=%s updated=%s",
            run_id,
            status,
            sources_ok,
            len(sources),
            events_found,
            events_new,
            events_updated,
        )

        return SyncResult(
            run_id=run_id,
            status=status,
            sources_ok=sources_ok,
            sources_failed=sources_failed,
            events_found=events_found,
            events_new=events_new,
            events_updated=events_updated,
            errors=errors,
        )

    except Exception as exc:
        if run_id is not None:
            await asyncio.to_thread(
                db.finish_sync_run,
                run_id,
                status="failed",
                sources_ok=sources_ok,
                sources_failed=len(sources) - sources_ok,
                events_found=len(events_by_id),
                events_new=0,
                events_updated=0,
                error=f"{type(exc).__name__}: {exc}",
            )
        raise
