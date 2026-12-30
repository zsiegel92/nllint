"""Content-stable human references and verdict scoring."""

from dataclasses import dataclass
from typing import get_args

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, TypeAdapter

from .agentic import AgentEvaluation
from .auth import Principal
from .contracts import LineRange, Strict
from .db import Connection
from .services import ReviewServices, principal_for, services_for
from .sql_annotation_singleton import sql
from .trace_search import HOSTED_CONFIG_MATCH, SPLIT_SQL, EvalSplit

router = APIRouter()
SPLITS = get_args(EvalSplit)
MINIMUM = 10


class Scope(Strict):
    project: str | None = None
    rule: str | None = None
    routing_version: str | None = None


class Alignment(Scope):
    labeler_id: int | None = Field(default=None, ge=1)
    split: EvalSplit = "test"
    threshold: float = Field(default=0.8, ge=0, le=1)


class HumanRangeLabel(LineRange):
    decision: bool


class FrozenExample(Strict):
    run_id: int
    expected: bool
    ranges: list[HumanRangeLabel]


class FrozenExamples(Strict):
    train: list[FrozenExample] = Field(default_factory=list[FrozenExample])
    validation: list[FrozenExample] = Field(default_factory=list[FrozenExample])
    test: list[FrozenExample] = Field(default_factory=list[FrozenExample])


class ReviewerPromptJob(Strict):
    examples: FrozenExamples
    reflection_model: str
    evaluation_budget: int = Field(default=40, ge=20, le=150)


HUMAN_RANGE_LABELS = TypeAdapter(list[HumanRangeLabel])


@dataclass
class Score:
    total: int = 0
    correct: int = 0
    false_positives: int = 0
    false_negatives: int = 0

    def add(self, expected: bool, actual: bool | None):
        self.total += 1
        if actual is None:
            return
        if actual == expected:
            self.correct += 1
        elif actual:
            self.false_positives += 1
        else:
            self.false_negatives += 1

    def result(self):
        compared = self.correct + self.false_positives + self.false_negatives
        return {
            **vars(self),
            "compared": compared,
            "accuracy": self.correct / compared if compared else None,
        }


class HumanReference(Strict):
    run_id: int
    file_hash: str
    expected: bool
    split: EvalSplit
    pipeline_file: bool | None
    pipeline_ranges: bool | None
    agent_review: bool | None
    human_ranges: str


async def human_references(
    conn: Connection, scope: Scope, *, threshold: float = 0.8
) -> list[HumanReference]:
    rows_query: sql = f"""
        WITH labeled AS (
            SELECT DISTINCT ON (f.file_hash,f.rule_path,f.rule_hash,f.prompt_hash)
                f.id AS pair_id,r.id AS run_id,f.file_hash,f.file_label AS expected,
                {SPLIT_SQL} AS split,r.stage
            FROM file_rules f JOIN runs r ON r.pair_id=f.id
            JOIN projects p ON p.id=f.project_id
            WHERE f.file_label IS NOT NULL AND f.labeler_identity->>'type'='HUMAN'
                AND ($1::text IS NULL OR p.name=$1)
                AND ($2::text IS NULL OR f.rule_path=$2)
                AND ($3::text IS NULL OR r.version=$3)
            ORDER BY f.file_hash,f.rule_path,f.rule_hash,f.prompt_hash,
                f.file_labeled_at DESC NULLS LAST,r.id DESC
        )
        SELECT l.run_id,l.file_hash,l.expected,l.split,q.decision AS pipeline_file,
               CASE WHEN l.stage='ready' THEN q.decision AND EXISTS (
                 SELECT 1 FROM questions a WHERE a.run_id=l.run_id
                   AND a.stage='adjudication' AND a.decision AND a.confidence >= $4
               ) END AS pipeline_ranges,
               mcp.decision AS agent_review,
               coalesce(human_ranges.labels,'[]') AS human_ranges
        FROM labeled l
        LEFT JOIN questions q ON q.run_id=l.run_id AND q.stage='file'
        LEFT JOIN LATERAL (
            SELECT h.decision FROM annotation_history h
            WHERE h.pair_id=l.pair_id AND h.start_line IS NULL
                AND h.labeler_identity->>'type'='BOT'
                AND h.labeler_identity->>'origin' IN ('mcp','cli')
            ORDER BY h.id DESC LIMIT 1
        ) mcp ON true
        LEFT JOIN LATERAL (
            SELECT jsonb_agg(jsonb_build_object('start',start_line,'end',end_line,'decision',decision)
                             ORDER BY start_line,end_line)::text AS labels
            FROM range_annotations WHERE pair_id=l.pair_id AND labeler_identity->>'type'='HUMAN'
        ) human_ranges ON true
        ORDER BY l.file_hash,l.run_id
    """
    rows = await conn.fetch(
        rows_query,
        scope.project,
        scope.rule,
        scope.routing_version,
        threshold,
    )
    return [HumanReference.model_validate(dict(row), strict=True) for row in rows]


def readiness(rows: list[HumanReference]):
    sources = {split: set[str]() for split in SPLITS}
    for row in rows:
        sources[row.split].add(row.file_hash)
    counts = {split: len(hashes) for split, hashes in sources.items()}
    return {
        "minimum": MINIMUM,
        "counts": counts,
        "ready": min(counts.values()) >= MINIMUM,
    }


def annotation_score(reference: FrozenExample, actual: AgentEvaluation):
    ranges = {(r.start, r.end) for r in actual.ranges}
    verdict = float(reference.expected == actual.violates)
    known = reference.ranges
    if not known:
        return verdict
    exact = sum(((r.start, r.end) in ranges) == r.decision for r in known) / len(known)
    return (verdict + exact) / 2


async def score_alignment(
    body: Alignment,
    actor: Principal,
    services: ReviewServices,
    *,
    measure: bool = False,
):
    async with services.db.tenant(actor.user_id, readonly=True) as conn:
        rows = await human_references(conn, body, threshold=body.threshold)
        state = readiness(rows)
        if not measure or not state["ready"]:
            return state
        selected = [row for row in rows if row.split == body.split]
        hosted = {}
        if body.labeler_id is not None:
            select_agentic_labelers: sql = """
                SELECT 1 FROM agentic_labelers WHERE id=$1
            """
            if not await conn.fetchval(select_agentic_labelers, body.labeler_id):
                raise HTTPException(404, "Agent labeler not found")
            predictions_query: sql = f"""
                SELECT a.run_id,jsonb_array_length(a.ranges)>0 AS violates FROM agentic_labels a
                JOIN agentic_labelers l ON l.id=a.labeler_id
                WHERE a.labeler_id=$1 AND a.run_id=ANY($2::bigint[])
                    AND ({HOSTED_CONFIG_MATCH})
            """
            predictions = await conn.fetch(
                predictions_query,
                body.labeler_id,
                [row.run_id for row in selected],
            )
            hosted = {row["run_id"]: row["violates"] for row in predictions}
    scores = {
        model: Score() for model in ("pipeline_file", "pipeline_ranges", "agent_review")
    }
    if body.labeler_id is not None:
        scores["hosted"] = Score()
    peer = Score()
    for row in selected:
        if row.agent_review is not None:
            peer.add(row.agent_review, hosted.get(row.run_id))
        scores["pipeline_file"].add(row.expected, row.pipeline_file)
        scores["pipeline_ranges"].add(row.expected, row.pipeline_ranges)
        scores["agent_review"].add(row.expected, row.agent_review)
        if "hosted" in scores:
            scores["hosted"].add(row.expected, hosted.get(row.run_id))
    return {
        **state,
        "split": body.split,
        "hosted_vs_agent_review": peer.result()
        if body.labeler_id is not None
        else None,
        "scores": {key: score.result() for key, score in scores.items()},
    }


def freeze_examples(rows: list[HumanReference]) -> FrozenExamples:
    examples: dict[EvalSplit, list[FrozenExample]] = {split: [] for split in SPLITS}
    seen: set[str] = set()
    for row in rows:
        file_hash, split = row.file_hash, row.split
        if file_hash in seen or len(examples[split]) >= (
            20 if split == "train" else 10
        ):
            continue
        seen.add(file_hash)
        examples[split].append(
            FrozenExample(
                run_id=row.run_id,
                expected=row.expected,
                ranges=HUMAN_RANGE_LABELS.validate_json(row.human_ranges),
            )
        )
    return FrozenExamples.model_validate(examples)


@router.post("/evals/alignment")
async def alignment(body: Alignment, request: Request, measure: bool = True):
    return await score_alignment(
        body,
        principal_for(request),
        services_for(request.app),
        measure=measure,
    )
