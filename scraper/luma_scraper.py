import httpx
from datetime import datetime
from zoneinfo import ZoneInfo


BANAT_IT_URL = (
    "https://api.luma.com/user/profile/events-hosting"
    "?pagination_limit=10"
    "&period=future"
    "&user_api_id=usr-gpxfkOPGBZyW4nS"
)


# TIM_JS_URL = (
#     "https://api.luma.com/user/profile/events-hosting"
#     "?pagination_limit=10"
#     "&period=future"
#     "&user_api_id=usr-0Zzpbna0RrWzpwX"
# )


# INDIE_TM_EVENTS_URL = (
#     "https://api.luma.com/calendar/get-items"
#     "?calendar_api_id=cal-haeaB26P8xqWfJy"
#     "&pagination_limit=20"
#     "&period=future"
# )

# ABQ_EVENTS_URL = (
#     "https://api.luma.com/calendar/get-items"
#     "?calendar_api_id=cal-2Zu5HQQLQxHSjTg"
#     "&pagination_limit=20"
#     "&period=future"
# )



BUCHAREST_TZ = ZoneInfo("Europe/Bucharest")


def fetch_json(url):
    response = httpx.get(
        url,
        follow_redirects=True,
        timeout=15
    )
    response.raise_for_status()
    return response.json()



def parse_date(date_string):
    if not date_string:
        return None

    return datetime.fromisoformat(
        date_string.replace("Z", "+00:00")
    )


def clean_date(date_string):
    date = parse_date(date_string)

    if date is None:
        return None

    return date.astimezone(BUCHAREST_TZ).isoformat()



def extract_event(item, source):
    # Some API responses nest the event under "event".
    # Others may provide event fields directly.
    event = item.get("event") or item

    location = event.get("geo_address_info") or {}
    coordinates = (
        location.get("place_coordinate")
        or event.get("coordinate")
        or {}
    )

    localized = (
        (location.get("localized") or {}).get("ro") or {}
    )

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
        "organizer": calendar.get("name") or source,
        "source": source,
        "timezone": event.get("timezone"),
    }




def normalize_upcoming_events(items, source):
    now = datetime.now(BUCHAREST_TZ)
    upcoming_events = []

    for item in items:
        event_data = item.get("event") or item

        start = parse_date(event_data.get("start_at"))

        if start is None or start <= now:
            continue

        event = extract_event(item, source)
        upcoming_events.append(event)

    return upcoming_events



# def get_tim_js_events():
#     data = fetch_json(TIM_JS_URL)

#     items = data.get("entries", [])

#     print("tim.js entries returned:", len(items))
#     print("tim.js has more events:", data.get("has_more", False))

#     return normalize_upcoming_events(items, "tim.js")


# def get_indie_tm_events():
#     data = fetch_json(INDIE_TM_EVENTS_URL)

#     items = data.get("entries", [])

#     print("Indie TM entries returned:", len(items))
#     print("Indie TM has more events:", data.get("has_more", False))

#     return normalize_upcoming_events(items, "Indie TM")




# def get_abq_events():
#     data = fetch_json(ABQ_EVENTS_URL)

#     items = data.get("entries", [])

#     print("ABQ.Institute entries returned:", len(items))
#     print("ABQ.Institute has more events:", data.get("has_more", False))

#     return normalize_upcoming_events(items, "ABQ.Institute")


def get_banat_it_events():
    data = fetch_json(BANAT_IT_URL)

    items = data.get("entries", [])

    print("Banat IT entries returned:", len(items))
    print("Banat IT has more events:", data.get("has_more", False))

    return normalize_upcoming_events(items, "Banat IT")


banat_it_events = get_banat_it_events()

# tim_js_events = get_tim_js_events()
# indie_tm_events = get_indie_tm_events()
# abq_events = get_abq_events()

# all_events = tim_js_events + indie_tm_events + banat_it_events + abq_events

all_events = banat_it_events

all_events.sort(key=lambda event: event["start"] or "")

print("\nALL UPCOMING EVENTS")
print("===================")

for event in all_events:
    print(event)