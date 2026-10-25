from __future__ import annotations

import base64
import binascii
import hashlib
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.api.auth import require_token
from app.config import normalize_address

router = APIRouter(
    prefix="/ingest",
    tags=["ingest"],
    dependencies=[Depends(require_token)],
)


class IngestEmail(BaseModel):
    message_id: str | None = None
    envelope_from: str
    envelope_to: str
    subject: str | None = None
    received_at: datetime | None = None
    raw_size: int | None = None
    raw_mime_b64: str


class IngestRequest(BaseModel):
    emails: list[IngestEmail] = Field(min_length=1, max_length=50)


def _to_utc_iso(value: datetime | None) -> str:
    if value is None:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


@router.post("/emails", status_code=status.HTTP_202_ACCEPTED)
async def ingest_emails(payload: IngestRequest, request: Request) -> dict:
    settings = request.app.state.settings
    db = request.app.state.db

    decoded: list[tuple[IngestEmail, bytes]] = []
    for item in payload.emails:
        if len(item.raw_mime_b64) > (settings.max_email_bytes * 4 // 3) + 4096:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Email exceeds {settings.max_email_bytes} bytes",
            )
        try:
            raw = base64.b64decode(item.raw_mime_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid base64 email payload: {exc}",
            ) from exc

        if not raw:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email payload is empty",
            )
        if len(raw) > settings.max_email_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Email exceeds {settings.max_email_bytes} bytes",
            )
        if not settings.is_sender_allowed(item.envelope_from):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Sender is not allowlisted: "
                    f"{normalize_address(item.envelope_from)}"
                ),
            )
        decoded.append((item, raw))

    accepted: list[dict] = []
    duplicates: list[dict] = []

    for item, raw in decoded:
        message_id = (item.message_id or "").strip()
        if not message_id:
            message_id = hashlib.sha256(raw).hexdigest()

        email_id, duplicate = db.insert_email(
            message_id=message_id,
            envelope_from=normalize_address(item.envelope_from),
            envelope_to=normalize_address(item.envelope_to),
            subject=item.subject,
            received_at=_to_utc_iso(item.received_at),
            raw_size=len(raw),
            raw_mime=raw,
        )
        entry = {
            "email_id": email_id,
            "message_id": message_id,
        }
        if duplicate:
            entry["duplicate"] = True
            duplicates.append(entry)
        else:
            entry["status"] = "queued"
            accepted.append(entry)

    if accepted:
        request.app.state.processor.wake()

    return {
        "accepted": accepted,
        "duplicates": duplicates,
    }
