"""Save trace and rule selections and score rule revisions on the same source."""

import json
from collections import Counter
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field, JsonValue, StringConstraints, TypeAdapter

from .auth import Principal, operator
from .contracts import LineRange, Strict
from .db import Connection
from .review import TraceSelection, check_reviewer, decode_identity, training_records
from .services import ReviewServices, principal_for, services_for
from .sql_annotation_singleton import sql
from .trace_search import PIPELINE_POSITIVE_RANGE, RULE_VERSION_ID

router = APIRouter(prefix="/api", dependencies=[Depends(operator)])


AnnotationSource = Literal["human", "mcp"]
ReferenceSource = Literal["human", "mcp", "best"]


class Reference(Strict):
    run_id: int = Field(ge=1, description="Selected rule run.")
    trace_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Trace containing this run. Defaults to the run's original trace.",
    )
    annotation_event_id: int | None = Field(
        default=None,
        ge=1,
        description="Use a past file annotation from this run’s pair and the selected source.",
    )


class JudgedRange(LineRange):
    decision: bool
    labeler_identity: dict[str, JsonValue]


class FrozenVerdict(Strict):
    violates: bool | None = None
    ranges: list[LineRange] | None = None
    labeler_identity: dict[str, JsonValue] | None = None
    annotation_event_id: int | None = None
    judged_ranges: list[JudgedRange] | None = None
    pipeline_ranges: list[LineRange] | None = None


class EvalReference(FrozenVerdict):
    key_id: int
    file_hash: str
    file_path: str
    rule_path: str
    prompt_hash: str
    routing_version: str
    rule_version: str


SCORED_RANGES = TypeAdapter(list[LineRange])


class NewEvalSet(Strict):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
    ]
    annotation_source: ReferenceSource | None = Field(
        default=None,
        description="Freeze expected decisions. Best uses current human annotations first and MCP annotations as fallback, including partial range judgments.",
    )
    examples: list[Reference] = Field(min_length=1, max_length=250)


class AddDatasetExamples(Strict):
    examples: list[TraceSelection] = Field(min_length=1, max_length=250)


class Evaluation(Strict):
    rule_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    routing_version: str | None = None
    prompt_hash: str | None = None
    threshold: float = Field(
        default=0.8,
        ge=0,
        le=1,
        description="Minimum confidence for a pipeline range to count as a finding.",
    )
    annotation_source: AnnotationSource = Field(
        default="human",
        description="Current file annotations to use for datasets without frozen answers.",
    )
    examples: Literal["errors", "all", "none"] = "errors"
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=100)


class DatasetMember(Strict):
    trace_id: str
    pair_id: int
    file_label: bool | None
    labeler_identity: str | None
    key_id: int
    file_hash: str
    file_path: str
    rule_path: str
    prompt_hash: str
    routing_version: str
    rule_version: str


async def resolve_member(
    conn: Connection, example: Reference | TraceSelection
) -> DatasetMember:
    row_query: sql = f"""
        SELECT tr.trace_id,f.id AS pair_id,f.file_label,f.labeler_identity::text,
               f.key_id,f.file_hash,f.file_path,f.rule_path,f.prompt_hash,r.version AS routing_version,
               {RULE_VERSION_ID} AS rule_version
        FROM runs r JOIN file_rules f ON f.id=r.pair_id
        JOIN trace_runs tr ON tr.run_id=r.id AND tr.trace_id=coalesce($2::text,r.batch_id)
        WHERE r.id=$1
    """
    row = await conn.fetchrow(
        row_query,
        example.run_id,
        example.trace_id,
    )
    if row is None:
        scope = f" in trace {example.trace_id}" if example.trace_id is not None else ""
        raise HTTPException(404, f"Run {example.run_id} not found{scope}")
    return DatasetMember.model_validate(dict(row), strict=True)


async def freeze_reference(
    conn: Connection, example: Reference, source: ReferenceSource, row: DatasetMember
) -> FrozenVerdict:
    if source == "best":
        return await freeze_best(conn, example, row)
    if example.annotation_event_id is not None:
        event_query: sql = """
            SELECT decision,labeler_identity::text FROM annotation_history
            WHERE id=$1 AND pair_id=$2 AND start_line IS NULL AND decision IS NOT NULL
        """
        event = await conn.fetchrow(
            event_query,
            example.annotation_event_id,
            row.pair_id,
        )
        if event is None:
            raise HTTPException(
                422,
                f"No file decision for this annotation event on run {example.run_id}",
            )
        expected = event["decision"]
        identity = decode_identity(event["labeler_identity"])
    else:
        expected = row.file_label
        identity = decode_identity(row.labeler_identity)

    if expected is None or not check_reviewer(identity, source):
        source_name = "human" if source == "human" else "MCP"
        raise HTTPException(
            422, f"Run {example.run_id} has no matching {source_name} file annotation"
        )
    return FrozenVerdict(
        violates=expected,
        ranges=[] if expected is False else None,
        labeler_identity=identity,
        annotation_event_id=example.annotation_event_id,
    )


async def freeze_best(
    conn: Connection, example: Reference, row: DatasetMember
) -> FrozenVerdict:
    if example.annotation_event_id is not None:
        raise HTTPException(
            422, "Choose human or MCP to freeze a specific file annotation event"
        )
    identity = decode_identity(row.labeler_identity)
    expected = row.file_label if reference_identity(identity) else None
    ranges_query: sql = """SELECT start_line AS start,end_line AS end,decision,labeler_identity::text
           FROM range_annotations WHERE pair_id=$1 ORDER BY start_line,end_line"""
    ranges = await conn.fetch(
        ranges_query,
        row.pair_id,
    )
    judged: list[JudgedRange] = []
    for span in ranges:
        author = decode_identity(span["labeler_identity"])
        if reference_identity(author):
            judged.append(
                JudgedRange.model_validate({**dict(span), "labeler_identity": author})
            )
    if expected is False and check_reviewer(identity, "human"):
        judged = [span for span in judged if not span.decision]
    elif expected is False and any(
        span.decision and check_reviewer(span.labeler_identity, "human")
        for span in judged
    ):
        expected, identity = None, None
    elif expected is False:
        judged = [span for span in judged if not span.decision]
    if expected is None and not judged:
        raise HTTPException(
            422, f"Run {example.run_id} has no current human or MCP judgments"
        )
    pipeline_query: sql = f"""SELECT j.start_line AS start,j.end_line AS end FROM runs r
            JOIN questions q ON q.run_id=r.id AND q.stage='file'
            JOIN questions j ON {PIPELINE_POSITIVE_RANGE}
            WHERE r.id=$1 AND r.stage='ready' ORDER BY j.start_line,j.end_line"""
    pipeline = await conn.fetch(
        pipeline_query,
        example.run_id,
    )
    return FrozenVerdict(
        violates=expected,
        ranges=[] if expected is False else None,
        labeler_identity=identity if expected is not None else None,
        judged_ranges=judged,
        pipeline_ranges=[LineRange(**dict(span)) for span in pipeline],
    )


def reference_identity(identity: dict[str, JsonValue] | None) -> bool:
    return check_reviewer(identity, "human") or check_reviewer(identity, "mcp")


def member_reference(
    member: DatasetMember, verdict: FrozenVerdict | None = None
) -> EvalReference:
    return EvalReference(
        key_id=member.key_id,
        file_hash=member.file_hash,
        file_path=member.file_path,
        rule_path=member.rule_path,
        prompt_hash=member.prompt_hash,
        routing_version=member.routing_version,
        rule_version=member.rule_version,
        **(verdict.model_dump() if verdict is not None else {}),
    )


class CreatedSet(Strict):
    id: int
    name: str
    created_at: datetime
    examples: int
    baseline_rule_version: str | None
    frozen: bool
    has_frozen: bool


async def create_set(body: NewEvalSet, principal: Principal, services: ReviewServices):
    source = body.annotation_source
    if source is None and any(
        example.annotation_event_id is not None for example in body.examples
    ):
        raise HTTPException(
            422, "Choose an annotation source to freeze a past file decision"
        )
    async with services.db.tenant(principal.user_id) as conn:
        row_query: sql = """
            INSERT INTO eval_sets(name) VALUES ($1) ON CONFLICT DO NOTHING
            RETURNING id,name,created_at
        """
        row = await conn.fetchrow(
            row_query,
            body.name,
        )
        if row is None:
            raise HTTPException(409, "A dataset with this name already exists")
        members: dict[tuple[str, int], EvalReference] = {}
        for example in body.examples:
            member = await resolve_member(conn, example)
            key = (member.trace_id, example.run_id)
            if key in members:
                raise HTTPException(
                    422, "Each trace and rule run may appear once per dataset"
                )
            verdict = (
                await freeze_reference(conn, example, source, member)
                if source is not None
                else None
            )
            members[key] = member_reference(member, verdict)
        versions = {ref.rule_version for ref in members.values()}
        if source == "best":
            targets = {
                (ref.file_hash, ref.rule_version, ref.prompt_hash)
                for ref in members.values()
            }
            if len(targets) != len(members):
                raise HTTPException(
                    422, "Choose one trace per source, rule revision, and prompt"
                )
        elif source is not None:
            if len(versions) != 1:
                raise HTTPException(
                    422,
                    "Choose one baseline rule revision when freezing expected answers",
                )
            targets = {(ref.key_id, ref.file_path) for ref in members.values()}
            if len(targets) != len(members):
                raise HTTPException(422, "Choose one reference per file and API key")
        insert_eval_examples: sql = """
            INSERT INTO eval_examples(set_id,trace_id,run_id,reference) VALUES ($1,$2,$3,$4::jsonb)
        """
        await conn.executemany(
            insert_eval_examples,
            [
                (
                    row["id"],
                    trace_id,
                    run_id,
                    reference.model_dump_json(exclude_unset=True),
                )
                for (trace_id, run_id), reference in members.items()
            ],
        )
    return CreatedSet(
        **dict(row),
        examples=len(members),
        baseline_rule_version=next(iter(versions)) if len(versions) == 1 else None,
        frozen=source is not None,
        has_frozen=source is not None,
    )


DATASET_SUMMARY: sql = """
    SELECT s.id,s.name,s.created_at,count(e.run_id) AS examples,
           CASE WHEN count(DISTINCT e.reference->>'rule_version')=1
                THEN min(e.reference->>'rule_version') END AS baseline_rule_version,
           bool_and(e.reference ? 'violates') AS frozen,
           bool_or(e.reference ? 'violates') AS has_frozen
    FROM eval_sets s JOIN eval_examples e ON e.set_id=s.id
"""


async def list_sets(principal: Principal, services: ReviewServices):
    async with services.db.tenant(principal.user_id, readonly=True) as conn:
        datasets_query: sql = f"""{DATASET_SUMMARY} GROUP BY s.id ORDER BY s.id DESC"""
        rows = await conn.fetch(datasets_query)
    return [dict(row) for row in rows]


async def append_examples(
    set_id: int,
    body: AddDatasetExamples,
    principal: Principal,
    services: ReviewServices,
):
    async with services.db.tenant(principal.user_id) as conn:
        select_eval_sets: sql = """
            SELECT EXISTS (SELECT 1 FROM eval_sets WHERE id=$1)
        """
        if not await conn.fetchval(select_eval_sets, set_id):
            raise HTTPException(404, "Dataset not found")

        members: list[dict[str, JsonValue]] = []
        for example in body.examples:
            member = await resolve_member(conn, example)
            members.append(
                {
                    **example.model_dump(),
                    "reference": member_reference(member).model_dump(
                        mode="json", exclude_unset=True
                    ),
                }
            )
        added_query: sql = """
            WITH inserted AS (
                INSERT INTO eval_examples(set_id,trace_id,run_id,reference)
                SELECT $1,m.trace_id,m.run_id,m.reference
                FROM jsonb_to_recordset($2::jsonb) AS m(trace_id text,run_id bigint,reference jsonb)
                ORDER BY m.trace_id,m.run_id
                ON CONFLICT DO NOTHING RETURNING 1
            )
            SELECT count(*) FROM inserted
        """
        added = await conn.fetchval(
            added_query,
            set_id,
            json.dumps(members),
        )
        dataset_query: sql = f"""{DATASET_SUMMARY} WHERE s.id=$1 GROUP BY s.id"""
        dataset = await conn.fetchrow(dataset_query, set_id)
    assert dataset is not None
    return {**dict(dataset), "added": added}


def binary_outcome(expected: bool, predicted: bool) -> str:
    return ("tp" if predicted else "fn") if expected else ("fp" if predicted else "tn")


def metrics(counts: Mapping[str, int]):
    tp, fp, fn = (counts[key] for key in ("tp", "fp", "fn"))
    return {
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None,
    }


async def score_set(
    set_id: int, query: Evaluation, principal: Principal, services: ReviewServices
):
    async with services.db.tenant(principal.user_id, readonly=True) as conn:
        rows_query: sql = f"""
            SELECT e.run_id AS reference_run_id,e.reference::text,
                   e.trace_id AS reference_trace_id,
                   base.file_label AS current_label,base.labeler_identity::text AS current_identity,
                   candidate.id AS run_id,candidate.stage,candidate.batch_id AS trace_id,p.name AS project,
                   gate.decision AS file_decision,gate.confidence,
                   coalesce((
                       SELECT jsonb_agg(jsonb_build_object('start',q.start_line,'end',q.end_line)
                                        ORDER BY q.start_line,q.end_line)
                       FROM questions q WHERE q.run_id=candidate.id AND q.stage='adjudication'
                       AND q.decision AND q.confidence >= $5 AND gate.decision
                   ), '[]'::jsonb)::text AS ranges
            FROM eval_examples e
            JOIN runs original ON original.id=e.run_id
            JOIN file_rules base ON base.id=original.pair_id
            JOIN projects p ON p.id=base.project_id
            LEFT JOIN LATERAL (
                SELECT r.id,r.stage,r.batch_id
                FROM file_rules f JOIN runs r ON r.pair_id=f.id
                JOIN trace_runs tr ON tr.run_id=r.id AND tr.trace_id=r.batch_id
                WHERE (f.project_id,f.key_id,f.file_path,f.file_hash)=
                      (base.project_id,base.key_id,base.file_path,base.file_hash)
                AND f.prompt_hash=coalesce($4::text,base.prompt_hash)
                AND r.version=coalesce($3::text,original.version)
                AND {RULE_VERSION_ID}=$2
                ORDER BY r.id DESC LIMIT 1
            ) candidate ON true
            LEFT JOIN questions gate ON gate.run_id=candidate.id AND gate.stage='file'
            WHERE e.set_id=$1 ORDER BY e.run_id,e.trace_id
        """
        rows = await conn.fetch(
            rows_query,
            set_id,
            query.rule_version,
            query.routing_version,
            query.prompt_hash,
            query.threshold,
        )
    if not rows:
        raise HTTPException(404, "Evaluation set not found")

    references = [EvalReference.model_validate_json(row["reference"]) for row in rows]
    if len({ref.rule_version for ref in references}) != 1:
        raise HTTPException(
            422, "Scoring requires a dataset from one baseline rule revision"
        )

    counts: Counter[str] = Counter()
    range_counts: Counter[str] = Counter()
    results: list[dict[str, object]] = []
    exact_range_examples = 0
    for row, reference in zip(rows, references, strict=True):
        expected = reference.violates
        expected_ranges: list[LineRange] | None = reference.ranges
        if "violates" not in reference.model_fields_set and check_reviewer(
            decode_identity(row["current_identity"]), query.annotation_source
        ):
            expected = row["current_label"]
            expected_ranges = [] if expected is False else None
        predicted_ranges = SCORED_RANGES.validate_json(row["ranges"])
        stage = row["stage"]
        predicted = (
            bool(predicted_ranges)
            if stage == "ready" and row["file_decision"] is not None
            else None
        )
        ranges_differ = False
        if expected is None:
            outcome = "unlabeled"
        elif predicted is None:
            outcome = (
                "missing"
                if stage is None
                else "failed"
                if stage == "failed"
                else "incomplete"
            )
        else:
            outcome = binary_outcome(expected, predicted)
            if expected_ranges is not None:
                exact_range_examples += 1
                expected_spans = {(span.start, span.end) for span in expected_ranges}
                predicted_spans = {(span.start, span.end) for span in predicted_ranges}
                range_counts.update(
                    tp=len(expected_spans & predicted_spans),
                    fp=len(predicted_spans - expected_spans),
                    fn=len(expected_spans - predicted_spans),
                )
                ranges_differ = expected_spans != predicted_spans
        counts[outcome] += 1
        if query.examples == "all" or (
            query.examples == "errors"
            and (outcome not in {"tp", "tn"} or ranges_differ)
        ):
            results.append(
                {
                    "reference_run_id": row["reference_run_id"],
                    "reference_trace_id": row["reference_trace_id"],
                    "run_id": row["run_id"],
                    "path": reference.file_path,
                    "project": row["project"],
                    "trace_id": row["trace_id"],
                    "range_mismatch": ranges_differ,
                    "outcome": outcome,
                    "stage": stage,
                    "file_gate": row["file_decision"],
                    "file_confidence": row["confidence"],
                    "expected": expected,
                    "predicted": predicted,
                    "expected_ranges": expected_ranges,
                    "predicted_ranges": predicted_ranges
                    if predicted is not None
                    else None,
                }
            )
    return {
        "set_id": set_id,
        "rule_version": query.rule_version,
        "threshold": query.threshold,
        "total": len(rows),
        "exact_range_examples": exact_range_examples,
        "file_metrics": metrics(counts),
        "exact_range_metrics": metrics(range_counts),
        "file_counts": {
            key: counts[key]
            for key in ("tp", "fp", "tn", "fn", "missing", "failed", "incomplete")
        },
        "unlabeled": counts["unlabeled"],
        "exact_range_counts": {key: range_counts[key] for key in ("tp", "fp", "fn")},
        "examples": results[query.offset : query.offset + query.limit],
        "more": len(results) > query.offset + query.limit,
    }


@router.get("/eval-sets/{set_id}/examples")
async def eval_examples(
    set_id: int,
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
):
    return await get_examples(
        set_id,
        principal_for(request),
        services_for(request.app),
        offset,
        limit,
    )


async def get_examples(
    set_id: int, principal: Principal, services: ReviewServices, offset: int, limit: int
):
    async with services.db.tenant(principal.user_id, readonly=True) as conn:
        info_query: sql = """SELECT id,name,created_at FROM eval_sets WHERE id=$1"""
        info = await conn.fetchrow(info_query, set_id)
        if info is None:
            raise HTTPException(404, "Evaluation set not found")
        rows_query: sql = """
            SELECT e.run_id,e.reference::text,t.id AS trace_id,tr.rule_id,p.name AS project
            FROM eval_examples e
            JOIN trace_runs tr ON (tr.trace_id,tr.run_id)=(e.trace_id,e.run_id)
            JOIN traces t ON t.id=tr.trace_id
            JOIN projects p ON p.id=t.project_id
            WHERE e.set_id=$1 ORDER BY e.run_id,t.id OFFSET $2 LIMIT $3
        """
        rows = await conn.fetch(
            rows_query,
            set_id,
            offset,
            limit + 1,
        )
    return {
        **dict(info),
        "examples": [
            {**dict(row), "reference": json.loads(row["reference"])}
            for row in rows[:limit]
        ],
        "more": len(rows) > limit,
    }


async def dataset_records(set_id: int, principal: Principal, services: ReviewServices):
    async with services.db.tenant(principal.user_id, readonly=True) as conn:
        select_eval_examples: sql = """
            SELECT e.run_id,tr.trace_id,tr.rule_id,e.reference::text,p.name AS project,s.body AS source,t.body AS rule,
                   prompt.body AS prompt
            FROM eval_examples e JOIN runs r ON r.id=e.run_id
            JOIN trace_runs tr ON (tr.trace_id,tr.run_id)=(e.trace_id,e.run_id)
            JOIN file_rules f ON f.id=r.pair_id JOIN projects p ON p.id=f.project_id
            JOIN texts s ON (s.key_id,s.hash)=(f.key_id,f.file_hash)
            JOIN texts t ON (t.key_id,t.hash)=(f.key_id,f.rule_hash)
            JOIN texts prompt ON (prompt.key_id,prompt.hash)=(f.key_id,f.prompt_hash)
            WHERE e.set_id=$1 ORDER BY e.run_id,tr.trace_id
        """
        async for row in conn.cursor(
            select_eval_examples,
            set_id,
            prefetch=8,
        ):
            yield (
                json.dumps(
                    {**dict(row), "reference": json.loads(row["reference"])},
                    ensure_ascii=False,
                )
                + "\n"
            )


@router.get("/eval-sets")
async def eval_sets(request: Request):
    return await list_sets(principal_for(request), services_for(request.app))


@router.post("/eval-sets", status_code=201)
async def add_eval_set(body: NewEvalSet, request: Request):
    return await create_set(body, principal_for(request), services_for(request.app))


@router.post("/eval-sets/{set_id}/examples")
async def add_eval_examples(set_id: int, body: AddDatasetExamples, request: Request):
    return await append_examples(
        set_id, body, principal_for(request), services_for(request.app)
    )


@router.post("/eval-sets/{set_id}/score")
async def evaluate(set_id: int, body: Evaluation, request: Request):
    return await score_set(
        set_id, body, principal_for(request), services_for(request.app)
    )


@router.get("/eval-sets/{set_id}/export")
async def export_set(
    set_id: int, request: Request, reviewer_origin: AnnotationSource | None = None
):
    principal = principal_for(request)
    services = services_for(request.app)
    async with services.db.tenant(principal.user_id, readonly=True) as conn:
        members_query: sql = """
            SELECT e.trace_id,e.run_id,
                   e.reference ? 'violates' AS frozen
            FROM eval_examples e
            WHERE e.set_id=$1
        """
        members = await conn.fetch(
            members_query,
            set_id,
        )
        if not members:
            raise HTTPException(404, "Dataset not found")

    async def records():
        if reviewer_origin is None and any(row["frozen"] for row in members):
            async for line in dataset_records(set_id, principal, services):
                yield line
            return
        selection = json.dumps(
            [{"trace_id": row["trace_id"], "run_id": row["run_id"]} for row in members]
        )
        async for row in training_records(
            request,
            None,
            None,
            None,
            None,
            [],
            False,
            False,
            selection=selection,
            include_review=reviewer_origin is not None,
            reviewer_origin=reviewer_origin,
        ):
            yield row.model_dump_json(exclude_unset=True) + "\n"

    return StreamingResponse(
        records(),
        media_type="application/x-ndjson",
        headers={
            "Content-Disposition": f'attachment; filename="nllint-eval-{set_id}.jsonl"'
        },
    )
