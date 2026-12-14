from __future__ import annotations

import re
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_address(value: str) -> str:
    """Return a lower-case bare email address from a header-like value."""
    value = (value or "").strip().lower()
    match = re.search(r"<([^<>]+)>", value)
    if match:
        value = match.group(1)
    return value.strip()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = (
        "postgresql://discord_bot:discord_bot@localhost:5432/discord_bot"
    )

    app_version: str = "dev"

    ingest_token: str = "dev-ingest-token"
    bot_token: str = ""
    admin_token: str = ""
    idempotency_ttl_hours: int = Field(default=24, gt=0)
    allowed_senders: str = "*"
    max_email_bytes: int = 25 * 1024 * 1024

    ai_mode: Literal["mock", "live"] = "mock"
    ai_base_url: str = "https://api.openai.com/v1"
    ai_api_key: str = ""
    ai_model: str = ""
    ai_timeout_seconds: float = 60.0
    ai_session_id: str = ""
    ai_user_agent: str = "newsletter-processing/0.1"
    ai_max_input_chars: int = 40_000
    ai_max_chunks: int = 4
    ai_max_items: int = 8

    processing_poll_seconds: float = 1.0
    max_attempts: int = 5
    disable_processor: bool = False

    event_sync_timeout_seconds: float = 15.0
    event_sync_stale_seconds: int = 600

    week_timezone: str = "Europe/Bucharest"
    week_start_day: int = Field(default=0, ge=0, le=6)

    shortlist_candidate_count: int = Field(default=10, ge=1)
    shortlist_batch_size: int = Field(default=50, ge=1)
    shortlist_summary_max_chars: int = Field(default=500, ge=1)
    shortlist_ai_temperature: float = Field(default=0.2, ge=0, le=2)
    shortlist_max_attempts: int = Field(default=3, ge=1)
    shortlist_fallback_enabled: bool = True
    shortlist_max_reason_chars: int = Field(default=200, ge=1)
    ballot_window_hours: int = Field(default=48, ge=1)
    ballot_max_picks: int = Field(default=5, ge=1)
    ballot_min_ballots: int = Field(default=1, ge=1)
    ballot_extension_hours: int = Field(default=24, ge=1)
    ballot_max_extensions: int = Field(default=0, ge=0)

    post_body_tone: str = "casual"
    post_body_intro_max_chars: int = Field(default=600, ge=1)
    post_body_item_max_chars: int = Field(default=700, ge=1)
    post_body_total_max_chars: int = Field(default=5500, ge=1)
    post_body_ai_temperature: float = Field(default=0.4, ge=0, le=2)
    post_body_max_attempts: int = Field(default=3, ge=1)
    post_body_fallback_enabled: bool = True

    log_level: str = "INFO"
    log_format: Literal["text", "json"] = "text"

    @field_validator("week_timezone")
    @classmethod
    def _validate_week_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Unknown timezone: {value}") from exc
        return value

    @model_validator(mode="after")
    def _validate_tokens(self) -> Settings:
        if (
            self.bot_token
            and self.admin_token
            and self.bot_token == self.admin_token
        ):
            raise ValueError(
                "BOT_TOKEN and ADMIN_TOKEN must be different when both are set"
            )
        return self

    @property
    def allowed_senders_set(self) -> set[str]:
        return {
            part.strip().lower()
            for part in re.split(r"[\s,]+", self.allowed_senders)
            if part.strip()
        }

    def is_sender_allowed(self, sender: str) -> bool:
        allowed = self.allowed_senders_set
        if "*" in allowed:
            return True

        address = normalize_address(sender)
        if not address:
            return False
        if address in allowed:
            return True

        domain = address.rsplit("@", 1)[-1]
        return f"@{domain}" in allowed or domain in allowed


@lru_cache
def get_settings() -> Settings:
    return Settings()


def build_settings(**overrides: object) -> Settings:
    """Create settings with explicit overrides, bypassing the cached instance."""
    return Settings(**overrides)
