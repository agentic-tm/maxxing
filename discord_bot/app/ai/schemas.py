from __future__ import annotations

from dataclasses import dataclass, field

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


@dataclass
class AIResult:
    draft: DigestDraft
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
