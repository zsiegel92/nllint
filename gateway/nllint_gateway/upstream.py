"""Fields the gateway consumes from upstream APIs. Providers may add other fields."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class UpstreamResponse(BaseModel):
    model_config = ConfigDict(strict=True)


class GitHubToken(UpstreamResponse):
    access_token: str = Field(min_length=1)


class GitHubUser(UpstreamResponse):
    id: int = Field(gt=0)


class Answer(UpstreamResponse):
    choice: Literal["yes", "no"]
    confidence: float = Field(ge=0, le=1)


class DecisionResponse(UpstreamResponse):
    model: str | None = None
    answers: dict[str, Answer]


class Message(UpstreamResponse):
    content: str


class Choice(UpstreamResponse):
    message: Message


class ChatResponse(UpstreamResponse):
    model: str | None = None
    choices: list[Choice] = Field(min_length=1)
