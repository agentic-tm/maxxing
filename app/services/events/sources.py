from __future__ import annotations

from collections.abc import Iterable

import httpx

from app.services.events.models import Source

USER_AGENT = "newsletter-processing/0.1"

SOURCES: tuple[Source, ...] = (
    Source(
        name="Indie TM",
        kind="calendar",
        url="https://api.luma.com/calendar/get?api_id=cal-haeaB26P8xqWfJy",
    ),
    Source(
        name="ABQ.Institute",
        kind="calendar",
        url="https://api.luma.com/calendar/get?api_id=cal-2Zu5HQQLQxHSjTg",
    ),
    Source(
        name="One More Prompt",
        kind="calendar",
        url="https://api.luma.com/calendar/get?api_id=cal-iJJcazQmRWPAHiS",
    ),
    Source(
        name="tim.js",
        kind="calendar",
        url="https://api.luma.com/calendar/get?api_id=cal-GoD8QYxAkeWv3zb",
    ),
    Source(
        name="Banat IT",
        kind="user_hosted",
        url=(
            "https://api.luma.com/user/profile/events-hosting"
            "?pagination_limit=10"
            "&period=future"
            "&user_api_id=usr-gpxfkOPGBZyW4nS"
        ),
    ),
)


def select_sources(names: Iterable[str] | None = None) -> list[Source]:
    if not names:
        return list(SOURCES)

    wanted = {name.strip().lower() for name in names if name.strip()}
    selected = [source for source in SOURCES if source.name.lower() in wanted]
    known = {source.name.lower() for source in selected}
    unknown = wanted - known
    if unknown:
        raise ValueError(
            "Unknown source(s): " + ", ".join(sorted(unknown))
        )
    return selected


def extract_items(source: Source, data: object) -> list[dict]:
    if not isinstance(data, dict):
        raise ValueError("Luma response was not a JSON object")

    if source.kind == "calendar":
        upcoming = data.get("upcoming") or {}
        if isinstance(upcoming, dict):
            items = upcoming.get("entries")
            if items is not None:
                return items if isinstance(items, list) else []
        items = data.get("entries") or []
        return items if isinstance(items, list) else []

    items = data.get("entries") or []
    return items if isinstance(items, list) else []


async def fetch_source(
    source: Source,
    client: httpx.AsyncClient,
) -> list[dict]:
    response = await client.get(
        source.url,
        headers={"User-Agent": USER_AGENT},
    )
    response.raise_for_status()
    return extract_items(source, response.json())
