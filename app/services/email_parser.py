from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser

from bs4 import BeautifulSoup


class EmailParseError(ValueError):
    pass


@dataclass
class ParsedEmail:
    subject: str
    text: str
    html: str | None
    original_from: str | None
    original_to: str | None


FORWARD_MARKER_RE = re.compile(
    r"^\s*-{2,}\s*Forwarded message\s*-{2,}\s*$",
    re.IGNORECASE | re.MULTILINE,
)
FORWARD_HEADER_RE = re.compile(
    r"^(From|To|Cc|Bcc|Date|Sent|Subject|Reply-To):",
    re.IGNORECASE,
)


def _part_content(message, preference: str) -> str | None:
    try:
        part = message.get_body(preferencelist=(preference,))
    except (KeyError, ValueError, AttributeError):
        part = None

    if part is None:
        if message.get_content_maintype() != "text":
            return None
        content_type = message.get_content_subtype()
        if content_type != preference:
            return None
        part = message

    try:
        content = part.get_content()
    except Exception:
        payload = part.get_payload(decode=True)
        if payload is None:
            return None
        charset = part.get_content_charset() or "utf-8"
        content = payload.decode(charset, errors="replace")

    return content if isinstance(content, str) else None


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for element in soup(["script", "style", "head", "noscript", "title"]):
        element.decompose()
    return soup.get_text("\n")


def strip_forwarded_headers(text: str) -> str:
    match = FORWARD_MARKER_RE.search(text)
    if match is None:
        return text

    rest = text[match.end():].lstrip("\r\n")
    lines = rest.splitlines()
    if not lines or not FORWARD_HEADER_RE.match(lines[0]):
        return rest

    # The forwarded block starts with headers. Consume the whole block up to
    # the first blank line, including folded header lines that Gmail does not
    # indent (for example a wrapped Subject line).
    index = 0
    while index < len(lines) and lines[index].strip():
        index += 1
    while index < len(lines) and not lines[index].strip():
        index += 1

    return "\n".join(lines[index:])


def clean_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFKC", text)
    text = "".join(
        char
        for char in text
        if char in {"\n", "\t"}
        or unicodedata.category(char) not in {"Cc", "Cf", "Zl", "Zp"}
    )

    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(
        line for line in lines if line and any(char.isalnum() for char in line)
    ).strip()


def parse_email(raw: bytes, subject_hint: str = "") -> ParsedEmail:
    if not raw:
        raise EmailParseError("Empty email payload")

    try:
        message = BytesParser(policy=policy.default).parsebytes(raw)
    except Exception as exc:  # noqa: BLE001 - malformed mail should be reported
        raise EmailParseError(f"Could not parse MIME message: {exc}") from exc

    subject = str(message.get("subject") or subject_hint or "").strip()
    original_from = message.get("from")
    original_to = message.get("to")

    plain = _part_content(message, "plain")
    html = _part_content(message, "html")
    html_text = html_to_text(html) if html else None

    chosen = plain if plain and plain.strip() else html_text
    if not chosen or not chosen.strip():
        raise EmailParseError("No readable text content found in email")

    text = clean_text(strip_forwarded_headers(chosen))
    if not text and html_text and html_text != chosen:
        text = clean_text(strip_forwarded_headers(html_text))
    if not text:
        raise EmailParseError("No readable text content found in email")

    return ParsedEmail(
        subject=subject,
        text=text,
        html=html,
        original_from=str(original_from) if original_from else None,
        original_to=str(original_to) if original_to else None,
    )
