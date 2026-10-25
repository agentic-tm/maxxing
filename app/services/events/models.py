from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class Source:
    name: str
    kind: Literal["calendar", "user_hosted"]
    url: str


@dataclass
class Event:
    luma_id: str
    title: str
    start_at: str
    end_at: str | None
    city: str | None
    location: str | None
    address: str | None
    latitude: float | None
    longitude: float | None
    url: str | None
    organizer: str | None
    source: str
    timezone: str | None
    hosts: list[dict[str, Any]]
    content_hash: str


@dataclass
class SyncError:
    source: str
    error: str

    def to_dict(self) -> dict[str, str]:
        return {"source": self.source, "error": self.error}


@dataclass
class SyncResult:
    run_id: int | None
    status: Literal["ok", "partial", "failed"]
    sources_ok: int
    sources_failed: int
    events_found: int
    events_new: int
    events_updated: int
    errors: list[SyncError] = field(default_factory=list)
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "dry_run": self.dry_run,
            "sources": {
                "ok": self.sources_ok,
                "failed": self.sources_failed,
            },
            "events": {
                "found": self.events_found,
                "new": self.events_new,
                "updated": self.events_updated,
            },
            "errors": [error.to_dict() for error in self.errors],
        }
