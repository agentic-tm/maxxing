from __future__ import annotations

from pathlib import Path

from app.services.email_parser import parse_email
from app.services.links import canonicalize_url, extract_link_candidates

ROOT = Path(__file__).resolve().parents[1]


def test_parse_plain_email():
    raw = (
        b"From: newsletter@example.com\n"
        b"To: news@local.test\n"
        b"Subject: Hello\n"
        b"Message-ID: <plain@example.com>\n"
        b"Content-Type: text/plain; charset=UTF-8\n"
        b"\n"
        b"First line.\nSecond line.\n"
    )
    parsed = parse_email(raw)
    assert parsed.subject == "Hello"
    assert parsed.text == "First line.\nSecond line."


def test_parse_forwarded_newsletter_strips_forward_headers():
    raw = (ROOT / "newsletter-worker" / "newsletter.eml").read_bytes()
    parsed = parse_email(raw)

    assert "Forwarded message" not in parsed.text
    assert not parsed.text.startswith("Frontier Model")
    assert "To: <tudoralex2005@gmail.com>" not in parsed.text
    assert len(parsed.text) > 1000
    assert parsed.html


def test_extract_links_from_forwarded_newsletter():
    raw = (ROOT / "newsletter-worker" / "newsletter.eml").read_bytes()
    parsed = parse_email(raw)
    links = extract_link_candidates(parsed.html, parsed.text)

    assert links
    assert 80 < len(links) <= 500
    assert all(link.url.startswith(("http://", "https://")) for link in links)
    assert [link.index for link in links] == list(range(1, len(links) + 1))


def test_extract_links_filters_low_value_links():
    html = """
    <p>
      <a href="https://example.com/story">Read the story</a>
      <a href="https://example.com/unsubscribe">Unsubscribe</a>
      <a href="https://example.com/post?action=share">Share</a>
      <a href="https://substack.com/app-link/post?post_id=1">post</a>
      <a href="https://x.com/someone">@someone</a>
    </p>
    """
    links = extract_link_candidates(html, "")

    assert [link.url for link in links] == ["https://example.com/story"]


def test_canonicalize_url_removes_tracking_and_fragment():
    canonical = canonicalize_url(
        "HTTPS://Example.COM/story/?utm_source=newsletter&b=2&a=1#section"
    )
    assert canonical == "https://example.com/story?a=1&b=2"


def test_extract_links_deduplicates_html_and_text():
    html = '<p><a href="https://example.com/news?utm_source=x">Read more</a></p>'
    text = "Read more https://example.com/news?utm_source=x"
    links = extract_link_candidates(html, text)

    assert len(links) == 1
    assert links[0].url == "https://example.com/news"
    assert links[0].text == "Read more"


def test_canonicalize_rejects_non_http_urls():
    assert canonicalize_url("mailto:test@example.com") is None
    assert canonicalize_url("javascript:alert(1)") is None
