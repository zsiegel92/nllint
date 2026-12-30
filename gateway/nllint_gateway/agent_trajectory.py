"""Stored context lookups for one hosted review execution."""

import json
from datetime import datetime
from typing import Annotated, Literal, Sequence

from fastapi import HTTPException
from pydantic import Field, Json, JsonValue, TypeAdapter
from pydantic_ai.messages import (
    ModelMessage,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
)

from .contracts import Strict
from .services import Principal, ReviewServices
from .sql_annotation_singleton import sql

TrajectoryId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
ToolName = Literal["search_code", "read_file"]


class ToolEvent(Strict):
    kind: Literal["call", "return", "retry"]
    tool: ToolName
    call_id: str
    data: JsonValue


class StoredTrajectory(Strict):
    id: TrajectoryId
    run_id: int
    file_path: str
    labeler_name: str
    started_at: datetime
    failed: bool
    langfuse_trace_id: str | None
    events: Json[list[ToolEvent]]


_JSON = TypeAdapter(JsonValue)


def context_events(messages: Sequence[ModelMessage]) -> list[ToolEvent]:
    events: list[ToolEvent] = []
    for message in messages:
        for part in message.parts:
            if not isinstance(part, (ToolCallPart, ToolReturnPart, RetryPromptPart)):
                continue
            tool = part.tool_name
            if tool != "search_code" and tool != "read_file":
                continue
            if isinstance(part, ToolCallPart):
                kind, data = "call", part.args
            elif isinstance(part, RetryPromptPart):
                kind, data = "retry", part.model_response()
            else:
                kind, data = "return", part.content
            events.append(
                ToolEvent(
                    kind=kind,
                    tool=tool,
                    call_id=part.tool_call_id,
                    data=_JSON.validate_python(data),
                )
            )
    return events


async def save_trajectory(
    trajectory_id: str,
    run_id: int,
    labeler_name: str,
    started_at: datetime,
    messages: Sequence[ModelMessage],
    principal: Principal,
    services: ReviewServices,
    *,
    failed: bool,
) -> None:
    events = context_events(messages)
    async with services.db.tenant(principal.user_id) as conn:
        insert_agent_trajectories: sql = """
            INSERT INTO agent_trajectories
                (id,run_id,labeler_name,started_at,failed,langfuse_trace_id,events)
            VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb)
        """
        _ = await conn.execute(
            insert_agent_trajectories,
            trajectory_id,
            run_id,
            labeler_name,
            started_at,
            failed,
            trajectory_id if services.settings.langfuse_tracing_enabled else None,
            json.dumps([event.model_dump(mode="json") for event in events]),
        )


async def read_trajectory(
    trajectory_id: TrajectoryId, principal: Principal, services: ReviewServices
):
    async with services.db.tenant(principal.user_id, readonly=True) as conn:
        row_query: sql = """
            SELECT t.id,t.run_id,f.file_path,t.labeler_name,t.started_at,t.failed,
                   t.langfuse_trace_id,t.events::text
            FROM agent_trajectories t JOIN runs r ON r.id=t.run_id
            JOIN file_rules f ON f.id=r.pair_id
            WHERE t.id=$1
        """
        row = await conn.fetchrow(
            row_query,
            trajectory_id,
        )
    if row is None:
        raise HTTPException(404, "Hosted review trajectory not found")
    trajectory = StoredTrajectory.model_validate(dict(row))
    settings = services.settings
    return {
        **trajectory.model_dump(mode="json", exclude={"langfuse_trace_id"}),
        "langfuse_url": (
            f"{settings.langfuse_base_url.rstrip('/')}/project/{settings.langfuse_project_id}/traces/{trajectory.langfuse_trace_id}"
            if settings.langfuse_project_id and trajectory.langfuse_trace_id
            else None
        ),
    }
