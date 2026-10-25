import httpx
from datetime import datetime
from zoneinfo import ZoneInfo

BUCHAREST_TZ = ZoneInfo("Europe/Bucharest")

# --------------------------------------------------
# SURSE: Calendare & Profiluri de User (Hosted)
# --------------------------------------------------
SOURCES = [
    # Tip 1: Calendare dedicate (/calendar/get)
    {
        "name": "Indie TM",
        "type": "calendar",
        "url": "https://api.luma.com/calendar/get?api_id=cal-haeaB26P8xqWfJy",
    },
    {
        "name": "ABQ.Institute",
        "type": "calendar",
        "url": "https://api.luma.com/calendar/get?api_id=cal-2Zu5HQQLQxHSjTg",
    },
    {
        "name": "One More Prompt",
        "type": "calendar",
        "url": "https://api.luma.com/calendar/get?api_id=cal-iJJcazQmRWPAHiS",
    },
    {
        "name": "tim.js",
        "type": "calendar",
        "url": "https://api.luma.com/calendar/get?api_id=cal-GoD8QYxAkeWv3zb",
    },
    # Tip 2: Profiluri de User (/user/profile/events-hosting)
    {
        "name": "Banat IT",
        "type": "user_hosted",
        "url": (
            "https://api.luma.com/user/profile/events-hosting"
            "?pagination_limit=10"
            "&period=future"
            "&user_api_id=usr-gpxfkOPGBZyW4nS"
        ),
    },
]


def fetch_json(url: str):
    response = httpx.get(url, follow_redirects=True, timeout=15)
    response.raise_for_status()
    return response.json()


def parse_date(date_string: str):
    if not date_string:
        return None
    return datetime.fromisoformat(date_string.replace("Z", "+00:00"))


def clean_date(date_string: str):
    date = parse_date(date_string)
    if date is None:
        return None
    return date.astimezone(BUCHAREST_TZ).isoformat()


def is_in_timisoara(event_dict: dict) -> bool:
    loc_string = " ".join([
        str(event_dict.get("city") or ""),
        str(event_dict.get("location") or ""),
        str(event_dict.get("address") or "")
    ]).lower()
    return "timisoara" in loc_string or "timișoara" in loc_string


def extract_event(item: dict, source_name: str) -> dict:
    event = item.get("event") or item
    location = event.get("geo_address_info") or {}
    coordinates = (
        location.get("place_coordinate")
        or event.get("coordinate")
        or {}
    )
    localized = (location.get("localized") or {}).get("ro") or {}
    calendar = item.get("calendar") or {}

    event_url = event.get("url")
    if event_url and not event_url.startswith("http"):
        event_url = f"https://luma.com/{event_url}"

    return {
        "id": event.get("api_id"),
        "title": event.get("name"),
        "start": clean_date(event.get("start_at")),
        "end": clean_date(event.get("end_at")),
        "city": location.get("city"),
        "location": location.get("address"),
        "address": (
            location.get("full_address")
            or localized.get("full_address")
        ),
        "latitude": coordinates.get("latitude"),
        "longitude": coordinates.get("longitude"),
        "url": event_url,
        "organizer": calendar.get("name") or source_name,
        "source": source_name,
        "timezone": event.get("timezone"),
        "hosts": [
            {
                "name": host.get("name"),
                "avatar_url": host.get("avatar_url"),
            }
            for host in (item.get("hosts") or [])
        ],
    }


def fetch_source_events(source: dict):
    try:
        data = fetch_json(source["url"])
    except Exception as e:
        print(f"[{source['name']}] Eroare la descarcare: {e}")
        return []

    # Format 1: Calendar response (data['upcoming']['entries'])
    # Format 2: User hosted response (data['entries'])
    if source["type"] == "calendar":
        upcoming = data.get("upcoming") or {}
        items = upcoming.get("entries", [])
    else:
        items = data.get("entries", [])

    print(f"[{source['name']}] Intrari preluate: {len(items)}")

    now = datetime.now(BUCHAREST_TZ)
    upcoming_events = []

    for item in items:
        event_data = item.get("event") or item
        start = parse_date(event_data.get("start_at"))

        if start is None or start <= now:
            continue

        event = extract_event(item, source["name"])

        # Filtrare doar evenimente din Timisoara
        if not is_in_timisoara(event):
            continue

        upcoming_events.append(event)

    return upcoming_events


def format_discord_card(event: dict) -> str:
    start_dt = datetime.fromisoformat(event["start"])
    readable_date = start_dt.strftime("%d %B %Y, %H:%M")
    venue = event["address"] or event["location"] or "Timișoara"

    return (
        f"📅 **{event['title']}**\n"
        f"🗓️ **Când:** {readable_date}\n"
        f"📍 **Unde:** {venue}\n"
        f"👥 **Organizator:** {event['organizer']}\n"
        f"🔗 **RSVP:** {event['url']}\n"
    )


if __name__ == "__main__":
    print("Fetching upcoming tech meetups in Timișoara...\n")

    all_events = []
    seen_ids = set()

    for src in SOURCES:
        events = fetch_source_events(src)
        for ev in events:
            # Deduplicare (in caz ca un meetup este pe 2 liste)
            if ev["id"] and ev["id"] in seen_ids:
                continue
            seen_ids.add(ev["id"])
            all_events.append(ev)

    all_events.sort(key=lambda x: x["start"] or "")

    print("\n" + "=" * 50)
    print("EVENIMENTE VIITOARE (GATA DE DISCORD)")
    print("=" * 50 + "\n")

    if not all_events:
        print("Nu exista evenimente viitoare anuntate momentan.")
    else:
        for idx, ev in enumerate(all_events, start=1):
            print(f"--- #{idx} ---")
            print(format_discord_card(ev))