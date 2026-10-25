import httpx
from datetime import datetime
from zoneinfo import ZoneInfo


# --------------------------------------------------
# CONFIGURATION: API URLS
# --------------------------------------------------

INDIE_TM_CALENDAR_URL = "https://api.luma.com/calendar/get?api_id=cal-haeaB26P8xqWfJy"
ABQ_CALENDAR_URL = "https://api.luma.com/calendar/get?api_id=cal-2Zu5HQQLQxHSjTg"
ONE_MORE_PROMPT_URL = "https://api.luma.com/calendar/get?api_id=cal-iJJcazQmRWPAHiS"
TIM_JS_URL = "https://api.luma.com/calendar/get?api_id=cal-GoD8QYxAkeWv3zb"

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
        "end_at": clean_date(event.get("end_at")),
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
        "hosts": [
            {
                "name": host.get("name"),
                "avatar_url": host.get("avatar_url"),
            }
            for host in (item.get("hosts") or [])
        ],
    }

def is_in_timisoara(event_dict):
    loc_string = " ".join([
        str(event_dict.get("city") or ""),
        str(event_dict.get("location") or ""),
        str(event_dict.get("address") or "")
    ]).lower()
    return "timisoara" in loc_string or "timișoara" in loc_string


def normalize_upcoming_events(items, source):
    now = datetime.now(BUCHAREST_TZ)
    upcoming_events = []

    for item in items:
        event_data = item.get("event") or item

        start = parse_date(event_data.get("start_at"))
        if start is None or start <= now:
            continue

        event = extract_event(item, source)
        if not is_in_timisoara(event):
            continue

        upcoming_events.append(event)

    return upcoming_events


def get_indie_tm_events():
    data = fetch_json(INDIE_TM_CALENDAR_URL)

    upcoming = data.get("upcoming") or {}
    items = upcoming.get("entries", [])

    print("Indie TM upcoming entries returned:", len(items))
    print("Indie TM has more events:", upcoming.get("has_more", False))

    return normalize_upcoming_events(items, "Indie TM")


def get_abq_events():
    data = fetch_json(ABQ_CALENDAR_URL)

    upcoming = data.get("upcoming") or {}
    items = upcoming.get("entries", [])

    print("ABQ.Institute upcoming entries returned:", len(items))
    print("ABQ.Institute has more events:", upcoming.get("has_more", False))

    return normalize_upcoming_events(items, "ABQ.Institute")



def get_one_more_prompt_events():
    data = fetch_json(ONE_MORE_PROMPT_URL)

    upcoming = data.get("upcoming") or {}
    items = upcoming.get("entries", [])

    print("One More Prompt upcoming entries returned:", len(items))
    print("One More Prompt has more events:", upcoming.get("has_more", False))

    return normalize_upcoming_events(items, "One More Prompt")


def get_tim_js_events():
    data = fetch_json(TIM_JS_URL)

    upcoming = data.get("upcoming") or {}
    items = upcoming.get("entries", [])

    print("tim.js upcoming entries returned:", len(items))
    print("tim.js has more events:", upcoming.get("has_more", False))

    return normalize_upcoming_events(items, "tim.js")


all_events = get_indie_tm_events() + get_abq_events() + get_one_more_prompt_events() + get_tim_js_events()

all_events.sort(key=lambda event: event["start"] or "")

print("\nALL UPCOMING EVENTS")
print("===================")

for event in all_events:
    print(event)