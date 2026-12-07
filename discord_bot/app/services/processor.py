from __future__ import annotations

import asyncio
import logging

from app.config import Settings
from app.db import Database
from app.services.digest import DigestService
from app.services.email_parser import parse_email
from app.services.links import extract_link_candidates
from app.services.posts import PostLifecycle

logger = logging.getLogger(__name__)


class Processor:
    """Single-process, DB-backed email processor.

    One worker at a time keeps AI rate limits predictable. Emails are claimed
    atomically and retried with backoff after failures.
    """

    def __init__(
        self,
        db: Database,
        settings: Settings,
        digest_service: DigestService,
        post_lifecycle: PostLifecycle,
    ) -> None:
        self.db = db
        self.settings = settings
        self.digest_service = digest_service
        self.post_lifecycle = post_lifecycle
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="email-processor")
        logger.info("Email processor started")

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._task is not None:
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("Email processor stopped")

    def wake(self) -> None:
        self._wake.set()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                worked = await self.process_next()
            except Exception:  # noqa: BLE001 - keep the processor alive
                logger.exception("Unexpected processor error")
                worked = False

            if worked:
                continue

            try:
                await asyncio.wait_for(
                    self._wake.wait(),
                    timeout=self.settings.processing_poll_seconds,
                )
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def process_next(self) -> bool:
        row = await asyncio.to_thread(
            self.db.claim_next_email,
            self.settings.max_attempts,
        )
        if row is None:
            return False

        await self._process_email(row)
        return True

    async def process_until_idle(self, max_jobs: int = 1000) -> int:
        processed = 0
        while processed < max_jobs:
            if not await self.process_next():
                break
            processed += 1
        return processed

    async def _process_email(self, row: dict) -> int | None:
        email_id = int(row["id"])
        logger.info(
            "Processing email id=%s message_id=%s",
            email_id,
            row["message_id"],
        )

        try:
            raw = bytes(row["raw_mime"])
            parsed = await asyncio.to_thread(
                parse_email,
                raw,
                row.get("subject") or "",
            )
            links = await asyncio.to_thread(
                extract_link_candidates,
                parsed.html,
                parsed.text,
            )
            await asyncio.to_thread(
                self.db.save_parsed_content,
                email_id,
                parsed.text,
                parsed.html,
            )

            result = await self.digest_service.summarize(parsed, links)
            digest_id = await asyncio.to_thread(
                self.db.save_digest,
                email_id=email_id,
                overview=result.overview,
                model=result.model,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                items=result.items,
            )
            await asyncio.to_thread(self.post_lifecycle.attach_digest, digest_id)
            await asyncio.to_thread(self.db.mark_processed, email_id)

            logger.info(
                "Processed email id=%s digest_id=%s items=%s links=%s",
                email_id,
                digest_id,
                len(result.items),
                len(links),
            )
            return digest_id

        except Exception as exc:  # noqa: BLE001 - failures are stored per email
            message = f"{type(exc).__name__}: {exc}"
            logger.exception("Failed to process email id=%s", email_id)
            await asyncio.to_thread(
                self.db.mark_failed,
                email_id,
                message,
                self.settings.max_attempts,
            )
            return None
