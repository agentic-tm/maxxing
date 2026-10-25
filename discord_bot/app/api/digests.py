from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.api.auth import require_token

router = APIRouter(
    prefix="/digests",
    tags=["digests"],
    dependencies=[Depends(require_token)],
)


@router.get("")
async def list_digests(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict:
    items = request.app.state.db.list_digests(limit=limit, offset=offset)
    return {
        "items": items,
        "limit": limit,
        "offset": offset,
    }


@router.get("/{digest_id}")
async def get_digest(digest_id: int, request: Request) -> dict:
    digest = request.app.state.db.get_digest(digest_id)
    if digest is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Digest not found",
        )
    return digest
