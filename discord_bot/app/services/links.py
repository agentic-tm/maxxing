from __future__ import annotations

import re
from dataclasses import dataclass
from html import unescape
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup

TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "dclid",
    "gbraid",
    "wbraid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "ref_src",
    "ref_url",
}

URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
ASSET_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".ico",
    ".css",
    ".js",
)


@dataclass
class LinkCandidate:
    index: int
    url: str
    canonical_url: str
    text: str = ""


def _clean_raw_url(raw: str) -> str:
    value = unescape((raw or "").strip())
    if value.startswith("//"):
        value = f"https:{value}"
    if " " in value:
        value = value.split(" ", 1)[0]

    value = value.rstrip(".,;:!?'\"")
    if value.endswith(")") and value.count("(") < value.count(")"):
        value = value[:-1]
    if value.endswith("]") and value.count("[") < value.count("]"):
        value = value[:-1]
    return value


def canonicalize_url(raw: str) -> str | None:
    """Return a normalized http(s) URL, or None if it is not usable."""
    value = _clean_raw_url(raw)
    if not value:
        return None

    try:
        parts = urlsplit(value)
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None

    if scheme not in {"http", "https"} or not host:
        return None

    host = host.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"

    if port and not (
        (scheme == "http" and port == 80)
        or (scheme == "https" and port == 443)
    ):
        netloc = f"{host}:{port}"
    else:
        netloc = host

    path = parts.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    query_pairs = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered.startswith("utm_") or lowered in TRACKING_PARAMS:
            continue
        query_pairs.append((key, value))
    query_pairs.sort()
    query = urlencode(query_pairs, doseq=True)

    return urlunsplit((scheme, netloc, path, query, ""))


def _clean_label(label: str) -> str:
    return re.sub(r"\s+", " ", label or "").strip()[:200]


def _looks_like_asset(url: str) -> bool:
    try:
        path = urlsplit(url).path.lower()
    except ValueError:
        return False
    return path.endswith(ASSET_SUFFIXES)


def extract_link_candidates(
    html: str | None,
    text: str | None,
    *,
    max_links: int = 80,
) -> list[LinkCandidate]:
    """Collect usable links from HTML anchors and plain-text URLs.

    HTML anchors are preferred because they carry human-readable labels.
    """
    entries: list[tuple[str, str, bool]] = []

    if html:
        soup = BeautifulSoup(html, "html.parser")
        for anchor in soup.find_all("a", href=True):
            href = anchor.get("href")
            if href:
                entries.append(
                    (str(href), anchor.get_text(" ", strip=True), True)
                )

    if text:
        for match in URL_RE.finditer(text):
            start = text.rfind("\n", 0, match.start()) + 1
            end = text.find("\n", match.end())
            if end == -1:
                end = len(text)
            context = text[start:end].strip()
            entries.append((match.group(0), context, False))

    ordered: list[tuple[str, str]] = []
    positions: dict[str, int] = {}

    for raw, label, from_html in entries:
        canonical = canonicalize_url(raw)
        if not canonical:
            continue
        if not from_html and _looks_like_asset(canonical):
            continue

        label = _clean_label(label)
        if canonical in positions:
            position = positions[canonical]
            if not ordered[position][1] and label:
                ordered[position] = (canonical, label)
            continue

        positions[canonical] = len(ordered)
        ordered.append((canonical, label))
        if len(ordered) >= max_links:
            break

    return [
        LinkCandidate(
            index=index,
            url=url,
            canonical_url=url,
            text=label,
        )
        for index, (url, label) in enumerate(ordered, start=1)
    ]
