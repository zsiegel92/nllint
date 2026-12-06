"""Durable, tenant-scoped hosted agent requests shared by every review client."""

import json
import logging
from collections.abc import Sequence
from hashlib import sha256
from typing import Annotated, TypedDict
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, JsonValue, model_validator

from . import agentic, alignment
from .auth import Principal
from .contracts import Strict
from .db import Connection, claim_worker_slot, notify_work
from .services import PrincipalOrigin, ReviewServices, principal_for, services_for
from .trace_search import PIPELINE_DIFFERENCE, TraceSearch, sample_runs

router = APIRouter()
LOG = logging.getLogger(__name__)
MAX_RUNS = 250


class AgentRequest(Strict):
    labeler_id: int | None = Field(
        default=None, ge=1, description="Defaults to the built-in reviewer."
    )
    idempotency_key: UUID | None = Field(
        default=None,
        description="Reuse this UUID with the same request after a timeout.",
    )
    run_ids: list[Annotated[int, Field(ge=1, le=2**63 - 1)]] = Field(
        default_factory=list[int], max_length=MAX_RUNS
    )
    sample: TraceSearch | None = None
    sample_trace_ids: list[str] = Field(
        default_factory=list,
        max_length=100,
        description="Limit sampling to these traces.",
    )
    sample_priority_trace_ids: list[str] = Field(
        default_factory=list,
        max_length=100,
        description="Sample eligible runs from these traces before other matches.",
    )
    sample_all_on_page: bool = Field(
        default=False, description="Sample every eligible run in sample_trace_ids."
    )
    below_confidence: float = Field(
        default=0.65,
        ge=0,
        le=1,
        description="Sample below this confidence. Use 1 for all confidence levels.",
    )

    @model_validator(mode="after")
    def target(self):
        if bool(self.run_ids) == (self.sample is not None):
            raise ValueError("Supply run_ids or a sample query")
        if self.sample_trace_ids and self.sample is None:
            raise ValueError("sample_trace_ids requires a sample query")
        if self.sample_priority_trace_ids and self.sample is None:
            raise ValueError("sample_priority_trace_ids requires a sample query")
        if self.sample_all_on_page and not self.sample_trace_ids:
            raise ValueError("sample_all_on_page requires sample_trace_ids")
        return self


class EnqueuedRequest(TypedDict):
    id: int
    labeler_id: int
    run_ids: list[int]
    total: int


async def create_request(
    body: AgentRequest, actor: Principal, services: ReviewServices
) -> EnqueuedRequest:
    async with services.db.tenant(actor.user_id) as conn:
        # Serialize sample selection for this labeler against other requests.
        labeler = await agentic.get_labeler(conn, body.labeler_id, for_update=True)
        fingerprint = None
        if body.idempotency_key is not None:
            spec = body.model_dump(mode="json", exclude={"idempotency_key"})
            spec["labeler_id"] = labeler.id
            fingerprint = sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
            previous = await conn.fetchrow(
                """SELECT j.id,j.request_fingerprint,ARRAY(
                        SELECT i.run_id FROM agent_request_items i
                        WHERE i.request_id=j.id ORDER BY i.position
                    ) AS run_ids
                    FROM agent_requests j WHERE j.labeler_id=$1 AND j.idempotency_key=$2""",
                labeler.id,
                body.idempotency_key,
            )
            if previous is not None:
                if previous["request_fingerprint"] != fingerprint:
                    raise HTTPException(
                        409, "Idempotency key already used for a different request"
                    )
                return {
                    "id": previous["id"],
                    "labeler_id": labeler.id,
                    "run_ids": previous["run_ids"],
                    "total": len(previous["run_ids"]),
                }
        if body.sample is not None:
            ids = await sample_runs(
                conn,
                body.sample,
                labeler_id=labeler.id,
                below=body.below_confidence,
                trace_ids=body.sample_trace_ids,
                priority_trace_ids=body.sample_priority_trace_ids,
                all_on_page=body.sample_all_on_page,
                harness_version=agentic.HARNESS_VERSION,
            )
        else:
            ids = list(dict.fromkeys(body.run_ids))
            found = await conn.fetchval(
                "SELECT count(*) FROM runs WHERE id=ANY($1::bigint[])", ids
            )
            if found != len(ids):
                raise HTTPException(404, "One or more runs were not found")
        return await enqueue(
            conn,
            labeler.model_copy(update={"harness_version": agentic.HARNESS_VERSION}),
            actor,
            ids,
            idempotency_key=body.idempotency_key,
            request_fingerprint=fingerprint,
        )


async def enqueue(
    conn: Connection,
    labeler: agentic.LabelerSnapshot,
    actor: Principal,
    ids: Sequence[int | None],
    *,
    reviewer_prompt_job: alignment.ReviewerPromptJob | None = None,
    reviewer_evaluation_json: str | None = None,
    idempotency_key: UUID | None = None,
    request_fingerprint: str | None = None,
) -> EnqueuedRequest:
    request_id = await conn.fetchval(
        """
        INSERT INTO agent_requests(
            labeler_id,labeler,origin,key_id,optimization,idempotency_key,request_fingerprint,reviewer_evaluation
        ) VALUES ($1,$2::jsonb,$3,$4,$5::jsonb,$6,$7,$8::jsonb) RETURNING id
        """,
        labeler.id,
        labeler.model_dump_json(),
        actor.origin,
        actor.key_id,
        reviewer_prompt_job.model_dump_json()
        if reviewer_prompt_job is not None
        else None,
        idempotency_key,
        request_fingerprint,
        reviewer_evaluation_json,
    )
    await conn.executemany(
        "INSERT INTO agent_request_items(request_id,position,run_id) VALUES ($1,$2,$3)",
        [(request_id, position, run_id) for position, run_id in enumerate(ids)],
    )
    if ids:
        await notify_work(conn, "agent", [(request_id, i) for i in range(len(ids))])
    return {
        "id": request_id,
        "labeler_id": labeler.id,
        "run_ids": [run_id for run_id in ids if run_id is not None],
        "total": len(ids),
    }


async def get_request(
    request_id: int,
    actor: Principal,
    services: ReviewServices,
    *,
    disagreements_only: bool = False,
    cancel: bool = False,
    include_items: bool = True,
):
    async with services.db.tenant(actor.user_id, readonly=not cancel) as conn:
        request = await conn.fetchrow(
            "SELECT id,labeler_id,created_at,optimization IS NOT NULL AS optimization FROM agent_requests WHERE id=$1",
            request_id,
        )
        if request is None:
            raise HTTPException(404, "Agent request not found")
        if cancel:
            await conn.execute(
                """
                UPDATE agent_request_items SET status='cancelled'
                WHERE request_id=$1 AND position IN (
                    SELECT position FROM agent_request_items
                    WHERE request_id=$1 AND status='pending' FOR UPDATE SKIP LOCKED
                )
                """,
                request_id,
            )
        rows = await conn.fetch(
            """SELECT i.run_id,i.status,CASE WHEN $3 THEN i.result::text END AS result,
                      r.batch_id AS trace_id,f.file_path,tr.rule_id,q.confidence AS file_confidence
            FROM agent_request_items i
            LEFT JOIN runs r ON $3 AND r.id=i.run_id
            LEFT JOIN file_rules f ON f.id=r.pair_id
            LEFT JOIN trace_runs tr ON tr.run_id=r.id AND tr.trace_id=r.batch_id
            LEFT JOIN questions q ON q.run_id=r.id AND q.stage='file'
            WHERE i.request_id=$1
            ORDER BY CASE WHEN $2 THEN q.confidence END DESC NULLS LAST,i.position""",
            request_id,
            disagreements_only,
            include_items,
        )
    counts = dict.fromkeys(("pending", "completed", "failed", "cancelled"), 0)
    items: list[dict[str, JsonValue]] = []
    for row in rows:
        counts[row["status"]] += 1
        if not include_items:
            continue
        result: dict[str, JsonValue] | None = (
            json.loads(row["result"]) if row["result"] else None
        )
        if not disagreements_only or (
            isinstance(result, dict) and result.get("pipeline_disagrees") is True
        ):
            items.append({**dict(row), "result": result})
    return {
        **dict(request),
        "counts": counts,
        "done": counts["pending"] == 0,
        "items": items,
    }


@router.post("/agent-requests", status_code=202)
async def submit(body: AgentRequest, request: Request):
    return await create_request(body, principal_for(request), services_for(request.app))


@router.get("/agent-requests/{request_id}")
async def status(
    request_id: int,
    request: Request,
    disagreements_only: bool = False,
    include_items: bool = True,
):
    return await get_request(
        request_id,
        principal_for(request),
        services_for(request.app),
        disagreements_only=disagreements_only,
        include_items=include_items,
    )


@router.post("/agent-requests/{request_id}/cancel")
async def cancel(request_id: int, request: Request):
    return await get_request(
        request_id,
        principal_for(request),
        services_for(request.app),
        cancel=True,
    )


class QueuedAgentJob(Strict):
    request_id: int
    position: int
    run_id: int | None
    origin: PrincipalOrigin
    key_id: int | None
    labeler: str
    reviewer_prompt_job: str | None
    reviewer_evaluation: str | None


class AgentWorker:
    def __init__(self, services: ReviewServices):
        self.services = services

    async def tick_for_user(
        self,
        slot: int | None,
        user_id: int,
        request_id: int | None = None,
        position: int = 0,
    ) -> bool:
        async with self.services.db.tenant(user_id) as conn:
            if not await claim_worker_slot(conn, "agent", slot):
                return False
            job = await conn.fetchrow(
                """
                SELECT i.request_id,i.position,i.run_id,j.origin,j.key_id,j.labeler::text,
                       j.optimization::text AS reviewer_prompt_job,j.reviewer_evaluation::text
                FROM agent_request_items i JOIN agent_requests j ON j.id=i.request_id
                WHERE i.status='pending' AND ($1::bigint IS NULL OR (i.request_id=$1 AND i.position=$2))
                ORDER BY i.request_id,i.position LIMIT 1 FOR UPDATE OF i SKIP LOCKED
            """,
                request_id,
                position,
            )
            if job is None:
                return False
            try:
                async with conn.transaction():
                    work = QueuedAgentJob.model_validate(dict(job), strict=True)
                    result = await self.perform(conn, work, user_id)
                status = "completed"
            except HTTPException as error:
                status, result = "failed", {"error": error.detail}
            except Exception as error:
                LOG.warning(
                    "Agent request %s failed (%s)",
                    job["request_id"],
                    type(error).__name__,
                )
                status, result = "failed", {"error": "Hosted agent job failed"}
            await conn.execute(
                """UPDATE agent_request_items SET status=$3,result=$4::jsonb
                WHERE request_id=$1 AND position=$2""",
                job["request_id"],
                job["position"],
                status,
                json.dumps(result),
            )
            return True

    async def perform(self, conn: Connection, job: QueuedAgentJob, user_id: int):
        actor = Principal(user_id, job.origin, job.key_id)
        labeler = agentic.LabelerSnapshot.model_validate_json(job.labeler)
        if job.reviewer_prompt_job is not None:
            from .reviewer_prompt_optimization import optimize_reviewer_prompt

            result = await optimize_reviewer_prompt(
                alignment.ReviewerPromptJob.model_validate_json(
                    job.reviewer_prompt_job
                ),
                labeler,
                actor,
                self.services,
            )
            return result.model_dump()
        run_id = job.run_id
        if run_id is None:
            raise ValueError("Expected a run ID for the queued review")
        if job.reviewer_evaluation is not None:
            from .reviewer_eval import ReviewerEvalJob

            evaluation = ReviewerEvalJob.model_validate_json(job.reviewer_evaluation)
            if evaluation.harness != agentic.HARNESS_VERSION or (
                evaluation.revision is not None
                and evaluation.revision != agentic.REVIEWER_REVISION
            ):
                raise HTTPException(
                    409, "The reviewer build changed since this evaluation was queued"
                )
            result, _ = await agentic.evaluate_run(
                run_id,
                labeler,
                actor,
                self.services,
                context_before=evaluation.context_before,
                measure_usage=True,
            )
            return result.model_dump(mode="json", exclude={"feedback"})
        result, started = await agentic.evaluate_run(
            run_id,
            labeler,
            actor,
            self.services,
        )
        result = await agentic.save_label(conn, run_id, result, started)
        pipeline = await conn.fetchrow(
            f"""
            SELECT r.batch_id,p.name AS project,
                   CASE WHEN r.stage='ready' THEN {PIPELINE_DIFFERENCE} END AS pipeline_disagrees
            FROM runs r JOIN file_rules f ON f.id=r.pair_id JOIN projects p ON p.id=f.project_id
            JOIN (SELECT $2::jsonb AS ranges) a ON TRUE
            LEFT JOIN questions q ON q.run_id=r.id AND q.stage='file'
            WHERE r.id=$1
            """,
            run_id,
            json.dumps(result["ranges"]),
        )
        if pipeline is None:
            raise HTTPException(404, "Run not found")
        return {
            **result,
            "trace_id": pipeline["batch_id"],
            "project": pipeline["project"],
            "pipeline_disagrees": pipeline["pipeline_disagrees"],
        }
