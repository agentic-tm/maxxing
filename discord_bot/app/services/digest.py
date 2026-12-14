from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.ai.client import AIClient
from app.ai.schemas import DigestRequest
from app.services.email_parser import ParsedEmail
from app.services.links import LinkCandidate


@dataclass
class DigestResult:
    overview: str
    items: list[dict] = field(default_factory=list)
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0


def split_text(text: str, max_chars: int, max_chunks: int) -> list[str]:
    """Split text into paragraph-aware chunks, capped by max_chunks."""
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    chunks: list[str] = []
    current: list[str] = []
    current_length = 0

    for line in text.splitlines():
        if len(line) > max_chars:
            if current:
                chunks.append("\n".join(current))
                current = []
                current_length = 0
            for start in range(0, len(line), max_chars):
                chunks.append(line[start:start + max_chars])
                if len(chunks) >= max_chunks:
                    return chunks
            continue

        addition = len(line) + (1 if current else 0)
        if current and current_length + addition > max_chars:
            chunks.append("\n".join(current))
            current = []
            current_length = 0
            if len(chunks) >= max_chunks:
                return chunks

        current.append(line)
        current_length += addition

    if current and len(chunks) < max_chunks:
        chunks.append("\n".join(current))
    return chunks


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


NO_NEWS_MARKERS = (
    "no news items",
    "no article text",
    "no actual news",
    "only substack boilerplate",
    "no readable text",
)


class DigestService:
    def __init__(
        self,
        client: AIClient,
        *,
        max_input_chars: int = 40_000,
        max_chunks: int = 4,
        max_items: int = 8,
    ) -> None:
        self.client = client
        self.max_input_chars = max_input_chars
        self.max_chunks = max_chunks
        self.max_items = max_items

    async def summarize(
        self,
        parsed: ParsedEmail,
        links: list[LinkCandidate],
    ) -> DigestResult:
        if not parsed.text.strip():
            return DigestResult(
                overview="No readable text content was found in this email.",
                items=[],
                model=self.client.name,
            )

        chunks = split_text(
            parsed.text,
            self.max_input_chars,
            self.max_chunks,
        )
        if not chunks:
            return DigestResult(
                overview="No readable text content was found in this email.",
                items=[],
                model=self.client.name,
            )

        results = []
        for batch_index, chunk in enumerate(chunks, start=1):
            results.append(
                await self.client.summarize(
                    DigestRequest(
                        subject=parsed.subject,
                        text=chunk,
                        links=links,
                        max_items=self.max_items,
                        batch=batch_index,
                    )
                )
            )

        overview_parts: list[str] = []
        items: list[dict] = []
        seen_urls: set[str] = set()
        prompt_tokens = 0
        completion_tokens = 0
        model = self.client.name

        for result in results:
            prompt_tokens += result.prompt_tokens
            completion_tokens += result.completion_tokens
            model = result.model or model

            overview = _clean(result.draft.overview)
            lowered = overview.lower()
            if overview and not any(marker in lowered for marker in NO_NEWS_MARKERS):
                if overview not in overview_parts:
                    overview_parts.append(overview)

            for draft_item in result.draft.items:
                if len(items) >= self.max_items:
                    break
                if not 1 <= draft_item.link_index <= len(links):
                    continue

                link = links[draft_item.link_index - 1]
                if link.canonical_url in seen_urls:
                    continue

                title = _clean(draft_item.title)[:200]
                summary = _clean(draft_item.summary)[:700]
                if not title or not summary:
                    continue

                tags = [
                    _clean(tag)[:40]
                    for tag in draft_item.tags
                    if _clean(tag)
                ][:5]

                seen_urls.add(link.canonical_url)
                items.append(
                    {
                        "title": title,
                        "summary": summary,
                        "url": link.url,
                        "canonical_url": link.canonical_url,
                        "tags": tags,
                    }
                )

        overview = " ".join(overview_parts).strip()[:2000]
        if not overview:
            overview = "No overview was generated for this email."

        return DigestResult(
            overview=overview,
            items=items,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
