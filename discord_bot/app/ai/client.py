from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from pydantic import ValidationError

from app.ai.prompts import (
    BODY_SYSTEM_PROMPT,
    SHORTLIST_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    build_body_prompt,
    build_shortlist_prompt,
    build_user_prompt,
)
from app.ai.schemas import (
    AIResult,
    BodyDraft,
    BodyRequest,
    BodyResult,
    DigestDraft,
    DigestRequest,
    NewsItemDraft,
    ShortlistDraft,
    ShortlistRankDraft,
    ShortlistRequest,
    ShortlistResult,
)
from app.config import Settings
from app.log_config import log_event
from app.services.links import is_low_value_link

logger = logging.getLogger(__name__)


class AIError(RuntimeError):
    pass


class AIConfigurationError(AIError):
    pass


@dataclass(frozen=True)
class Completion:
    payload: Any
    model: str
    prompt_tokens: int
    completion_tokens: int
    response_format: str


class AIClient(Protocol):
    name: str

    async def summarize(self, request: DigestRequest) -> AIResult: ...

    async def rank_shortlist(self, request: ShortlistRequest) -> ShortlistResult: ...

    async def generate_body_intro(self, request: BodyRequest) -> BodyResult: ...

    async def aclose(self) -> None: ...


class MockAIClient:
    """Deterministic local summarizer and ranker used when AI_MODE=mock."""

    name = "mock"

    async def summarize(self, request: DigestRequest) -> AIResult:
        text = re.sub(r"\s+", " ", request.text).strip()
        overview_text = text[:600] or "No readable text was found."
        overview = f"[mock summary] {overview_text}"

        items: list[NewsItemDraft] = []
        for link in request.links:
            if len(items) >= request.max_items:
                break
            if is_low_value_link(link.url, link.text):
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

    async def rank_shortlist(self, request: ShortlistRequest) -> ShortlistResult:
        items = [
            ShortlistRankDraft(
                index=index,
                score=max(1, 100 - (index - 1)),
                reason="mock ranking",
                duplicate_of=None,
            )
            for index in range(1, len(request.items) + 1)
        ]
        return ShortlistResult(
            draft=ShortlistDraft(items=items),
            model=self.name,
        )

    async def generate_body_intro(self, request: BodyRequest) -> BodyResult:
        titles = [item.title.strip() for item in request.items if item.title]
        if not titles:
            intro = "This week in Timișoara tech."
        elif len(titles) == 1:
            intro = f"This week in Timișoara tech: {titles[0]}."
        else:
            intro = f"This week in Timișoara tech: {', '.join(titles[:3])}."
        return BodyResult(
            draft=BodyDraft(intro=intro[: request.intro_max_chars]),
            model=self.name,
        )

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
        started = time.perf_counter()
        try:
            completion = await self._complete_json(
                operation="digest",
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": build_user_prompt(request)},
                ],
                temperature=0.2,
                schema_name="newsletter_digest",
                schema=DigestDraft.model_json_schema(),
                max_attempts=3,
            )
            try:
                draft = DigestDraft.model_validate(completion.payload)
            except ValidationError as exc:
                raise AIError(
                    f"AI output did not match the schema: {exc}"
                ) from exc
        except Exception as exc:
            self._log_call(
                operation="digest",
                outcome="error",
                started=started,
                batch=request.batch,
                error=exc,
            )
            raise

        self._log_call(
            operation="digest",
            outcome="ok",
            started=started,
            completion=completion,
            batch=request.batch,
        )
        return AIResult(
            draft=draft,
            model=completion.model,
            prompt_tokens=completion.prompt_tokens,
            completion_tokens=completion.completion_tokens,
        )

    async def rank_shortlist(self, request: ShortlistRequest) -> ShortlistResult:
        started = time.perf_counter()
        try:
            completion = await self._complete_json(
                operation="shortlist",
                messages=[
                    {"role": "system", "content": SHORTLIST_SYSTEM_PROMPT},
                    {"role": "user", "content": build_shortlist_prompt(request)},
                ],
                temperature=request.temperature,
                schema_name="weekly_shortlist",
                schema=ShortlistDraft.model_json_schema(),
                max_attempts=request.max_attempts,
            )
            try:
                draft = ShortlistDraft.model_validate(completion.payload)
            except ValidationError as exc:
                raise AIError(
                    f"AI output did not match the schema: {exc}"
                ) from exc
        except Exception as exc:
            self._log_call(
                operation="shortlist",
                outcome="error",
                started=started,
                post_id=request.post_id,
                batch=request.batch,
                error=exc,
            )
            raise

        self._log_call(
            operation="shortlist",
            outcome="ok",
            started=started,
            completion=completion,
            post_id=request.post_id,
            batch=request.batch,
        )
        return ShortlistResult(
            draft=draft,
            model=completion.model,
            prompt_tokens=completion.prompt_tokens,
            completion_tokens=completion.completion_tokens,
        )

    async def generate_body_intro(self, request: BodyRequest) -> BodyResult:
        started = time.perf_counter()
        try:
            completion = await self._complete_json(
                operation="body",
                messages=[
                    {"role": "system", "content": BODY_SYSTEM_PROMPT},
                    {"role": "user", "content": build_body_prompt(request)},
                ],
                temperature=request.temperature,
                schema_name="weekly_body_intro",
                schema=BodyDraft.model_json_schema(),
                max_attempts=request.max_attempts,
            )
            try:
                draft = BodyDraft.model_validate(completion.payload)
            except ValidationError as exc:
                raise AIError(
                    f"AI output did not match the schema: {exc}"
                ) from exc
        except Exception as exc:
            self._log_call(
                operation="body",
                outcome="error",
                started=started,
                post_id=request.post_id,
                error=exc,
            )
            raise

        self._log_call(
            operation="body",
            outcome="ok",
            started=started,
            completion=completion,
            post_id=request.post_id,
        )
        return BodyResult(
            draft=draft,
            model=completion.model,
            prompt_tokens=completion.prompt_tokens,
            completion_tokens=completion.completion_tokens,
        )

    def _log_call(
        self,
        *,
        operation: str,
        outcome: str,
        started: float,
        completion: Completion | None = None,
        post_id: int | None = None,
        batch: int | None = None,
        error: BaseException | None = None,
    ) -> None:
        fields: dict[str, Any] = {
            "operation": operation,
            "model": completion.model if completion else self.model,
            "response_format": (
                completion.response_format if completion else None
            ),
            "outcome": outcome,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            "prompt_tokens": completion.prompt_tokens if completion else 0,
            "completion_tokens": (
                completion.completion_tokens if completion else 0
            ),
        }
        if post_id is not None:
            fields["post_id"] = post_id
        if batch is not None:
            fields["batch"] = batch
        if error is not None:
            fields["error"] = str(error)[:500]
        log_event(
            logger,
            logging.INFO if outcome == "ok" else logging.ERROR,
            "ai_call",
            **fields,
        )

    async def _complete_json(
        self,
        *,
        operation: str,
        messages: list[dict[str, Any]],
        temperature: float,
        schema_name: str,
        schema: dict[str, Any],
        max_attempts: int,
    ) -> Completion:
        base_payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        attempts: list[dict[str, Any]] = [
            {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": True,
                    "schema": schema,
                },
            },
            {"type": "json_object"},
        ]

        response: httpx.Response | None = None
        chosen_format = ""
        last_error = ""
        for response_format in attempts:
            payload = dict(base_payload)
            payload["response_format"] = response_format

            candidate = await self._post_with_retries(
                payload,
                max_attempts=max_attempts,
            )

            if candidate.status_code in {400, 404, 422}:
                rejected = str(response_format.get("type"))
                last_error = (
                    f"HTTP {candidate.status_code}: {candidate.text[:500]}"
                )
                fallback = "json_object" if rejected == "json_schema" else None
                if fallback is not None:
                    message = (
                        "AI endpoint rejected response_format=%s, "
                        "falling back to %s: %s"
                    )
                    args: tuple[Any, ...] = (rejected, fallback, last_error)
                else:
                    message = "AI endpoint rejected response_format=%s: %s"
                    args = (rejected, last_error)
                logger.error(
                    message,
                    *args,
                    extra={
                        "event": "ai_response_format_rejected",
                        "fields": {
                            "operation": operation,
                            "model": self.model,
                            "response_format": rejected,
                            "fallback": fallback,
                            "error": last_error[:500],
                        },
                    },
                )
                continue

            if candidate.status_code >= 400:
                raise AIError(
                    f"AI request failed with HTTP {candidate.status_code}: "
                    f"{candidate.text[:500]}"
                )

            response = candidate
            chosen_format = str(response_format.get("type"))
            break

        if response is None:
            raise AIError(
                f"AI endpoint rejected every response_format: {last_error}"
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise AIError("AI endpoint returned invalid JSON") from exc

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AIError("AI response did not contain a message") from exc

        text = self._content_text(content)
        payload = self._parse_json(text)
        usage = data.get("usage") or {}

        return Completion(
            payload=payload,
            model=str(data.get("model") or self.model),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            response_format=chosen_format,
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

    async def _post_with_retries(
        self,
        payload: dict[str, Any],
        *,
        max_attempts: int = 3,
    ) -> httpx.Response:
        retryable = {429, 500, 502, 503, 504}
        last_error = ""

        for attempt in range(max_attempts):
            try:
                response = await self._client.post(
                    self._chat_url,
                    headers=self._headers(),
                    json=payload,
                )
            except httpx.HTTPError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < max_attempts - 1:
                    await asyncio.sleep(2 * (attempt + 1))
                    continue
                raise AIError(f"AI request failed: {last_error}") from exc

            if response.status_code in retryable and attempt < max_attempts - 1:
                last_error = f"HTTP {response.status_code}: {response.text[:200]}"
                logger.warning(
                    "Transient AI error (attempt %s/%s): %s",
                    attempt + 1,
                    max_attempts,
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
    def _parse_json(text: str) -> Any:
        cleaned = text.strip()
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise AIError(f"AI output was not valid JSON: {exc}") from exc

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
