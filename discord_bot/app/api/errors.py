from __future__ import annotations

from typing import Any

from fastapi import HTTPException


def domain_error(
    status_code: int,
    code: str,
    message: str,
    context: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> HTTPException:
    detail: dict[str, Any] = {
        "code": code,
        "message": message,
        "context": context or {},
    }
    return HTTPException(status_code=status_code, detail=detail, headers=headers)
