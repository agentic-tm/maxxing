from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.api.auth import require_token
from app.api.errors import domain_error

router = APIRouter(
    prefix="/emails",
    tags=["emails"],
    dependencies=[Depends(require_token)],
)


@router.get("/{email_id}")
async def get_email(email_id: int, request: Request) -> dict:
    email = request.app.state.db.get_email(email_id)
    if email is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Email not found",
        )
    return email


@router.post("/{email_id}/reprocess", status_code=status.HTTP_202_ACCEPTED)
async def reprocess_email(email_id: int, request: Request) -> dict:
    lifecycle = request.app.state.post_lifecycle
    locked = lifecycle.locked_post_for_email(email_id)
    if locked is not None:
        raise domain_error(
            status.HTTP_409_CONFLICT,
            "invalid_state",
            f"Post {locked['id']} is {locked['status']} and locks this email.",
            {
                "reason": "post_locked",
                "post_id": int(locked["id"]),
                "post_status": locked["status"],
            },
        )

    reset = request.app.state.db.reset_for_reprocess(email_id)
    if not reset:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Email not found",
        )
    request.app.state.processor.wake()
    return {
        "email_id": email_id,
        "status": "queued",
    }
