from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.services.events.models import Event

BUCHAREST_TZ = ZoneInfo("Europe/Bucharest")


def parse_date(date_string: str | None) -> datetime | None:
    if not date_string or not isinstance(date_string, str):
        return None
    try:
        parsed = datetime.fromisoformat(date_string.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def clean_date(date_string: str | None) -> str | None:
    parsed = parse_date(date_string)
    if parsed is None:
        return None
    return parsed.astimezone(BUCHAREST_TZ).isoformat()


def is_in_timisoara(event_dict: dict[str, Any]) -> bool:
    location_string = " ".join(
        [
            str(event_dict.get("city") or ""),
            str(event_dict.get("location") or ""),
            str(event_dict.get("address") or ""),
        ]
    ).lower()
    return "timisoara" in location_string or "timișoara" in location_string


def _as_float(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _as_string(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _event_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def extract_event(
    item: dict[str, Any],
    source_name: str,
    *,
    now: datetime | None = None,
) -> Event | None:
    if not isinstance(item, dict):
        return None

    event = item.get("event") or item
    if not isinstance(event, dict):
        return None

    luma_id = _as_string(event.get("api_id"))
    title = _as_string(event.get("name"))
    start = parse_date(event.get("start_at"))
    if not luma_id or not title or start is None:
        return None

    now = now or datetime.now(BUCHAREST_TZ)
    if start <= now:
        return None

    location = event.get("geo_address_info") or {}
    if not isinstance(location, dict):
        location = {}
    coordinates = location.get("place_coordinate") or event.get("coordinate") or {}
    if not isinstance(coordinates, dict):
        coordinates = {}
    localized = (location.get("localized") or {}).get("ro") or {}
    if not isinstance(localized, dict):
        localized = {}

    calendar = item.get("calendar") or {}
    if not isinstance(calendar, dict):
        calendar = {}

    city = _as_string(location.get("city"))
    venue = _as_string(location.get("address"))
    address = (
        _as_string(location.get("full_address"))
        or _as_string(localized.get("full_address"))
    )

    location_fields = {
        "city": city,
        "location": venue,
        "address": address,
    }
    if not is_in_timisoara(location_fields):
        return None

    event_url = _as_string(event.get("url"))
    if event_url and not event_url.startswith("http"):
        event_url = f"https://luma.com/{event_url.lstrip('/')}"

    hosts = item.get("hosts") or event.get("hosts") or []
    if not isinstance(hosts, list):
        hosts = []
    normalized_hosts = [
        {
            "name": host.get("name"),
            "avatar_url": host.get("avatar_url"),
        }
        for host in hosts
        if isinstance(host, dict)
    ]

    start_at = clean_date(event.get("start_at"))
    end_at = clean_date(event.get("end_at"))
    organizer = _as_string(calendar.get("name")) or source_name
    timezone_name = _as_string(event.get("timezone"))
    latitude = _as_float(coordinates.get("latitude"))
    longitude = _as_float(coordinates.get("longitude"))

    content_hash = _event_hash(
        {
            "luma_id": luma_id,
            "title": title,
            "start_at": start_at,
            "end_at": end_at,
            "city": city,
            "location": venue,
            "address": address,
            "latitude": latitude,
            "longitude": longitude,
            "url": event_url,
            "organizer": organizer,
            "source": source_name,
            "timezone": timezone_name,
            "hosts": normalized_hosts,
        }
    )

    return Event(
        luma_id=luma_id,
        title=title,
        start_at=start_at or "",
        end_at=end_at,
        city=city,
        location=venue,
        address=address,
        latitude=latitude,
        longitude=longitude,
        url=event_url,
        organizer=organizer,
        source=source_name,
        timezone=timezone_name,
        hosts=normalized_hosts,
        content_hash=content_hash,
    )


def normalize_items(
    items: list[dict],
    source_name: str,
    *,
    now: datetime | None = None,
) -> list[Event]:
    now = now or datetime.now(BUCHAREST_TZ)
    events: list[Event] = []
    seen: set[str] = set()

    for item in items:
        event = extract_event(item, source_name, now=now)
        if event is None or event.luma_id in seen:
            continue
        seen.add(event.luma_id)
        events.append(event)

    return events
