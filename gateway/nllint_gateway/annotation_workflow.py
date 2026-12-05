"""Sample hosted reviews and hand the disputed ranges to a human reviewer."""

import asyncio
from time import monotonic
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import Field

from . import agent_queue, review
from .contracts import ProjectName, Strict
from .services import Principal, ReviewServices, principal_for, services_for
from .trace_search import AcceleratedSearch, TraceSearch

router = APIRouter(prefix="/annotation-batches", tags=["Accelerated annotation"])
WaitSeconds = Annotated[int, Field(ge=0, le=20)]
CandidateLimit = Annotated[int, Field(ge=1, le=50)]


class AnnotationSample(Strict):
    project: ProjectName = Field(description="Exact project name from list_projects.")
    limit: int = Field(
        default=8, ge=1, le=50, description="Maximum number of runs to review."
    )
    labeler_id: int | None = Field(
        default=None, ge=1, description="Defaults to the built-in reviewer."
    )
    below_confidence: float = Field(
        default=1,
        ge=0,
        le=1,
        description="Exclusive cutoff. Use 1 to consider all confidence levels.",
    )
    key_id: int | None = Field(
        default=None,
        ge=1,
        description="Only sample traces submitted with this API key ID.",
    )
    path: str | None = Field(
        default=None,
        max_length=500,
        description="Case-insensitive file path substring.",
    )
    rule: str | None = Field(
        default=None, description="Exact project-relative Markdown rule path."
    )
    idempotency_key: UUID | None = Field(
        default=None,
        description="Supply and reuse this UUID to retry the same submission safely.",
    )


async def sample_candidates(
    body: AnnotationSample, actor: Principal, services: ReviewServices
):
    batch = await agent_queue.create_request(
        agent_queue.AgentRequest(
            labeler_id=body.labeler_id,
            idempotency_key=body.idempotency_key,
            below_confidence=body.below_confidence,
            sample=TraceSearch(
                project=body.project,
                limit=body.limit,
                key_id=body.key_id,
                path=body.path,
                rule=body.rule,
            ),
        ),
        actor,
        services,
    )
    return {
        **batch,
        "human_review_url": review.human_review_url(
            services.settings, request_id=batch["id"]
        ),
    }


async def batch_status(
    request_id: int,
    actor: Principal,
    services: ReviewServices,
    *,
    wait_seconds: WaitSeconds = 0,
    limit: CandidateLimit = 8,
):
    deadline = monotonic() + wait_seconds
    while True:
        batch = await agent_queue.get_request(
            request_id, actor, services, include_items=False
        )
        remaining = deadline - monotonic()
        if batch["done"] or remaining <= 0:
            break
        await asyncio.sleep(min(2, remaining))

    candidates = await review.find_accelerated(
        AcceleratedSearch(reviewer="human", request_id=request_id, limit=limit),
        actor,
        services,
    )
    return {
        "id": request_id,
        "labeler_id": batch["labeler_id"],
        "done": batch["done"],
        "counts": batch["counts"],
        **candidates,
        "human_review_url": review.human_review_url(
            services.settings, request_id=request_id
        ),
    }


@router.post("", status_code=202)
async def submit(body: AnnotationSample, request: Request):
    return await sample_candidates(
        body, principal_for(request), services_for(request.app)
    )


@router.get("/{request_id}")
async def status(
    request_id: int,
    request: Request,
    wait_seconds: Annotated[int, Query(ge=0, le=20)] = 0,
    limit: Annotated[int, Query(ge=1, le=50)] = 8,
):
    return await batch_status(
        request_id,
        principal_for(request),
        services_for(request.app),
        wait_seconds=wait_seconds,
        limit=limit,
    )
