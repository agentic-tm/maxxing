from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.auth import require_token
from app.services.events.service import SyncBusyError, sync_events

router = APIRouter(
    prefix="/events",
    tags=["events"],
    dependencies=[Depends(require_token)],
)


class MarkPostedRequest(BaseModel):
    posted_at: datetime | None = None
    message_id: str | None = Field(default=None, max_length=200)
    channel_id: str | None = Field(default=None, max_length=200)


def _utc_iso(value: datetime | None) -> str:
    if value is None:
        value = datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


@router.post("/sync", response_model=None)
async def sync_event_sources(
    request: Request,
    source: list[str] = Query(default=[]),
):
    settings = request.app.state.settings
    db = request.app.state.db

    try:
        result = await sync_events(
            db,
            settings,
            source_names=set(source) if source else None,
        )
    except SyncBusyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    if result.status == "failed":
        return JSONResponse(status_code=502, content=result.to_dict())
    return result.to_dict()


@router.get("/sync/runs")
async def list_sync_runs(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
) -> dict:
    return {
        "items": request.app.state.db.list_sync_runs(limit=limit),
        "limit": limit,
    }


@router.get("")
async def list_events(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    source: str | None = Query(default=None),
    include_past: bool = Query(default=False),
    unposted: bool = Query(default=False),
) -> dict:
    items, total = request.app.state.db.list_events(
        limit=limit,
        offset=offset,
        source=source,
        include_past=include_past,
        unposted=unposted,
    )
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/{event_id}")
async def get_event(event_id: int, request: Request) -> dict:
    event = request.app.state.db.get_event(event_id)
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event not found",
        )
    return event


@router.post("/{event_id}/posted")
async def mark_event_posted(
    event_id: int,
    request: Request,
    payload: MarkPostedRequest | None = None,
) -> dict:
    event, already_posted = request.app.state.db.mark_event_posted(
        event_id,
        posted_at=_utc_iso(payload.posted_at if payload else None),
        message_id=payload.message_id if payload else None,
        channel_id=payload.channel_id if payload else None,
    )
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event not found",
        )

    return {
        "event_id": event["id"],
        "posted_at": event["posted_at"],
        "posted_message_id": event["posted_message_id"],
        "posted_channel_id": event["posted_channel_id"],
        "already_posted": already_posted,
    }
