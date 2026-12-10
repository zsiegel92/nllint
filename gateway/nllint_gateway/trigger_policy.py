"""Stored rule scopes and the canonical precedence of hosted agent triggers."""

from collections.abc import Iterable
from typing import Literal

from asyncpg import Record
from pydantic import Field, TypeAdapter

from .contracts import RulePath, Strict

TriggerKind = Literal["file", "instance"]


class Trigger(Strict):
    kind: TriggerKind
    threshold: float = Field(
        default=0,
        ge=0,
        le=1,
        allow_inf_nan=False,
        description="Match confidence strictly below this value. Zero never matches.",
    )
    all_except: bool = Field(
        default=False,
        description="True excludes the listed rule paths. False includes only those paths.",
    )
    rules: list[RulePath] = Field(default_factory=list[RulePath])

    def applies(self, path: str) -> bool:
        return (path in self.rules) != self.all_except

    def overlaps(self, other: "Trigger") -> bool:
        if self.all_except and other.all_except:
            return True
        included, second = (other, self) if self.all_except else (self, other)
        return any(second.applies(path) for path in included.rules)


class AgentTrigger(Trigger):
    labeler_id: int = Field(ge=1)


STORED_TRIGGERS = TypeAdapter(list[Trigger])


def ordered_triggers(rows: Iterable[Record]) -> list[AgentTrigger]:
    triggers: list[AgentTrigger] = []
    for row in rows:
        for entry in STORED_TRIGGERS.validate_json(row["triggers"]):
            triggers.append(AgentTrigger(labeler_id=row["id"], **entry.model_dump()))
    return sorted(
        triggers,
        key=lambda t: (t.threshold, t.kind, t.labeler_id, t.all_except, t.rules),
    )
