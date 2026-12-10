"""Parse the headers and fields the gateway consumes from upstream APIs."""

from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


def parse_retry_after(value: str | None) -> datetime | None:
    """Read a Retry-After header as an absolute deadline."""
    if not value:
        return None
    value = value.strip()
    try:
        if value.isascii() and value.isdecimal():
            return datetime.now(UTC) + timedelta(seconds=min(int(value), 2**31 - 1))
        # The standard HTTP-date format is a subset of the email date format.
        deadline = parsedate_to_datetime(value)
        return (
            deadline.astimezone(UTC)
            if deadline.tzinfo
            else deadline.replace(tzinfo=UTC)
        )
    except (ValueError, OverflowError):
        return None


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
