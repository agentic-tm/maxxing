from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from typing import Any, Protocol

import httpx
from pydantic import ValidationError

from app.ai.prompts import SYSTEM_PROMPT, build_user_prompt
from app.ai.schemas import AIResult, DigestDraft, DigestRequest, NewsItemDraft
from app.config import Settings

logger = logging.getLogger(__name__)

LOW_VALUE_LABELS = (
    "unsubscribe",
    "view in browser",
    "view online",
    "read in app",
    "subscribe",
    "privacy policy",
    "manage preferences",
    "update preferences",
    "sign in",
    "log in",
    "advertise",
    "share",
    "restack",
    "comment",
    "like",
)
LOW_VALUE_URL_PARTS = (
    "unsubscribe",
    "/preferences",
    "/privacy",
    "/login",
    "/signin",
    "/account",
    "action=post-comment",
    "action=share",
    "action=restack",
    "submitlike",
    "inbox=true",
    "redirect=app-store",
    "/redirect/2/",
)


class AIError(RuntimeError):
    pass


class AIConfigurationError(AIError):
    pass


class AIClient(Protocol):
    name: str

    async def summarize(self, request: DigestRequest) -> AIResult: ...

    async def aclose(self) -> None: ...


class MockAIClient:
    """Deterministic local summarizer used when AI_MODE=mock."""

    name = "mock"

    async def summarize(self, request: DigestRequest) -> AIResult:
        text = re.sub(r"\s+", " ", request.text).strip()
        overview_text = text[:600] or "No readable text was found."
        overview = f"[mock summary] {overview_text}"

        items: list[NewsItemDraft] = []
        for link in request.links:
            if len(items) >= request.max_items:
                break
            if self._is_low_value(link.url, link.text):
                continue

            title = link.text.strip() or link.url
            context = self._find_context(request.text, link.url, link.text)
            summary = context or f"Link included in {request.subject or 'this email'}."
            items.append(
                NewsItemDraft(
                    title=title[:200],
                    summary=summary[:700],
                    link_index=link.index,
                    tags=[],
                )
            )

        return AIResult(
            draft=DigestDraft(overview=overview[:2000], items=items),
            model=self.name,
        )

    @staticmethod
    def _is_low_value(url: str, label: str) -> bool:
        lowered_label = (label or "").lower()
        if any(part in lowered_label for part in LOW_VALUE_LABELS):
            return True
        lowered_url = url.lower()
        return any(part in lowered_url for part in LOW_VALUE_URL_PARTS)

    @staticmethod
    def _find_context(text: str, url: str, label: str) -> str | None:
        for line in text.splitlines():
            if url in line or (label and label in line):
                cleaned = re.sub(r"\s+", " ", line).strip()
                if cleaned:
                    return cleaned[:300]
        return None

    async def aclose(self) -> None:
        return None


class LiveAIClient:
    """OpenAI-compatible chat completions client with structured output."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        session_id: str = "",
        user_agent: str = "newsletter-processing/0.1",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.name = model
        self.model = model
        self._api_key = api_key
        self._session_id = session_id
        self._user_agent = user_agent
        self._chat_url = self._build_chat_url(base_url)
        self._client = http_client or httpx.AsyncClient(timeout=timeout_seconds)

    @staticmethod
    def _build_chat_url(base_url: str) -> str:
        base = base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    async def summarize(self, request: DigestRequest) -> AIResult:
        schema = DigestDraft.model_json_schema()
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(request)},
        ]
        base_payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.2,
        }

        response: httpx.Response | None = None
        attempts: list[dict[str, Any] | None] = [
            {
                "type": "json_schema",
                "json_schema": {
                    "name": "newsletter_digest",
                    "strict": True,
                    "schema": schema,
                },
            },
            {"type": "json_object"},
            None,
        ]

        last_error = ""
        for response_format in attempts:
            payload = dict(base_payload)
            if response_format is not None:
                payload["response_format"] = response_format

            candidate = await self._post_with_retries(payload)

            if candidate.status_code in {400, 404, 422}:
                last_error = (
                    f"HTTP {candidate.status_code}: {candidate.text[:500]}"
                )
                logger.warning(
                    "AI endpoint rejected response_format=%s: %s",
                    response_format,
                    last_error,
                )
                continue

            if candidate.status_code >= 400:
                raise AIError(
                    f"AI request failed with HTTP {candidate.status_code}: "
                    f"{candidate.text[:500]}"
                )

            response = candidate
            break

        if response is None:
            raise AIError(f"AI endpoint rejected every output mode: {last_error}")

        try:
            data = response.json()
        except ValueError as exc:
            raise AIError("AI endpoint returned invalid JSON") from exc

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AIError("AI response did not contain a message") from exc

        text = self._content_text(content)
        draft = self._parse_draft(text)
        usage = data.get("usage") or {}

        return AIResult(
            draft=draft,
            model=str(data.get("model") or self.model),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
        )

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "User-Agent": self._user_agent,
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        if self._session_id:
            headers["x-opencode-session"] = self._session_id
        return headers

    async def _post_with_retries(self, payload: dict[str, Any]) -> httpx.Response:
        retryable = {429, 500, 502, 503, 504}
        last_error = ""

        for attempt in range(3):
            try:
                response = await self._client.post(
                    self._chat_url,
                    headers=self._headers(),
                    json=payload,
                )
            except httpx.HTTPError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < 2:
                    await asyncio.sleep(2 * (attempt + 1))
                    continue
                raise AIError(f"AI request failed: {last_error}") from exc

            if response.status_code in retryable and attempt < 2:
                last_error = f"HTTP {response.status_code}: {response.text[:200]}"
                logger.warning(
                    "Transient AI error (attempt %s/3): %s",
                    attempt + 1,
                    last_error,
                )
                await asyncio.sleep(2 * (attempt + 1))
                continue

            return response

        raise AIError(f"AI request failed after retries: {last_error}")

    @staticmethod
    def _content_text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            chunks = []
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    chunks.append(part["text"])
            return "".join(chunks)
        return str(content or "")

    @staticmethod
    def _parse_draft(text: str) -> DigestDraft:
        cleaned = text.strip()
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        try:
            payload = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise AIError(f"AI output was not valid JSON: {exc}") from exc
        try:
            return DigestDraft.model_validate(payload)
        except ValidationError as exc:
            raise AIError(f"AI output did not match the schema: {exc}") from exc

    async def aclose(self) -> None:
        await self._client.aclose()


def build_ai_client(settings: Settings) -> AIClient:
    if settings.ai_mode == "mock":
        return MockAIClient()

    if not settings.ai_model:
        raise AIConfigurationError(
            "AI_MODEL is required when AI_MODE=live"
        )
    if not settings.ai_base_url:
        raise AIConfigurationError(
            "AI_BASE_URL is required when AI_MODE=live"
        )

    session_id = settings.ai_session_id
    if not session_id and "opencode.ai" in settings.ai_base_url.lower():
        # OpenCode Go requires a stable session header for routing affinity.
        session_id = f"newsletter-{uuid.uuid4()}"

    return LiveAIClient(
        base_url=settings.ai_base_url,
        api_key=settings.ai_api_key,
        model=settings.ai_model,
        timeout_seconds=settings.ai_timeout_seconds,
        session_id=session_id,
        user_agent=settings.ai_user_agent,
    )
