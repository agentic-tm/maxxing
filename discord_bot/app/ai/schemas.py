from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.services.links import LinkCandidate


class NewsItemDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(min_length=1, max_length=700)
    link_index: int = Field(ge=1)
    tags: list[str] = Field(max_length=5)


class DigestDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overview: str = Field(min_length=1, max_length=2000)
    items: list[NewsItemDraft] = Field(max_length=20)


@dataclass
class DigestRequest:
    subject: str
    text: str
    links: list[LinkCandidate] = field(default_factory=list)
    max_items: int = 8
    batch: int | None = None


@dataclass
class AIResult:
    draft: DigestDraft
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ShortlistRankDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=1)
    score: int = Field(ge=0, le=100)
    reason: str
    duplicate_of: int | None = Field(default=None, ge=1)


class ShortlistDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ShortlistRankDraft]


@dataclass(frozen=True)
class ShortlistItem:
    post_item_id: int
    news_item_id: int
    title: str
    summary: str
    url: str
    canonical_url: str
    tags: list[str]
    source: str
    item_date: datetime


@dataclass(frozen=True)
class ShortlistRequest:
    period_start: date
    period_end: date
    current_date: date
    items: list[ShortlistItem]
    summary_max_chars: int = 500
    max_reason_chars: int = 200
    temperature: float = 0.2
    max_attempts: int = 3
    post_id: int | None = None
    batch: int | None = None


@dataclass
class ShortlistResult:
    draft: ShortlistDraft
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


class BodyDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intro: str = Field(min_length=1, max_length=2000)


@dataclass(frozen=True)
class BodyItem:
    post_item_id: int
    title: str
    summary: str
    url: str
    canonical_url: str
    tags: list[str]
    source: str
    item_date: datetime
    blurb: str | None = None


@dataclass(frozen=True)
class BodyRequest:
    period_start: date
    period_end: date
    tone: str
    items: list[BodyItem]
    intro_max_chars: int = 600
    item_max_chars: int = 700
    temperature: float = 0.4
    max_attempts: int = 3
    post_id: int | None = None


@dataclass
class BodyResult:
    draft: BodyDraft
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
