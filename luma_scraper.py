import json
from datetime import datetime
import httpx
from bs4 import BeautifulSoup

CALENDAR_URL = "https://www.luma.com/timijs"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}
