"""Composable trace selection for the control plane, MCP, and agent context tools."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, TypeAdapter

from .contracts import Strict
from .db import Connection
from .sql_annotation_singleton import sql

FILE_POSITIVE_POINTS = 1
RANGE_POSITIVE_POINTS = 2
ADJUDICATED_POSITIVE_POINTS = 3

# Source text is already content-addressed. Scope each version to the supplied
# rule ID and path in its project, independent of the API key that submitted it.
RULE_VERSION_ID: sql = """
encode(sha256(convert_to(
    jsonb_build_array(f.project_id, tr.rule_id, f.rule_path, f.rule_hash)::text, 'UTF8'
)), 'hex')
"""
# Split on source content so copies, resubmissions and different rules on the
# same source always land together. The first digest byte is uniform.
SPLIT_SQL: sql = """CASE
    WHEN get_byte(decode(f.file_hash,'hex'),0) < 154 THEN 'train'
    WHEN get_byte(decode(f.file_hash,'hex'),0) < 205 THEN 'validation'
    ELSE 'test' END"""
RANGE_COUNTS: sql = """
CROSS JOIN LATERAL (
    SELECT
        (SELECT count(*) FROM range_candidates c WHERE c.run_id=r.id) AS range_positives,
        (SELECT count(*) FROM questions a
         WHERE a.run_id=r.id AND a.stage='adjudication' AND a.decision) AS adjudicated_positives
) counts
"""


@dataclass(frozen=True)
class SearchSort:
    label: str
    order_by: str


TRACE_ORDER_ACTIVE: sql = """
    scored.review_priority DESC NULLS LAST, scored.confidence_min ASC NULLS LAST, t.created_at DESC, t.id
"""
TRACE_ORDER_RELEVANCE: sql = """scored.score DESC, t.created_at DESC, t.id"""
TRACE_ORDER_DISAGREEMENT: sql = """
    scored.disagreements DESC, scored.confidence_max DESC NULLS LAST, t.created_at DESC, t.id
"""
TRACE_ORDER_NEWEST: sql = """t.created_at DESC, t.id"""
TRACE_ORDER_CONFIDENCE_ASC: sql = """
    scored.confidence_min ASC NULLS LAST, t.created_at DESC, t.id
"""
TRACE_ORDER_CONFIDENCE_DESC: sql = """
    scored.confidence_max DESC NULLS LAST, t.created_at DESC, t.id
"""
TRACE_ORDER_PATH: sql = """t.file_path, t.created_at DESC, t.id"""


TRACE_SORTS = {
    "active": SearchSort(
        "Review priority",
        TRACE_ORDER_ACTIVE,
    ),
    "relevance": SearchSort("Relevance", TRACE_ORDER_RELEVANCE),
    "disagreement": SearchSort(
        "Most disagreeing rules",
        TRACE_ORDER_DISAGREEMENT,
    ),
    "newest": SearchSort("Newest", TRACE_ORDER_NEWEST),
    "confidence-asc": SearchSort(
        "Lowest file-check confidence",
        TRACE_ORDER_CONFIDENCE_ASC,
    ),
    "confidence-desc": SearchSort(
        "Highest file-check confidence",
        TRACE_ORDER_CONFIDENCE_DESC,
    ),
    "path": SearchSort("File path", TRACE_ORDER_PATH),
}


def reviewer_matches(identity: str) -> str:
    expression: sql = f"""(options.reviewer_origin IS NULL OR
        (options.reviewer_origin='human' AND {identity}->>'type'='HUMAN') OR
        (options.reviewer_origin='unattributed' AND {identity} IS NULL) OR
        {identity}->>'origin'=options.reviewer_origin)"""
    return expression


def labeler_config_matches(snapshot: str) -> str:
    expression: sql = f"""(
        {snapshot}->>'model'=l.model
        AND coalesce({snapshot}->>'instructions','')=l.instructions
        AND ({snapshot}->>'max_tool_calls')::int=l.max_tool_calls
        AND ({snapshot}->>'reasoning_effort') IS NOT DISTINCT FROM l.reasoning_effort
    )"""
    return expression


HOSTED_CONFIG_MATCH: sql = labeler_config_matches("a.labeler_identity")

PIPELINE_POSITIVE_RANGE: sql = """
    j.run_id=r.id AND j.stage='adjudication' AND j.decision AND q.decision
"""

PIPELINE_DIFFERENCE: sql = f"""(
        (jsonb_array_length(a.ranges)>0) IS DISTINCT FROM q.decision
        OR ARRAY(SELECT format('%s:%s', value->>'start',value->>'end')
                 FROM jsonb_array_elements(a.ranges) ORDER BY 1) <>
           ARRAY(SELECT format('%s:%s', j.start_line,j.end_line)
                 FROM questions j WHERE {PIPELINE_POSITIVE_RANGE} ORDER BY 1)
    )
"""

AGENT_PIPELINE_DIFFERENCE: sql = f"""
    (options.agent_id IS NULL OR a.labeler_id=options.agent_id) AND {PIPELINE_DIFFERENCE}
"""


def review_priority():
    def has_conflict(reviewer: str) -> str:
        return " OR ".join(
            f"({FILTERS[issue].predicate.replace('options.reviewer_origin', reviewer)})"
            for issue in ("disagreements", "agent-review-disagreements")
        )

    explicit_agent = " OR ".join(
        has_conflict(f"'{origin}'") for origin in ("mcp", "cli", "api")
    )
    expression: sql = f"""CASE
        WHEN {has_conflict("'human'")} OR {has_conflict("'unattributed'")} THEN 4
        WHEN {explicit_agent} THEN 3 + 0.9 * greatest(
            CASE WHEN f.labeler_identity->>'type'='BOT'
                 THEN (f.labeler_identity->>'confidence')::double precision END,
            (SELECT max((a.labeler_identity->>'confidence')::double precision)
             FROM range_annotations a WHERE a.pair_id=f.id AND a.labeler_identity->>'type'='BOT'), 0
        )
        WHEN ({FILTERS["agent-disagreements"].predicate}) THEN 2 + coalesce((
            SELECT max((a.labeler_identity->>'confidence')::double precision) * 0.9
            FROM agentic_labels a WHERE a.run_id=r.id AND ({AGENT_PIPELINE_DIFFERENCE})
        ),0)
        WHEN ({FILTERS["agent-agent-disagreements"].predicate}) THEN 2
        WHEN q.confidence IS NOT NULL THEN 1 - q.confidence
        ELSE 0 END"""
    return expression


def has_annotation(identity_predicate: str) -> str:
    expression: sql = f"""(
        (f.file_label IS NOT NULL AND coalesce(({identity_predicate.format(identity="f.labeler_identity")}), false))
        OR EXISTS (SELECT 1 FROM range_annotations a WHERE a.pair_id=f.id
            AND ({identity_predicate.format(identity="a.labeler_identity")}))
    )"""
    return expression


HAS_HUMAN: sql = has_annotation("{identity}->>'type'='HUMAN'")
HAS_MCP: sql = has_annotation("{identity}->>'origin'='mcp'")
HAS_HOSTED: sql = """EXISTS (SELECT 1 FROM agentic_labels a WHERE a.run_id=r.id)"""


@dataclass(frozen=True)
class IssueFilter:
    label: str
    predicate: str
    annotations: bool = False
    preferred_sort: str = "relevance"


ALL_FILTER: sql = """TRUE"""
FILE_RANGE_POSITIVES_FILTER: sql = """q.decision AND EXISTS (
        SELECT 1 FROM range_candidates c WHERE c.run_id=r.id)"""
ADJUDICATED_POSITIVES_FILTER: sql = """EXISTS (
        SELECT 1 FROM questions a WHERE a.run_id=r.id AND a.stage='adjudication' AND a.decision)"""
NO_RANGES_FILTER: sql = """q.decision AND r.stage='ready'
        AND NOT EXISTS (SELECT 1 FROM range_candidates c WHERE c.run_id=r.id)"""
ALL_REJECTED_FILTER: sql = """q.decision AND r.stage='ready'
        AND EXISTS (SELECT 1 FROM range_candidates c WHERE c.run_id=r.id)
        AND NOT EXISTS (SELECT 1 FROM questions a WHERE a.run_id=r.id AND a.stage='adjudication' AND a.decision)"""
DISAGREEMENTS_FILTER: sql = f"""(q.decision IS NOT NULL AND f.file_label <> q.decision
        AND {reviewer_matches("f.labeler_identity")}) OR EXISTS (
        SELECT 1 FROM range_annotations a LEFT JOIN questions j
        ON j.run_id=r.id AND j.stage='adjudication' AND j.start_line=a.start_line AND j.end_line=a.end_line
        WHERE a.pair_id=f.id AND {reviewer_matches("a.labeler_identity")} AND (a.decision <> j.decision OR (a.decision AND j.run_id IS NULL)))"""
REJECTED_CANDIDATES_FILTER: sql = """EXISTS (SELECT 1 FROM questions a
        WHERE a.run_id=r.id AND a.stage='adjudication' AND NOT a.decision)"""
UNREVIEWED_FILTER: sql = """(f.file_label IS NULL AND q.decision IS NOT NULL) OR EXISTS (
        SELECT 1 FROM questions a WHERE a.run_id=r.id AND a.stage='adjudication' AND NOT EXISTS (
            SELECT 1 FROM range_annotations l WHERE l.pair_id=f.id
            AND (l.start_line,l.end_line)=(a.start_line,a.end_line)))"""
FAILED_FILTER: sql = """r.stage='failed'"""
LOW_CONFIDENCE_FILTER: sql = """q.confidence <= 0.65"""
AGENT_DISAGREEMENTS_FILTER: sql = f"""r.stage='ready' AND EXISTS (
        SELECT 1 FROM agentic_labels a WHERE a.run_id=r.id AND ({AGENT_PIPELINE_DIFFERENCE})
    )"""
AGENT_REVIEW_DISAGREEMENTS_FILTER: sql = f"""EXISTS (
        SELECT 1 FROM agentic_labels a WHERE a.run_id=r.id
        AND (options.agent_id IS NULL OR a.labeler_id=options.agent_id) AND (
            (f.file_label IS NOT NULL AND f.file_label <> (jsonb_array_length(a.ranges)>0)
             AND {reviewer_matches("f.labeler_identity")})
            OR EXISTS (SELECT 1 FROM range_annotations l WHERE l.pair_id=f.id
                AND {reviewer_matches("l.labeler_identity")} AND l.decision <> (a.ranges @> jsonb_build_array(
                    jsonb_build_object('start',l.start_line,'end',l.end_line))))
        ))"""
AGENT_AGENT_DISAGREEMENTS_FILTER: sql = """EXISTS (
        SELECT 1 FROM agentic_labels a
        JOIN agentic_labels b ON a.run_id=b.run_id AND a.labeler_id<>b.labeler_id
        WHERE a.run_id=r.id AND a.ranges<>b.ranges
        AND (options.agent_id IS NULL OR a.labeler_id=options.agent_id)
        AND (options.peer_id IS NULL OR b.labeler_id=options.peer_id))"""
AGENT_UNLABELED_FILTER: sql = """NOT EXISTS (SELECT 1 FROM agentic_labels a WHERE a.run_id=r.id
        AND (options.agent_id IS NULL OR a.labeler_id=options.agent_id))"""
MCP_WITHOUT_HUMAN_ANNOTATION_FILTER: sql = f"""{HAS_MCP} AND NOT {HAS_HUMAN}"""
HOSTED_WITHOUT_MCP_ANNOTATION_FILTER: sql = f"""{HAS_HOSTED} AND NOT {HAS_MCP}"""


FILTERS = {
    "all": IssueFilter("All traces", ALL_FILTER),
    "has-human-annotation": IssueFilter(
        "Has human annotation", HAS_HUMAN, annotations=True
    ),
    "has-hosted-annotation": IssueFilter(
        "Has hosted agent annotation", HAS_HOSTED, annotations=True
    ),
    "has-mcp-annotation": IssueFilter("Has MCP annotation", HAS_MCP, annotations=True),
    "file-range-positives": IssueFilter(
        "File flagged, ranges suggested",
        FILE_RANGE_POSITIVES_FILTER,
    ),
    "adjudicated-positives": IssueFilter(
        "Pipeline confirmed a range",
        ADJUDICATED_POSITIVES_FILTER,
    ),
    "no-ranges": IssueFilter(
        "File flagged, no ranges found",
        NO_RANGES_FILTER,
    ),
    "all-rejected": IssueFilter(
        "File flagged, all ranges rejected",
        ALL_REJECTED_FILTER,
    ),
    "disagreements": IssueFilter(
        "Annotation disagrees with pipeline",
        DISAGREEMENTS_FILTER,
        annotations=True,
    ),
    "rejected-candidates": IssueFilter(
        "Rejected candidates",
        REJECTED_CANDIDATES_FILTER,
    ),
    "unreviewed": IssueFilter(
        "Decisions awaiting review",
        UNREVIEWED_FILTER,
        annotations=True,
    ),
    "failed": IssueFilter(
        "Processing failed",
        FAILED_FILTER,
    ),
    "low-confidence": IssueFilter(
        "Low file-check confidence",
        LOW_CONFIDENCE_FILTER,
        preferred_sort="confidence-asc",
    ),
    "agent-disagreements": IssueFilter(
        "Agent and pipeline disagree",
        AGENT_DISAGREEMENTS_FILTER,
        annotations=True,
        preferred_sort="confidence-desc",
    ),
    "agent-review-disagreements": IssueFilter(
        "Agent and annotation disagree",
        AGENT_REVIEW_DISAGREEMENTS_FILTER,
        annotations=True,
        preferred_sort="disagreement",
    ),
    "agent-agent-disagreements": IssueFilter(
        "Two agents disagree",
        AGENT_AGENT_DISAGREEMENTS_FILTER,
        annotations=True,
        preferred_sort="disagreement",
    ),
    "agent-unlabeled": IssueFilter(
        "Agent result missing",
        AGENT_UNLABELED_FILTER,
        annotations=True,
    ),
    "mcp-without-human-annotation": IssueFilter(
        "MCP but no human annotation",
        MCP_WITHOUT_HUMAN_ANNOTATION_FILTER,
        annotations=True,
    ),
    "hosted-without-mcp-annotation": IssueFilter(
        "Hosted but no MCP annotation",
        HOSTED_WITHOUT_MCP_ANNOTATION_FILTER,
        annotations=True,
    ),
}

TraceSort = Literal[
    "relevance",
    "newest",
    "confidence-asc",
    "confidence-desc",
    "path",
    "disagreement",
    "active",
]
ANNOTATION_FILTERS = {name for name, issue in FILTERS.items() if issue.annotations}

EvalSplit = Literal["train", "validation", "test"]
ReviewerOrigin = Literal["human", "webapp", "ide", "api", "mcp", "cli", "unattributed"]


class TraceScope(Strict):
    split: EvalSplit | None = Field(
        default=None, description="Stable split assigned from source content."
    )
    key_id: int | None = Field(
        default=None, description="API key ID that submitted the trace."
    )
    project: str | None = Field(default=None, description="Exact client project ID.")
    trace_id: str | None = Field(default=None, description="Exact trace ID.")
    rule: str | None = Field(
        default=None, description="Exact project-relative Markdown rule path."
    )
    rule_version: list[str] = Field(
        default_factory=list,
        max_length=100,
        description="Match any of these rule version IDs.",
    )
    path: str | None = Field(
        default=None,
        max_length=500,
        description="Case-insensitive substring of the file path.",
    )
    source_text: str | None = Field(
        default=None,
        max_length=500,
        description="Case-insensitive substring of the stored source.",
    )
    min_confidence: float | None = Field(
        default=None, ge=0, le=1, description="Minimum pipeline file-check confidence."
    )
    max_confidence: float | None = Field(
        default=None, ge=0, le=1, description="Maximum pipeline file-check confidence."
    )
    limit: int = Field(
        default=20, ge=1, le=100, description="Maximum number of traces per page."
    )
    offset: int = Field(
        default=0, ge=0, description="Number of traces to skip before this page."
    )


class TraceSearch(TraceScope):
    positive_rule_versions_only: bool = Field(
        default=False,
        description="When filtering by rule version, require a positive pipeline file check.",
    )
    summary_only: bool = Field(
        default=False,
        description="Omit snippets and range arrays while retaining verdicts and agent range counts.",
    )
    agent_labeler_id: int | None = Field(
        default=None,
        ge=1,
        description="Use this saved agent labeler for agent comparisons or missing-result checks.",
    )
    peer_labeler_id: int | None = Field(
        default=None,
        ge=1,
        description="Use this second labeler for agent-to-agent comparisons.",
    )
    reviewer_origin: ReviewerOrigin | None = Field(
        default=None,
        description="Limit comparisons to annotations from this source. Use human for any human annotation.",
    )
    issues: list[str] = Field(
        default_factory=list,
        max_length=len(FILTERS),
        description="Issue filters to apply to runs. Supported values are "
        + ", ".join(FILTERS)
        + ".",
    )
    match: Literal["all", "any"] = Field(
        default="all", description="Require all or any issues on the same run."
    )
    sort: TraceSort = Field(
        default="relevance",
        description="Active ranks human, explicit agent, and hosted disagreements, then file uncertainty.",
    )


OPTIONS: sql = """
    WITH options AS (
        SELECT $12::bigint AS agent_id, $13::bigint AS peer_id, $14::text AS reviewer_origin
    )
"""

TRACES: sql = """traces t JOIN projects p ON p.id=t.project_id"""
RUNS: sql = """
    trace_runs tr JOIN runs r ON r.id=tr.run_id JOIN file_rules f ON f.id=r.pair_id
    LEFT JOIN questions q ON q.run_id=r.id AND q.stage='file'
"""
TRACE_SCOPE: sql = """
    ($1::bigint IS NULL OR t.key_id=$1) AND ($2::text IS NULL OR p.name=$2)
    AND ($3::text IS NULL OR t.id=$3)
    AND ($8::text IS NULL OR strpos(lower(t.file_path),lower($8))>0)
"""
SOURCE_SCOPE: sql = """
    ($9::text IS NULL OR EXISTS (
        SELECT 1 FROM texts body WHERE (body.key_id,body.hash)=(f.key_id,f.file_hash)
        AND strpos(lower(body.body),lower($9))>0
    ))
"""


def search_scope(
    search: TraceSearch, *, pipeline_only: bool = False, exclude_test: bool = False
):
    allowed = FILTERS.keys() - ANNOTATION_FILTERS if pipeline_only else FILTERS.keys()
    if any(issue not in allowed for issue in search.issues):
        raise HTTPException(400, "Unknown or unavailable issue filter")
    joiner = " AND " if search.match == "all" else " OR "
    predicate = (
        joiner.join(f"({FILTERS[issue].predicate})" for issue in search.issues)
        or "TRUE"
    )
    rule_match: sql = f"""{RULE_VERSION_ID}=ANY($7::text[])"""
    if search.positive_rule_versions_only:
        rule_match = f"q.decision AND ({rule_match})"
    eligible: sql = f"""($4::text IS NULL OR f.rule_path=$4) AND ({predicate})
        AND ($15::text IS NULL OR ({SPLIT_SQL})=$15)
        AND (cardinality($7::text[])=0 OR ({rule_match}))
        AND ($10::double precision IS NULL OR q.confidence >= $10)
        AND ($11::double precision IS NULL OR q.confidence <= $11)"""
    if exclude_test:
        eligible += f" AND ({SPLIT_SQL}) <> 'test'"
    args = (
        search.key_id,
        search.project,
        search.trace_id,
        search.rule,
        search.limit + 1,
        search.offset,
        search.rule_version,
        search.path,
        search.source_text,
        search.min_confidence,
        search.max_confidence,
        search.agent_labeler_id,
        search.peer_labeler_id,
        search.reviewer_origin,
        search.split,
    )

    return eligible, args


_RUN_IDS = TypeAdapter(list[int])


async def sample_runs(
    conn: Connection,
    search: TraceSearch,
    *,
    labeler_id: int,
    below: float,
    trace_ids: list[str],
    priority_trace_ids: list[str],
    all_on_page: bool,
    harness_version: str,
) -> list[int]:
    eligible, args = search_scope(search)
    rows_query: sql = f"""
        {OPTIONS}
        SELECT r.id
        FROM {TRACES} JOIN ({RUNS}) ON tr.trace_id=t.id
        CROSS JOIN options
        WHERE {TRACE_SCOPE} AND {SOURCE_SCOPE} AND ({eligible})
        AND r.stage='ready' AND q.decision IS NOT NULL
        AND ($17::double precision = 1 OR q.confidence < $17)
        AND (cardinality($18::text[])=0 OR t.id=ANY($18::text[]))
        AND NOT EXISTS (
            SELECT 1 FROM agentic_labels a JOIN agentic_labelers l ON l.id=a.labeler_id
            WHERE a.run_id=r.id AND a.labeler_id=$16 AND {HOSTED_CONFIG_MATCH}
              AND a.labeler_identity->>'harness_version'=$20::text
        )
        AND NOT EXISTS (
            SELECT 1 FROM agent_request_items i JOIN agent_requests j ON j.id=i.request_id
            JOIN agentic_labelers l ON l.id=j.labeler_id
            WHERE i.run_id=r.id AND i.status='pending' AND j.labeler_id=$16
            AND j.reviewer_evaluation IS NULL
            AND {labeler_config_matches("j.labeler")}
            AND j.labeler->>'harness_version'=$20::text
        )
        GROUP BY r.id,q.confidence
        ORDER BY bool_or(t.id=ANY($19::text[])) DESC,q.confidence ASC,r.id
        LIMIT $5 OFFSET $6
    """
    rows = await conn.fetch(
        rows_query,
        *args[:4],
        None if all_on_page else search.limit,
        *args[5:],
        labeler_id,
        below,
        trace_ids,
        priority_trace_ids,
        harness_version,
    )
    return _RUN_IDS.validate_python([row["id"] for row in rows], strict=True)


class TraceSearchRow(Strict):
    id: str
    file_path: str
    created_at: datetime
    key_id: int
    key_name: str
    project: str
    project_id: int
    score: int
    confidence_min: float | None
    confidence_max: float | None
    matching_run_ids: list[int]
    disagreements: int
    review_priority: int | float


async def search_rows(
    conn: Connection,
    search: TraceSearch,
    *,
    pipeline_only: bool = False,
    exclude_test: bool = False,
    before: datetime | None = None,
) -> list[TraceSearchRow]:
    eligible, args = search_scope(
        search, pipeline_only=pipeline_only, exclude_test=exclude_test
    )
    disagreements = (
        "FALSE"
        if pipeline_only or search.sort != "disagreement"
        else " OR ".join(
            f"({FILTERS[name].predicate})"
            for name in (
                "disagreements",
                "agent-disagreements",
                "agent-review-disagreements",
                "agent-agent-disagreements",
            )
        )
    )
    traces_query: sql = f"""
        {OPTIONS}
        SELECT t.id,t.file_path,t.created_at,t.key_id,k.name AS key_name,p.name AS project,p.id AS project_id,
               scored.score,scored.confidence_min,scored.confidence_max,scored.matching_run_ids,scored.disagreements,scored.review_priority
        FROM {TRACES} JOIN api_keys k ON k.id=t.key_id
        CROSS JOIN options
        CROSS JOIN LATERAL (
            SELECT
                max({review_priority() if search.sort == "active" and not pipeline_only else "0"})
                    FILTER (WHERE match.eligible) AS review_priority,
                sum(CASE WHEN q.decision THEN {FILE_POSITIVE_POINTS} ELSE 0 END
                    + {RANGE_POSITIVE_POINTS} * counts.range_positives
                    + {ADJUDICATED_POSITIVE_POINTS} * counts.adjudicated_positives)::bigint AS score,
                min(q.confidence) FILTER (WHERE match.eligible) AS confidence_min,
                max(q.confidence) FILTER (WHERE match.eligible) AS confidence_max,
                count(*) FILTER (WHERE match.eligible AND ({disagreements})) AS disagreements,
                array_agg(r.id ORDER BY r.id) FILTER (WHERE match.eligible) AS matching_run_ids
            FROM {RUNS}
            {RANGE_COUNTS}
            CROSS JOIN LATERAL (SELECT {eligible} AS eligible) match
            WHERE tr.trace_id=t.id
            AND {SOURCE_SCOPE}
        ) scored
        WHERE {TRACE_SCOPE} AND scored.matching_run_ids IS NOT NULL
          AND ($16::timestamptz IS NULL OR t.created_at <= $16)
        ORDER BY {TRACE_SORTS[search.sort].order_by} LIMIT $5 OFFSET $6
        """
    rows = await conn.fetch(traces_query, *args, before)
    return [TraceSearchRow.model_validate(dict(row), strict=True) for row in rows]


Disagreement = Literal["both", "agent-only", "hosted-only"]
AcceleratedSort = Literal["leverage", "confidence-desc", "confidence-asc", "newest"]


class AcceleratedSearch(TraceScope):
    reviewer: Literal["agent", "human"] = Field(
        default="agent",
        description="Find unannotated work for an agent or the human reviewer queue.",
    )
    agent_labeler_id: int | None = Field(default=None, ge=1)
    request_id: int | None = Field(
        default=None,
        ge=1,
        description="Restrict hosted comparisons to completed runs from this request.",
    )
    disagreement: Disagreement | None = Field(
        default=None, description="Restrict human candidates to this disagreement tier."
    )
    sort: AcceleratedSort = Field(
        default="leverage",
        description="Human leverage prioritizes ranges disputed by both agents, then by an explicit agent alone, then by the hosted agent alone. Agent candidates are sorted by descending file-check confidence.",
    )
    limit: int = Field(default=20, ge=1, le=100, description="Maximum candidates.")
    offset: int = Field(default=0, ge=0, description="Number of candidates to skip.")


HOSTED_RESULTS: sql = """
    SELECT a.labeler_id,a.ranges,a.labeler_identity FROM agentic_labels a
    WHERE $16::bigint IS NULL AND a.run_id=r.id
    UNION ALL
    SELECT a.labeler_id,a.ranges,a.labeler_identity FROM requested_reviews a WHERE a.run_id=r.id
"""
# A completed hosted review reports all of its positive spans. An omitted span
# is a negative hosted decision, whereas a missing review has no decision.
RANGE_COMPARISONS: sql = f"""
    CROSS JOIN LATERAL (
        WITH hosted_results AS (
            SELECT * FROM ({HOSTED_RESULTS}) a
            WHERE options.agent_id IS NULL OR a.labeler_id=options.agent_id
        ), pipeline_ranges AS (
            SELECT j.start_line,j.end_line FROM questions j WHERE {PIPELINE_POSITIVE_RANGE}
        ), annotations AS (
            SELECT start_line,end_line,decision,labeler_identity FROM range_annotations
            WHERE pair_id=f.id
        ), spans AS (
            SELECT start_line,end_line FROM pipeline_ranges
            UNION
            SELECT start_line,end_line FROM annotations
            WHERE labeler_identity->>'type'='BOT'
            UNION
            SELECT (bounds->>'start')::int,(bounds->>'end')::int
            FROM hosted_results CROSS JOIN LATERAL jsonb_array_elements(ranges) bounds
        )
        SELECT s.start_line,s.end_line,verdict.pipeline_decision,
               CASE WHEN annotation.labeler_identity->>'type'='BOT'
                    THEN annotation.decision END AS agent_decision,
               annotation.decision IS NOT NULL AS has_annotation,
               hosted.labeler_id,hosted.labeler_name,hosted.trajectory_id,hosted.decision AS hosted_decision
        FROM spans s
        LEFT JOIN annotations annotation USING (start_line,end_line)
        LEFT JOIN pipeline_ranges pipeline USING (start_line,end_line)
        CROSS JOIN LATERAL (SELECT pipeline.start_line IS NOT NULL AS pipeline_decision) verdict
        LEFT JOIN LATERAL (
            SELECT a.labeler_id,a.labeler_identity->>'name' AS labeler_name,
                   a.labeler_identity->>'trajectory_id' AS trajectory_id,
                   result.decision
            FROM hosted_results a
            CROSS JOIN LATERAL (
                SELECT a.ranges @> jsonb_build_array(jsonb_build_object(
                    'start',s.start_line,'end',s.end_line)) AS decision
            ) result
            ORDER BY (result.decision = verdict.pipeline_decision),a.labeler_id
            LIMIT 1
        ) hosted ON TRUE
    ) target
    CROSS JOIN LATERAL (
        SELECT CASE
            WHEN target.agent_decision<>target.pipeline_decision THEN
                CASE WHEN target.hosted_decision<>target.pipeline_decision THEN 'both'
                     ELSE 'agent-only' END
            WHEN target.hosted_decision<>target.pipeline_decision THEN 'hosted-only'
        END AS disagreement
    ) comparison
"""

# Deduplicate human cards by writable annotation target across trace copies and reruns.
ACCELERATED_ORDER_LEVERAGE: sql = """
    leverage DESC, file_confidence DESC NULLS LAST, created_at DESC
"""
ACCELERATED_ORDER_CONFIDENCE_DESC: sql = """
    file_confidence DESC NULLS LAST, leverage DESC, created_at DESC
"""
ACCELERATED_ORDER_CONFIDENCE_ASC: sql = """
    file_confidence ASC NULLS LAST, leverage DESC, created_at DESC
"""
ACCELERATED_ORDER_NEWEST: sql = """
    created_at DESC, leverage DESC, file_confidence DESC NULLS LAST
"""


ACCELERATED_SORTS = {
    "leverage": ACCELERATED_ORDER_LEVERAGE,
    "confidence-desc": ACCELERATED_ORDER_CONFIDENCE_DESC,
    "confidence-asc": ACCELERATED_ORDER_CONFIDENCE_ASC,
    "newest": ACCELERATED_ORDER_NEWEST,
}


class AcceleratedRow(Strict):
    trace_id: str
    file_path: str
    created_at: datetime
    project: str
    rule_id: str
    rule_path: str
    run_id: int
    pair_id: int
    file_confidence: float | None
    start_line: int
    end_line: int
    agent_decision: bool | None
    pipeline_decision: bool
    hosted_labeler_id: int | None
    hosted_labeler_name: str | None
    hosted_trajectory_id: str | None
    hosted_decision: bool | None
    disagreement: Disagreement
    leverage: int


async def accelerated_rows(
    conn: Connection, query: AcceleratedSearch
) -> list[AcceleratedRow]:
    scope = TraceSearch(
        **query.model_dump(include=set(TraceScope.model_fields)),
        agent_labeler_id=query.agent_labeler_id,
    )
    eligible, args = search_scope(scope)
    human = query.reviewer == "human"
    if human:
        where: sql = """(NOT target.has_annotation OR target.agent_decision IS NOT NULL)
            AND (($16::bigint IS NULL AND options.agent_id IS NULL) OR target.labeler_id IS NOT NULL)"""
        partition = "pair_id,start_line,end_line"
        order = ACCELERATED_SORTS[query.sort]
    else:
        hosted_filter: sql = """
            NOT target.has_annotation AND comparison.disagreement='hosted-only'
        """
        where = hosted_filter
        partition = "run_id,start_line,end_line"
        order = ACCELERATED_SORTS["confidence-desc"]
    rows_query: sql = f"""
        {OPTIONS}, requested_reviews AS (
            SELECT i.run_id,j.labeler_id,i.result->'ranges' AS ranges,
                   i.result->'labeler_identity' AS labeler_identity
            FROM agent_request_items i JOIN agent_requests j ON j.id=i.request_id
            WHERE i.request_id=$16::bigint AND i.status='completed' AND i.result ? 'ranges'
              AND j.reviewer_evaluation IS NULL
        ), candidates AS (
            SELECT t.id AS trace_id,t.file_path,t.created_at,p.name AS project,tr.rule_id,
                   f.rule_path,r.id AS run_id,f.id AS pair_id,q.confidence AS file_confidence,
                   (t.id=r.batch_id) AS original_trace,
                   target.start_line,target.end_line,target.agent_decision,target.pipeline_decision,
                   target.labeler_id AS hosted_labeler_id,target.labeler_name AS hosted_labeler_name,
                   target.trajectory_id AS hosted_trajectory_id,target.hosted_decision,comparison.disagreement,
                   CASE comparison.disagreement WHEN 'both' THEN 3 WHEN 'agent-only' THEN 2 ELSE 1 END AS leverage
            FROM {TRACES} JOIN ({RUNS}) ON tr.trace_id=t.id
            CROSS JOIN options
            {RANGE_COMPARISONS}
            WHERE {TRACE_SCOPE} AND {SOURCE_SCOPE} AND ({eligible})
              AND ($16::bigint IS NULL OR r.id IN (SELECT run_id FROM requested_reviews))
              AND r.stage='ready' AND q.decision IS NOT NULL
              AND comparison.disagreement IS NOT NULL AND ({where})
              AND ($17::text IS NULL OR comparison.disagreement=$17)
        ), ranked AS (
            SELECT *,row_number() OVER (
                PARTITION BY {partition}
                ORDER BY leverage DESC,file_confidence DESC NULLS LAST,original_trace DESC,created_at DESC,run_id,trace_id
            ) AS duplicate_rank
            FROM candidates
        )
        SELECT trace_id,file_path,created_at,project,rule_id,rule_path,run_id,pair_id,file_confidence,
               start_line,end_line,agent_decision,pipeline_decision,hosted_labeler_id,hosted_labeler_name,
               hosted_trajectory_id,hosted_decision,disagreement,leverage
        FROM ranked WHERE duplicate_rank=1
        ORDER BY {order},run_id,start_line,end_line,trace_id
        LIMIT $5 OFFSET $6
    """
    rows = await conn.fetch(
        rows_query,
        *args,
        query.request_id,
        query.disagreement if human else None,
    )
    return [AcceleratedRow.model_validate(dict(row), strict=True) for row in rows]
