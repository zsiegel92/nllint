"""Evaluate a hosted reviewer on frozen dataset examples without writing labels."""

from collections import Counter
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, JsonValue

from . import agent_queue, agentic
from .contracts import LineRange, Strict
from .evaluation import EvalReference, binary_outcome, metrics
from .services import Principal, ReviewServices, principal_for, services_for
from .sql_annotation_singleton import sql
from .trace_search import SPLIT_SQL, EvalSplit

router = APIRouter(tags=["Hosted reviewer evaluation"])


class ReviewerEval(Strict):
    labeler_id: int | None = Field(default=None, ge=1)
    split: EvalSplit | None = None


class FailedReviewerResult(Strict):
    error: JsonValue


class ReviewerEvalJob(Strict):
    set_id: int
    # Historical reports retain the version recorded when they ran.
    harness: str
    revision: str | None = None
    context_before: datetime


async def start_eval(
    set_id: int, body: ReviewerEval | None, actor: Principal, services: ReviewServices
):
    body = body or ReviewerEval()
    async with services.db.tenant(actor.user_id) as conn:
        cutoff_query: sql = """SELECT created_at FROM eval_sets WHERE id=$1"""
        cutoff = await conn.fetchval(cutoff_query, set_id)
        if cutoff is None:
            raise HTTPException(404, "Dataset not found")
        rows_query: sql = f"""SELECT e.run_id,e.reference ? 'violates' AS frozen,r.stage
                FROM eval_examples e JOIN runs r ON r.id=e.run_id JOIN file_rules f ON f.id=r.pair_id
                WHERE e.set_id=$1 AND ($2::text IS NULL OR ({SPLIT_SQL})=$2)
                ORDER BY e.run_id LIMIT 51"""
        rows = await conn.fetch(
            rows_query,
            set_id,
            body.split,
        )
        if (
            not rows
            or len(rows) > 50
            or any(not row["frozen"] or row["stage"] != "ready" for row in rows)
        ):
            raise HTTPException(
                422, "Select 1 to 50 completed runs with frozen annotations"
            )
        ids = list(dict.fromkeys(row["run_id"] for row in rows))
        if len(ids) != len(rows):
            raise HTTPException(422, "Select one dataset entry per run")
        labeler = await agentic.get_labeler(conn, body.labeler_id)
        job = ReviewerEvalJob(
            set_id=set_id,
            harness=agentic.HARNESS_VERSION,
            revision=agentic.REVIEWER_REVISION,
            context_before=cutoff,
        )
        return await agent_queue.enqueue(
            conn, labeler, actor, ids, reviewer_evaluation_json=job.model_dump_json()
        )


def span_key(region: LineRange) -> tuple[int, int]:
    return region.start, region.end


class Comparison:
    def __init__(self):
        self.file = Counter[str]()
        self.ranges = Counter[str]()
        self.unjudged = 0
        self.confirmed = 0
        self.overlapped = 0

    def compare(self, reference: EvalReference, predictions: list[LineRange]):
        expected = reference.violates
        judged = {
            span_key(span): span.decision for span in reference.judged_ranges or []
        }
        if expected is None and any(judged.values()):
            expected = True
        file_outcome = (
            binary_outcome(expected, bool(predictions))
            if expected is not None
            else None
        )
        if file_outcome is not None:
            self.file[file_outcome] += 1
        predicted = {span_key(span) for span in predictions}
        complete = reference.ranges is not None
        if complete:
            judged.update({span_key(span): True for span in reference.ranges or []})
            for key in predicted - judged.keys():
                judged[key] = False
        self.unjudged += len(predicted - judged.keys())
        positive = [key for key, decision in judged.items() if decision]
        self.confirmed += len(positive)
        self.overlapped += sum(
            any(
                start <= pred_end and pred_start <= end
                for pred_start, pred_end in predicted
            )
            for start, end in positive
        )
        exact = Counter(
            binary_outcome(expected, key in predicted)
            for key, expected in judged.items()
        )
        self.ranges.update(exact)
        return {"file": file_outcome, "ranges": dict(exact)}

    def result(self):
        return {
            "files": dict(self.file),
            "file_metrics": metrics(self.file),
            "judged_ranges": dict(self.ranges),
            "range_metrics": metrics(self.ranges),
            "unjudged_predictions": self.unjudged,
            "confirmed_ranges": self.confirmed,
            "confirmed_ranges_overlapped": self.overlapped,
        }


async def eval_report(
    request_id: int,
    actor: Principal,
    services: ReviewServices,
    split: EvalSplit | None = None,
):
    async with services.db.tenant(actor.user_id, readonly=True) as conn:
        request_query: sql = """
            SELECT reviewer_evaluation::text,labeler::text FROM agent_requests WHERE id=$1 AND reviewer_evaluation IS NOT NULL
        """
        request = await conn.fetchrow(
            request_query,
            request_id,
        )
        if request is None:
            raise HTTPException(404, "Hosted reviewer evaluation not found")
        job = ReviewerEvalJob.model_validate_json(request["reviewer_evaluation"])
        rows_query: sql = f"""SELECT i.run_id,i.status,i.result::text,e.reference::text,({SPLIT_SQL}) AS split
                FROM agent_request_items i JOIN eval_examples e ON e.set_id=$2 AND e.run_id=i.run_id
                JOIN runs r ON r.id=i.run_id JOIN file_rules f ON f.id=r.pair_id
                WHERE i.request_id=$1 AND e.reference ? 'violates'
                    AND ($3::text IS NULL OR ({SPLIT_SQL})=$3)
                ORDER BY i.position"""
        rows = await conn.fetch(
            rows_query,
            request_id,
            job.set_id,
            split,
        )
    labeler = agentic.LabelerSnapshot.model_validate_json(request["labeler"])
    hosted, pipeline = Comparison(), Comparison()
    counts = Counter(row["status"] for row in rows)
    examples: list[dict[str, object]] = []
    usage = Counter[str]()
    for row in rows:
        reference = EvalReference.model_validate_json(row["reference"])
        example: dict[str, object] = {
            "run_id": row["run_id"],
            "path": reference.file_path,
            "rule": reference.rule_path,
            "split": row["split"],
            "status": row["status"],
        }
        if row["status"] == "completed":
            result = agentic.AgentEvaluation.model_validate_json(row["result"])
            example.update(
                hosted=hosted.compare(reference, result.ranges),
                predictions=[span.model_dump() for span in result.ranges],
            )
            if reference.pipeline_ranges is not None:
                example["pipeline"] = pipeline.compare(
                    reference, reference.pipeline_ranges
                )
            if result.usage is not None:
                usage.update(result.usage.model_dump())
        elif row["status"] == "failed":
            failure = FailedReviewerResult.model_validate_json(row["result"])
            example["error"] = failure.error
        examples.append(example)
    return {
        "id": request_id,
        "set_id": job.set_id,
        "harness": job.harness,
        "revision": job.revision,
        "split": split,
        "labeler": labeler.name,
        "model": labeler.model,
        "max_tool_calls": labeler.max_tool_calls,
        "counts": dict(counts),
        "done": not counts["pending"],
        "hosted": hosted.result(),
        "pipeline": pipeline.result(),
        "usage": dict(usage),
        "examples": examples,
    }


@router.post("/eval-sets/{set_id}/hosted-evaluations", status_code=202)
async def submit(set_id: int, request: Request, body: ReviewerEval | None = None):
    return await start_eval(
        set_id, body, principal_for(request), services_for(request.app)
    )


@router.get("/hosted-evaluations/{request_id}")
async def report(request_id: int, request: Request, split: EvalSplit | None = None):
    return await eval_report(
        request_id, principal_for(request), services_for(request.app), split
    )
