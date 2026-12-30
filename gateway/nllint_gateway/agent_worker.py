"""Workers that execute durable hosted agent requests."""

import json
import logging

from fastapi import HTTPException
from pydantic import Json

from . import agentic, alignment
from .auth import Principal
from .contracts import LineRange, Strict
from .db import Connection, claim_worker_slot
from .services import PrincipalOrigin, ReviewServices
from .sql_annotation_singleton import sql
from .trace_search import PIPELINE_DIFFERENCE

LOG = logging.getLogger(__name__)


class QueuedAgentJob(Strict):
    request_id: int
    position: int
    run_id: int | None
    trigger_candidates: Json[list[LineRange]] | None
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
            job_query: sql = """
                SELECT i.request_id,i.position,i.run_id,j.trigger_candidates::text,j.origin,j.key_id,j.labeler::text,
                       j.optimization::text AS reviewer_prompt_job,j.reviewer_evaluation::text
                FROM agent_request_items i JOIN agent_requests j ON j.id=i.request_id
                WHERE i.status='pending' AND ($1::bigint IS NULL OR (i.request_id=$1 AND i.position=$2))
                ORDER BY i.request_id,i.position LIMIT 1 FOR UPDATE OF i SKIP LOCKED
            """
            job = await conn.fetchrow(
                job_query,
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
                if trajectory_id := (error.headers or {}).get("X-NLLint-Trajectory"):
                    result["trajectory_id"] = trajectory_id
            except Exception as error:
                LOG.warning(
                    "Agent request %s failed (%s)",
                    job["request_id"],
                    type(error).__name__,
                )
                status, result = "failed", {"error": "Hosted agent job failed"}
            update_agent_request_items: sql = """UPDATE agent_request_items SET status=$3,result=$4::jsonb
                WHERE request_id=$1 AND position=$2"""
            _ = await conn.execute(
                update_agent_request_items,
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
        if job.trigger_candidates is not None:
            review, _ = await agentic.evaluate_run(
                run_id, labeler, actor, self.services, candidates=job.trigger_candidates
            )
            _ = await agentic.get_labeler(conn, labeler.id, for_update=True)
            # Candidate verdicts are partial evidence, so keep them on the request item.
            accepted = {(r.start, r.end) for r in review.ranges}
            return {
                "labeler_identity": review.labeler_identity.model_dump(),
                "decisions": [
                    {**r.model_dump(), "violates": (r.start, r.end) in accepted}
                    for r in job.trigger_candidates
                ],
            }
        result, started = await agentic.evaluate_run(
            run_id,
            labeler,
            actor,
            self.services,
        )
        result = await agentic.save_label(conn, run_id, result, started)
        pipeline_query: sql = f"""
            SELECT r.batch_id,p.name AS project,
                   CASE WHEN r.stage='ready' THEN {PIPELINE_DIFFERENCE} END AS pipeline_disagrees
            FROM runs r JOIN file_rules f ON f.id=r.pair_id JOIN projects p ON p.id=f.project_id
            JOIN (SELECT $2::jsonb AS ranges) a ON TRUE
            LEFT JOIN questions q ON q.run_id=r.id AND q.stage='file'
            WHERE r.id=$1
        """
        pipeline = await conn.fetchrow(
            pipeline_query,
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
