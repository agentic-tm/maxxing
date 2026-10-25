from __future__ import annotations

import secrets

from fastapi import Header, HTTPException, Request


def require_token(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    expected = request.app.state.settings.ingest_token
    if not expected:
        raise HTTPException(
            status_code=500,
            detail="INGEST_TOKEN is not configured",
        )

    scheme, _, token = (authorization or "").partition(" ")
    if (
        scheme.lower() != "bearer"
        or not token
        or not secrets.compare_digest(token, expected)
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
