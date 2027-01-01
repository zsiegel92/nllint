import json
from collections import defaultdict
from collections.abc import AsyncIterator, Sequence
from typing import Any, Literal, NotRequired, TypedDict
from urllib.parse import urlencode

from asyncpg import Record
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field, Json, JsonValue, TypeAdapter

from .agentic import AgentIdentity, StoredAgentLabel
from .auth import Principal, digest_key, mint_key, operator, sign
from .contracts import (
    FileAnnotation,
    HumanIdentity,
    Inheritance,
    KeyName,
    LineRange,
    NewProject,
    RangeAnnotation,
    Strict,
    source_lines,
)
from .db import Connection, notify_work
from .lint import result_ranges
from .range_review import excerpts, insert_first_reviews
from .routing import RoutingEdit
from .services import ReviewServices, principal_for, request_db, services_for
from .settings import Settings
from .sql_annotation_singleton import sql
from .trace_search import (
    ANNOTATION_FILTERS,
    FILTERS,
    RANGE_COUNTS,
    RULE_VERSION_ID,
    SPLIT_SQL,
    TRACE_SORTS,
    AcceleratedSearch,
    EvalSplit,
    ReviewerOrigin,
    TraceSearch,
    TraceSort,
    accelerated_rows,
    search_rows,
)

router = APIRouter(prefix="/api", dependencies=[Depends(operator)])


CELL: sql = f"""
    SELECT r.id AS run_id, r.batch_id, r.stage, r.error, f.id AS pair_id,
           f.file_label, f.labeler_identity::text AS labeler_identity, f.rule_path, f.file_hash, f.rule_hash, tr.rule_id,
           tr.trace_id, {RULE_VERSION_ID} AS rule_version, {SPLIT_SQL} AS split,
           q.decision AS file_decision, q.confidence AS file_confidence,
           EXISTS (SELECT 1 FROM questions discovery
                   WHERE discovery.run_id=r.id AND discovery.stage='ranges') AS ranges_checked
    FROM trace_runs tr JOIN runs r ON r.id=tr.run_id
    JOIN file_rules f ON f.id=r.pair_id
    LEFT JOIN questions q ON q.run_id=r.id AND q.stage='file'
"""


@router.get("/keys")
async def keys(request: Request):
    async with request_db(request, readonly=True) as conn:
        select_api_keys: sql = """
            SELECT id,name,prefix,created_at,revoked_at FROM api_keys ORDER BY created_at DESC
        """
        return [dict(row) for row in await conn.fetch(select_api_keys)]


@router.post("/keys", status_code=201)
async def create_key(body: KeyName, request: Request):
    async with request_db(request) as conn:
        secret = mint_key()
        row_query: sql = """
            INSERT INTO api_keys(name,digest,prefix) VALUES ($1,$2,$3) RETURNING id,name,prefix,created_at
        """
        row = await conn.fetchrow(
            row_query,
            body.name,
            digest_key(secret),
            secret[:14],
        )
        assert row is not None  # INSERT ... RETURNING
        return {**dict(row), "secret": secret}


@router.delete("/keys/{key_id}", status_code=204)
async def revoke_key(key_id: int, request: Request):
    async with request_db(request) as conn:
        update_api_keys: sql = """
            UPDATE api_keys SET revoked_at=coalesce(revoked_at,now()) WHERE id=$1
        """
        _ = await conn.execute(
            update_api_keys,
            key_id,
        )


@router.get("/projects")
async def projects(request: Request, key_id: int | None = None):
    return await list_projects(
        principal_for(request), services_for(request.app), key_id
    )


async def list_projects(
    principal: Principal, services: ReviewServices, key_id: int | None = None
):
    async with services.db.tenant(principal.user_id, readonly=True) as conn:
        select_projects: sql = """
            SELECT p.name,p.id,parent.name AS parent, coalesce(r.rules,0) AS rules,
                   coalesce(t.requests,0) AS requests
            FROM projects p LEFT JOIN projects parent ON p.parent_id=parent.id
            LEFT JOIN (
                SELECT project_id, count(DISTINCT rule_path)::int AS rules
                FROM file_rules WHERE $1::bigint IS NULL OR key_id=$1 GROUP BY project_id
            ) r ON r.project_id=p.id
            LEFT JOIN (
                SELECT project_id, count(*) AS requests
                FROM traces WHERE $1::bigint IS NULL OR key_id=$1 GROUP BY project_id
            ) t ON t.project_id=p.id
            WHERE $1::bigint IS NULL OR t.requests IS NOT NULL ORDER BY p.name
        """
        return [
            dict(row)
            for row in await conn.fetch(
                select_projects,
                key_id,
            )
        ]


@router.post("/projects", status_code=201)
async def create_project(body: NewProject, request: Request):
    async with request_db(request) as conn:
        project_query: sql = """
            INSERT INTO projects(name) VALUES ($1) ON CONFLICT DO NOTHING RETURNING id,name
        """
        project = await conn.fetchrow(
            project_query,
            body.name,
        )
        if project is None:
            raise HTTPException(409, "A project with this name already exists")
    return {**dict(project), "parent": None, "rules": 0, "requests": 0}


@router.put("/projects/{project_id}/inheritance", status_code=204)
async def inheritance(project_id: int, body: Inheritance, request: Request):
    async with request_db(request) as conn:
        pg_advisory_xact_lock_query: sql = """SELECT pg_advisory_xact_lock(160307, 0)"""
        _ = await conn.execute(pg_advisory_xact_lock_query)
        parent_id = None
        if body.parent:
            parent_id_query: sql = """SELECT id FROM projects WHERE name=$1"""
            parent_id = await conn.fetchval(parent_id_query, body.parent)
            if parent_id is None:
                raise HTTPException(404, "Parent project not found")
            cycle_query: sql = """
                WITH RECURSIVE ancestors AS (
                    SELECT id,parent_id FROM projects WHERE id=$1
                    UNION ALL SELECT p.id,p.parent_id FROM ancestors a JOIN projects p ON p.id=a.parent_id
                ) SELECT EXISTS(SELECT 1 FROM ancestors WHERE id=$2)
            """
            cycle = await conn.fetchval(
                cycle_query,
                parent_id,
                project_id,
            )
            if cycle:
                raise HTTPException(409, "Inheritance would create a cycle")
        result_query: sql = """UPDATE projects SET parent_id=$2 WHERE id=$1"""
        result = await conn.execute(result_query, project_id, parent_id)
        if result == "UPDATE 0":
            raise HTTPException(404, "Project not found")


@router.get("/projects/{project_id}/routing")
async def provider_routing(project_id: int, request: Request):
    async with request_db(request, readonly=True) as conn:
        project_query: sql = """SELECT routing FROM projects WHERE id=$1"""
        project = await conn.fetchrow(project_query, project_id)
        if project is None:
            raise HTTPException(404, "Project not found")
    routing = services_for(request.app).routing
    return routing.view(project["routing"])


@router.put("/projects/{project_id}/routing")
async def update_routing(project_id: int, body: RoutingEdit, request: Request):
    routing = services_for(request.app).routing
    async with request_db(request) as conn:
        project_query: sql = """SELECT routing FROM projects WHERE id=$1 FOR UPDATE"""
        project = await conn.fetchrow(project_query, project_id)
        if project is None:
            raise HTTPException(404, "Project not found")
        updated = routing.update(project["routing"], body)
        effective = routing.effective(updated)
        _ = await routing.snapshot(
            conn, project_id, routing.version(effective), effective
        )
        update_projects: sql = """UPDATE projects SET routing=$2 WHERE id=$1"""
        _ = await conn.execute(update_projects, project_id, updated)
    return routing.view(updated)


@router.get("/history")
async def history(project_id: int, rule: str, request: Request):
    async with request_db(request, readonly=True) as conn:
        select_projects: sql = """
            WITH RECURSIVE lineage AS (
                SELECT id,parent_id,name FROM projects WHERE id=$1
                UNION ALL SELECT p.id,p.parent_id,p.name FROM lineage l JOIN projects p ON p.id=l.parent_id
            )
            SELECT l.name AS project, f.rule_path, f.rule_hash, x.body AS rule,
                   min(t.created_at) AS first_seen, max(t.created_at) AS last_seen
            FROM lineage l JOIN file_rules f ON f.project_id=l.id
            JOIN texts x ON (x.key_id,x.hash)=(f.key_id,f.rule_hash)
            JOIN runs r ON r.pair_id=f.id JOIN traces t ON t.id=r.batch_id
            WHERE f.rule_path=$2 GROUP BY l.name,f.rule_path,f.rule_hash,x.body
            ORDER BY first_seen DESC
        """
        return [
            dict(row)
            for row in await conn.fetch(
                select_projects,
                project_id,
                rule,
            )
        ]


@router.get("/rules")
async def rules(
    request: Request,
    key_id: int | None = None,
    project: str | None = None,
    trace_id: str | None = None,
    search: str = Query("", max_length=200),
    rule_version: list[str] = Query(default=[], max_length=100),
):
    async with request_db(request, readonly=True) as conn:
        rows_query: sql = f"""
            WITH versions AS (
                SELECT DISTINCT r.id AS run_id, {RULE_VERSION_ID} AS id,
                       tr.rule_id AS name,f.rule_path AS path,f.rule_hash AS hash,p.name AS project
                FROM trace_runs tr JOIN runs r ON r.id=tr.run_id
                JOIN file_rules f ON f.id=r.pair_id JOIN projects p ON p.id=f.project_id
                WHERE ($1::bigint IS NULL OR f.key_id=$1) AND ($2::text IS NULL OR p.name=$2)
                AND ($3::text IS NULL OR tr.trace_id=$3)
            ), picked AS (
                SELECT id,name,path,hash,project FROM versions
                WHERE strpos(lower(name),lower($4)) > 0 OR id=ANY($5::text[])
                OR $4='' OR strpos(lower(path),lower($4)) > 0
                GROUP BY id,name,path,hash,project
                ORDER BY id=ANY($5::text[]) DESC,name,path,project,hash
                LIMIT 60 + cardinality($5::text[])
            )
            SELECT p.id,p.name,p.path,p.hash,p.project,
                   count(*) FILTER (WHERE q.decision)::int AS file_positives,
                   sum(counts.range_positives)::int AS range_positives,
                   sum(counts.adjudicated_positives)::int AS adjudicated_positives
            FROM picked p JOIN versions v ON v.id=p.id JOIN runs r ON r.id=v.run_id
            LEFT JOIN questions q ON q.run_id=r.id AND q.stage='file'
            {RANGE_COUNTS}
            GROUP BY p.id,p.name,p.path,p.hash,p.project
            ORDER BY p.id=ANY($5::text[]) DESC,p.name,p.path,p.project,p.hash
        """
        rows = await conn.fetch(
            rows_query,
            key_id,
            project,
            trace_id,
            search.strip(),
            rule_version,
        )
    return [dict(row) for row in rows]


@router.get("/trace-search-options")
async def trace_search_options():
    return {
        "issues": [
            {"value": name, "label": issue.label, "preferredSort": issue.preferred_sort}
            for name, issue in FILTERS.items()
            if name != "all"
        ],
        "sorts": [
            {"value": name, "label": sort.label} for name, sort in TRACE_SORTS.items()
        ],
    }


@router.get("/traces")
async def traces(
    request: Request,
    key_id: int | None = None,
    project: str | None = None,
    trace_id: str | None = None,
    rule: str | None = None,
    issue: str = "all",
    sort: TraceSort = "relevance",
    rule_version: list[str] = Query(default=[], max_length=100),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    path: str | None = Query(None, max_length=500),
    source_text: str | None = Query(None, max_length=500),
    min_confidence: float | None = Query(None, ge=0, le=1),
    max_confidence: float | None = Query(None, ge=0, le=1),
    agent_labeler_id: int | None = Query(None, ge=1),
    peer_labeler_id: int | None = Query(None, ge=1),
    reviewer_origin: ReviewerOrigin | None = None,
    split: EvalSplit | None = None,
    extra_issue: list[str] = Query(default=[], max_length=10),
    match: Literal["all", "any"] = "all",
):
    return await search_traces(
        TraceSearch(
            key_id=key_id,
            project=project,
            trace_id=trace_id,
            rule=rule,
            positive_rule_versions_only=issue
            not in {"low-confidence", *ANNOTATION_FILTERS}
            and min_confidence is None
            and max_confidence is None
            and not extra_issue,
            issues=([issue] if issue != "all" else []) + extra_issue,
            path=path,
            source_text=source_text,
            min_confidence=min_confidence,
            max_confidence=max_confidence,
            agent_labeler_id=agent_labeler_id,
            peer_labeler_id=peer_labeler_id,
            reviewer_origin=reviewer_origin,
            split=split,
            match=match,
            sort=sort,
            rule_version=rule_version,
            limit=limit,
            offset=offset,
        ),
        request,
    )


@router.post("/traces/search")
async def search_traces(body: TraceSearch, request: Request):
    return await find_traces(body, principal_for(request), services_for(request.app))


async def find_traces(
    body: TraceSearch, principal: Principal, services: ReviewServices
):
    limit = body.limit
    rule = body.rule
    async with services.db.tenant(principal.user_id, readonly=True) as conn:
        rows = await search_rows(conn, body)
        page = rows[:limit]
        cells_query: sql = f"""
            {CELL} WHERE tr.trace_id=ANY($1::text[]) AND ($2::text IS NULL OR f.rule_path=$2)
            ORDER BY f.rule_path
        """
        cells = await conn.fetch(
            cells_query,
            [row.id for row in page],
            rule,
        )
        ranges: defaultdict[int, list[ReviewRange]] = (
            defaultdict(list)
            if body.summary_only
            else await review_ranges(conn, list({row["run_id"] for row in cells}))
        )
        labels = await agent_labels(
            conn, [cell["run_id"] for cell in cells], summary_only=body.summary_only
        )
        with_ranges = {row["pair_id"] for row in cells if ranges.get(row["run_id"])}
        sources_query: sql = """
            SELECT f.id,x.body FROM file_rules f JOIN texts x ON (x.key_id,x.hash)=(f.key_id,f.file_hash)
            WHERE f.id=ANY($1::bigint[])
        """
        sources = await conn.fetch(
            sources_query,
            list(with_ranges),
        )
        lines_by_pair = {
            record["id"]: source_lines(record["body"]) for record in sources
        }
        for cell in cells:
            for region in ranges.get(cell["run_id"], [])[:8]:
                if "preview" not in region:
                    lines = lines_by_pair[cell["pair_id"]]
                    preview = "\n".join(
                        line[:500]
                        for line in lines[
                            region["start"] - 1 : min(
                                region["end"], region["start"] + 4
                            )
                        ]
                    )
                    region["preview"] = preview[:500]
    by_trace: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for cell in cells:
        by_trace[cell["trace_id"]].append(
            {**review_cell(cell, labels), "ranges": ranges[cell["run_id"]]}
        )
    return {
        "traces": [{**row.model_dump(), "cells": by_trace[row.id]} for row in page],
        "more": len(rows) > limit,
    }


@router.post("/accelerated-annotation/search")
async def search_accelerated(body: AcceleratedSearch, request: Request):
    return await find_accelerated(
        body, principal_for(request), services_for(request.app)
    )


async def find_accelerated(
    body: AcceleratedSearch, principal: Principal, services: ReviewServices
):
    async with services.db.tenant(principal.user_id, readonly=True) as conn:
        rows = await accelerated_rows(conn, body)
    return {
        "candidates": [
            {**row.model_dump(), "created_at": row.created_at.isoformat()}
            for row in rows[: body.limit]
        ],
        "more": len(rows) > body.limit,
        **(
            {
                "human_review_url": human_review_url(
                    services.settings, project=body.project, request_id=body.request_id
                )
            }
            if body.reviewer == "human"
            else {}
        ),
    }


def human_review_url(
    settings: Settings, *, project: str | None = None, request_id: int | None = None
):
    origin = settings.nllint_dev_ui_url or settings.nllint_app_url
    scope: dict[str, str] = {}
    if project is not None:
        scope["project"] = project
    if request_id is not None:
        scope["agentRequest"] = str(request_id)
    query = "?" + urlencode(scope) if scope else ""
    return f"{origin.rstrip('/')}/accelerated-annotation{query}"


@router.get("/traces/{trace_id}/source")
async def trace_source(trace_id: str, request: Request):
    return await read_source(
        trace_id, principal_for(request), services_for(request.app)
    )


async def read_source(trace_id: str, principal: Principal, services: ReviewServices):
    async with services.db.tenant(principal.user_id, readonly=True) as conn:
        row_query: sql = """
            SELECT t.file_path, s.body AS source
            FROM traces t
            JOIN LATERAL (
                SELECT DISTINCT f.key_id, f.file_hash
                FROM trace_runs tr JOIN runs r ON r.id=tr.run_id
                JOIN file_rules f ON f.id=r.pair_id WHERE tr.trace_id=t.id
            ) file ON true
            JOIN texts s ON (s.key_id,s.hash)=(file.key_id,file.file_hash)
            WHERE t.id=$1
        """
        row = await conn.fetchrow(
            row_query,
            trace_id,
        )
        if row is None:
            raise HTTPException(404, "Trace not found")
    return {"file_path": row["file_path"], "source": row["source"]}


class ReviewRange(TypedDict):
    start: int
    end: int
    model_decision: bool | None
    confidence: float | None
    annotation: bool | None
    labeler_identity: dict[str, JsonValue] | None
    candidate: bool
    preview: NotRequired[str]


async def review_ranges(
    conn: Connection, ids: Sequence[int]
) -> defaultdict[int, list[ReviewRange]]:
    rows_query: sql = """
        SELECT r.id AS run_id, details.*
        FROM runs r CROSS JOIN LATERAL (
            SELECT coalesce(c.start_line,l.start_line) AS start,
                   coalesce(c.end_line,l.end_line) AS end,
                   q.decision AS model_decision,q.confidence,
                   l.decision AS annotation, l.labeler_identity::text AS labeler_identity, c.run_id IS NOT NULL AS candidate
            FROM (SELECT * FROM range_candidates WHERE run_id=r.id) c
            FULL JOIN (SELECT * FROM range_annotations WHERE pair_id=r.pair_id) l USING (start_line,end_line)
            LEFT JOIN questions q ON q.run_id=r.id AND q.stage='adjudication'
            AND (q.start_line,q.end_line)=(c.start_line,c.end_line)
        ) details WHERE r.id=ANY($1::bigint[])
        ORDER BY details.start,details.end
    """
    rows = await conn.fetch(
        rows_query,
        ids,
    )
    by_run: defaultdict[int, list[ReviewRange]] = defaultdict(list)
    for row in rows:
        by_run[row["run_id"]].append(
            {
                "start": row["start"],
                "end": row["end"],
                "model_decision": row["model_decision"],
                "confidence": row["confidence"],
                "annotation": row["annotation"],
                "labeler_identity": decode_identity(row["labeler_identity"]),
                "candidate": row["candidate"],
            }
        )
    return by_run


@router.get("/runs/{run_id}")
async def detail(run_id: int, request: Request):
    return await read_run(run_id, principal_for(request), services_for(request.app))


async def read_run(run_id: int, principal: Principal, services: ReviewServices):
    return await run_evidence(principal, services, run_id=run_id)


@router.post("/pairs/{pair_id}/issue")
async def issue(
    pair_id: int, span: LineRange, request: Request, run_id: int | None = None
):
    return await read_issue(
        pair_id, span, principal_for(request), services_for(request.app), run_id=run_id
    )


async def read_issue(
    pair_id: int,
    span: LineRange,
    principal: Principal,
    services: ReviewServices,
    *,
    run_id: int | None = None,
):
    return await run_evidence(
        principal, services, pair_id=pair_id, span=span, run_id=run_id
    )


async def run_evidence(
    principal: Principal,
    services: ReviewServices,
    *,
    run_id: int | None = None,
    pair_id: int | None = None,
    span: LineRange | None = None,
    spans: Sequence[LineRange] = (),
):
    requested = [span] if span else spans
    async with services.db.tenant(principal.user_id, readonly=True) as conn:
        row_query: sql = f"""
            {CELL}
            WHERE tr.trace_id=r.batch_id
            AND r.id=coalesce($1, (
                SELECT id FROM runs WHERE pair_id=$2
                ORDER BY (stage='ready') DESC, id DESC LIMIT 1
            ))
            AND ($2::bigint IS NULL OR f.id=$2)
        """
        row = await conn.fetchrow(
            row_query,
            run_id,
            pair_id,
        )
        if not row:
            raise HTTPException(404, "Run not found for the requested review target")
        selected_run: int = row["run_id"]
        source_query: sql = """
            SELECT x.body AS source,y.body AS rule,f.file_path
            FROM file_rules f JOIN texts x ON (x.key_id,x.hash)=(f.key_id,f.file_hash)
            JOIN texts y ON (y.key_id,y.hash)=(f.key_id,f.rule_hash) WHERE f.id=$1
        """
        source = await conn.fetchrow(
            source_query,
            row["pair_id"],
        )
        if source is None:
            raise HTTPException(404, "Stored source not found")
        automatic_query: sql = """SELECT j.id AS request_id,j.labeler->>'name' AS agent,i.status,
                      CASE WHEN j.trigger_candidates IS NULL THEN 'file' ELSE 'instance' END AS kind,
                      i.result->>'error' AS error,(i.result->'decisions')::text AS decisions
               FROM agent_requests j JOIN agent_request_items i ON i.request_id=j.id
               WHERE j.trigger_run_id=$1"""
        automatic = await conn.fetchrow(
            automatic_query,
            selected_run,
        )
        ranges = (await review_ranges(conn, [selected_run]))[selected_run]
        labels = await agent_labels(conn, [selected_run], summary_only=bool(requested))
        effective = (await result_ranges(conn, [selected_run])).get(selected_run, [])
    evidence = dict(source)
    if requested:
        issues = excerpts(evidence.pop("source"), requested)
        if span:
            evidence.update(issues[0])
        else:
            evidence["issues"] = issues

        def overlaps(start: int, end: int) -> bool:
            return any(end >= item.start and start <= item.end for item in requested)

        ranges = [r for r in ranges if overlaps(r["start"], r["end"])]
        effective = [r for r in effective if overlaps(r.start, r.end)]
    settings = services.settings
    trace = services.providers.trace_id(row["batch_id"])
    langfuse_url = None
    if settings.langfuse_project_id:
        langfuse_url = f"{settings.langfuse_base_url.rstrip('/')}/project/{settings.langfuse_project_id}/traces/{trace}"
    return {
        **review_cell(row, labels),
        **evidence,
        "automatic_review": {
            **dict(automatic),
            "decisions": json.loads(automatic["decisions"] or "[]"),
        }
        if automatic
        else None,
        "ranges": ranges,
        "effective_ranges": [region.model_dump() for region in effective],
        "langfuse_url": langfuse_url,
    }


@router.get("/runs/{run_id}/provider-requests")
async def provider_requests(run_id: int, request: Request):
    async with request_db(request, readonly=True) as conn:
        snapshot_query: sql = """
            SELECT v.id,v.version,v.routing FROM runs r
            JOIN provider_versions v ON v.id=r.provider_version_id
            WHERE r.id=$1
        """
        snapshot = await conn.fetchrow(
            snapshot_query,
            run_id,
        )
        if snapshot is None:
            raise HTTPException(404, "Run not found")
        rows_query: sql = """
            SELECT p.id,p.provider_version_id,p.stage,p.started_at,p.question_count,
                   p.request_options, NOT (p.run_ids @> ARRAY[$1::bigint]) AS reused,
                   o.finished_at,o.http_status,o.transport_error,o.upstream_request_id,
                   o.resolved_model,o.resolved_service_tier,o.usage
            FROM provider_requests p
            LEFT JOIN provider_request_results o ON o.request_id=p.id
            WHERE p.run_ids @> ARRAY[$1::bigint] OR p.id IN (
                SELECT provider_request_id FROM questions WHERE run_id=$1
            )
            ORDER BY p.started_at,p.id
        """
        rows = await conn.fetch(
            rows_query,
            run_id,
        )
    settings = services_for(request.app).routing.decode(snapshot["routing"])
    requests = [
        {
            **dict(row),
            "request_options": json.loads(row["request_options"]),
            "usage": json.loads(row["usage"]) if row["usage"] is not None else None,
        }
        for row in rows
    ]
    return {
        "settings_version_id": snapshot["id"],
        "settings_version": snapshot["version"],
        "settings": settings.model_dump(
            mode="json",
            include={
                "decision": {"base_url", "model"},
                "ranges": {"base_url", "model", "service_tier"},
            },
            exclude_unset=True,
        ),
        "requests": requests,
    }


class ReviewPair(Strict):
    id: int
    key_id: int
    project_id: int
    file_hash: str
    file_label: bool | None
    labeler_identity: str | None


async def lock_pair(conn: Connection, pair_id: int) -> ReviewPair:
    lock_stream: sql = """
        SELECT 1 FROM streams s JOIN file_rules f USING (key_id,project_id)
        WHERE f.id=$1 FOR UPDATE OF s
    """
    _ = await conn.execute(lock_stream, pair_id)
    # Read labels in a new statement after any previous writer commits.
    locked_pair_query: sql = """
        SELECT id,key_id,project_id,file_hash,file_label,labeler_identity
        FROM file_rules WHERE id=$1
    """
    row = await conn.fetchrow(
        locked_pair_query,
        pair_id,
    )
    if row is None:
        raise HTTPException(404, "File–rule pair not found")
    return ReviewPair.model_validate(dict(row), strict=True)


async def revision(conn: Connection, pair: ReviewPair) -> None:
    update_revision: sql = """
        WITH advanced AS (
            UPDATE streams SET cursor=cursor+1 WHERE key_id=$1 AND project_id=$2 RETURNING cursor
        )
        UPDATE file_rules SET revision=advanced.cursor FROM advanced WHERE id=$3
    """
    _ = await conn.execute(update_revision, pair.key_id, pair.project_id, pair.id)


_IDENTITY_JSON = TypeAdapter(dict[str, JsonValue] | None)


def decode_identity(raw: str | None) -> dict[str, JsonValue] | None:
    return _IDENTITY_JSON.validate_json(raw) if raw is not None else None


class TrainingAgentLabel(Strict):
    labeler_id: int
    ranges: list[LineRange]
    labeler_identity: AgentIdentity
    range_count: int
    violates: bool


async def agent_labels(
    conn: Connection, ids: Sequence[int], *, summary_only: bool = False
):
    labels: defaultdict[int, list[TrainingAgentLabel]] = defaultdict(list)
    select_agentic_labels: sql = """
        SELECT run_id,labeler_id,ranges::text,labeler_identity::text
        FROM agentic_labels WHERE run_id=ANY($1::bigint[]) ORDER BY labeler_id
    """
    for row in await conn.fetch(
        select_agentic_labels,
        ids,
    ):
        label = StoredAgentLabel.model_validate(
            {"ranges": row["ranges"], "labeler_identity": row["labeler_identity"]},
            strict=True,
        )
        identity = label.labeler_identity
        if summary_only:
            identity = AgentIdentity.model_validate(
                identity.model_dump(exclude_unset=True, exclude={"instructions"})
            )
        labels[row["run_id"]].append(
            TrainingAgentLabel(
                labeler_id=row["labeler_id"],
                ranges=[] if summary_only else label.ranges,
                labeler_identity=identity,
                range_count=len(label.ranges),
                violates=bool(label.ranges),
            )
        )
    return labels


def review_cell(
    row: Record, labels: defaultdict[int, list[TrainingAgentLabel]]
) -> dict[str, Any]:
    return {
        **dict(row),
        "labeler_identity": decode_identity(row["labeler_identity"]),
        "agentic_labels": [
            label.model_dump(mode="json", exclude_unset=True)
            for label in labels[row["run_id"]]
        ],
    }


def annotation_kind(
    principal: Principal, body: FileAnnotation | RangeAnnotation
) -> Literal["BOT", "HUMAN"]:
    if body.labeler_type:
        return body.labeler_type
    if body.labeler_identity:
        return body.labeler_identity.type
    return "HUMAN" if principal.origin == "webapp" else "BOT"


def protect_annotation(raw: str | None) -> None:
    identity = decode_identity(raw)
    if identity is None or identity.get("type") != "BOT":
        raise HTTPException(
            409, "A bot cannot replace or clear a human or unattributed annotation"
        )


def check_agent_decision(
    expected: bool | None, current: bool | None, raw: str | None
) -> None:
    if expected is None:
        return
    identity = decode_identity(raw) or {}
    if current != expected or identity.get("type") != "BOT":
        raise HTTPException(
            409, "The agent annotation changed. Refresh the review queue."
        )


def annotation_identity(
    principal: Principal,
    settings: Settings,
    body: FileAnnotation | RangeAnnotation,
    target: Sequence[str | int],
    kind: Literal["BOT", "HUMAN"],
) -> str | None:
    identity = body.labeler_identity
    user_id = principal.user_id
    if (
        isinstance(identity, HumanIdentity)
        and kind == "HUMAN"
        and identity.user_id not in (None, user_id)
    ):
        raise HTTPException(422, "The human labeler must be the authenticated user")
    if body.decision is None:
        return None
    data: dict[str, JsonValue] = (
        identity.model_dump(exclude_none=True) if identity else {"type": kind}
    )
    if principal.key_id is not None:
        data["key_id"] = principal.key_id
    data["origin"] = "api" if principal.origin == "webapp" else principal.origin
    if kind == "HUMAN":
        data["user_id"] = user_id
        if principal.origin == "webapp":
            data["origin"] = "webapp"
            data["signature"] = sign(
                json.dumps([user_id, target, body.decision]),
                "human-labeled-via-webapp",
                settings,
            )
    return json.dumps(data)


async def record_annotation(
    conn: Connection,
    principal: Principal,
    pair_id: int,
    decision: bool | None,
    labeler: str | None,
    kind: Literal["BOT", "HUMAN"],
    start: int | None = None,
    end: int | None = None,
):
    if labeler is None:
        labeler = json.dumps(
            {
                "type": kind,
                "origin": principal.origin,
                "user_id": principal.user_id,
                **(
                    {"key_id": principal.key_id} if principal.key_id is not None else {}
                ),
            }
        )
    insert_annotation_history: sql = """
        INSERT INTO annotation_history(pair_id,start_line,end_line,decision,labeler_identity)
        VALUES ($1,$2,$3,$4,$5::jsonb)
    """
    _ = await conn.execute(
        insert_annotation_history,
        pair_id,
        start,
        end,
        decision,
        labeler,
    )


async def annotation_history(
    pair_id: int,
    principal: Principal,
    services: ReviewServices,
    limit: int = 30,
    offset: int = 0,
):
    async with services.db.tenant(principal.user_id, readonly=True) as conn:
        rows_query: sql = """
            SELECT id,start_line AS start,end_line AS end,decision,labeler_identity::text,created_at
            FROM annotation_history WHERE pair_id=$1 ORDER BY id DESC LIMIT $2 OFFSET $3
        """
        rows = await conn.fetch(
            rows_query,
            pair_id,
            limit + 1,
            offset,
        )
    return {
        "events": [
            {**dict(row), "labeler_identity": decode_identity(row["labeler_identity"])}
            for row in rows[:limit]
        ],
        "more": len(rows) > limit,
    }


@router.get("/pairs/{pair_id}/history")
async def recent_annotations(
    pair_id: int,
    request: Request,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    return await annotation_history(
        pair_id,
        principal_for(request),
        services_for(request.app),
        limit,
        offset,
    )


@router.put("/pairs/{pair_id}/file")
async def annotate_file(pair_id: int, body: FileAnnotation, request: Request):
    return await write_file_annotation(
        pair_id, body, principal_for(request), services_for(request.app)
    )


async def write_file_annotation(
    pair_id: int, body: FileAnnotation, principal: Principal, services: ReviewServices
):
    settings = services.settings
    kind = annotation_kind(principal, body)
    labeler = annotation_identity(principal, settings, body, ["file", pair_id], kind)
    async with services.db.tenant(principal.user_id) as conn:
        pair = await lock_pair(conn, pair_id)
        check_agent_decision(
            body.expected_agent_decision, pair.file_label, pair.labeler_identity
        )
        if kind == "BOT":
            if pair.file_label is not None:
                protect_annotation(pair.labeler_identity)
            select_range_annotations: sql = """
                SELECT EXISTS (SELECT 1 FROM range_annotations
                    WHERE pair_id=$1 AND decision
                    AND labeler_identity->>'type' IS DISTINCT FROM 'BOT')
            """
            if body.decision is False and await conn.fetchval(
                select_range_annotations,
                pair_id,
            ):
                raise HTTPException(
                    409,
                    "A negative bot file label would suppress an accepted human or unattributed range",
                )
        if body.reject_all and body.decision is not False:
            raise HTTPException(
                400, "Rejecting all ranges requires a negative file label"
            )
        lock_runs: sql = """
            SELECT id FROM runs WHERE pair_id=$1 ORDER BY id FOR UPDATE
        """
        _ = await conn.execute(lock_runs, pair_id)
        project_settings_query: sql = """SELECT routing FROM projects WHERE id=$1"""
        project_settings = await conn.fetchval(project_settings_query, pair.project_id)
        routing = services.routing
        version = routing.version(routing.effective(project_settings))
        changed = pair.file_label != body.decision or decode_identity(
            pair.labeler_identity
        ) != decode_identity(labeler)
        if changed:
            update_file_rules: sql = """
                UPDATE file_rules SET file_label=$2,file_labeled_at=now(),force_requested=false,labeler_identity=$3::jsonb WHERE id=$1
            """
            _ = await conn.execute(
                update_file_rules,
                pair_id,
                body.decision,
                labeler,
            )
            await record_annotation(
                conn, principal, pair_id, body.decision, labeler, kind
            )
            if body.decision:
                await schedule(
                    conn, pair_id, version, settings.nllint_annotation_delay_seconds
                )
                if body.run_id:
                    observed_version_query: sql = """
                        SELECT version FROM runs WHERE id=$1 AND pair_id=$2
                    """
                    observed_version = await conn.fetchval(
                        observed_version_query,
                        body.run_id,
                        pair_id,
                    )
                    if observed_version and observed_version != version:
                        await schedule(
                            conn,
                            pair_id,
                            observed_version,
                            settings.nllint_annotation_delay_seconds,
                        )
            else:
                update_runs: sql = """
                    UPDATE runs r SET stage='ready',attempts=0,error=NULL
                    WHERE pair_id=$1 AND stage='ranges' AND EXISTS (
                        SELECT 1 FROM questions q WHERE q.run_id=r.id AND q.stage='file' AND NOT q.decision
                    )
                """
                _ = await conn.execute(
                    update_runs,
                    pair_id,
                )
        if body.reject_all:
            candidates_query: sql = """
                SELECT c.start_line,c.end_line,a.labeler_identity,a.decision
                FROM runs r JOIN range_candidates c ON c.run_id=r.id
                LEFT JOIN range_annotations a
                  ON (a.pair_id,a.start_line,a.end_line)=(r.pair_id,c.start_line,c.end_line)
                WHERE r.pair_id=$1
                AND (r.id=$2::bigint OR ($2::bigint IS NULL AND r.version=$3))
            """
            candidates = await conn.fetch(
                candidates_query,
                pair_id,
                body.run_id,
                version,
            )
            if kind == "BOT":
                for candidate in candidates:
                    if candidate["decision"] is not None:
                        protect_annotation(candidate["labeler_identity"])
            for row in candidates:
                start, end = row["start_line"], row["end_line"]
                range_labeler = annotation_identity(
                    principal, settings, body, ["range", pair_id, start, end], kind
                )
                if row["decision"] is False and decode_identity(
                    row["labeler_identity"]
                ) == decode_identity(range_labeler):
                    continue
                insert_range_annotations: sql = """
                    INSERT INTO range_annotations(pair_id,start_line,end_line,decision,labeler_identity)
                    VALUES ($1,$2,$3,false,$4::jsonb)
                    ON CONFLICT (pair_id,start_line,end_line) DO UPDATE
                    SET decision=false,updated_at=now(),labeler_identity=EXCLUDED.labeler_identity
                """
                _ = await conn.execute(
                    insert_range_annotations,
                    pair_id,
                    start,
                    end,
                    range_labeler,
                )
                await record_annotation(
                    conn, principal, pair_id, False, range_labeler, kind, start, end
                )
        if changed or body.reject_all:
            await revision(conn, pair)
    return {"decision": body.decision}


async def schedule(conn: Connection, pair_id: int, version: str, delay: int) -> None:
    # The same row and transition serve debounced annotations and immediate review.
    updated_query: sql = """
        UPDATE runs r SET stage='ranges', attempts=0,
          available_at=LEAST(
            CASE WHEN stage='ranges' THEN available_at ELSE 'infinity'::timestamptz END,
            clock_timestamp()+make_interval(secs => $3)), error=NULL
        WHERE pair_id=$1 AND version=$2 AND stage IN ('ready','ranges','failed')
        AND EXISTS (SELECT 1 FROM questions q WHERE q.run_id=r.id AND q.stage='file' AND NOT q.decision)
        AND NOT EXISTS (SELECT 1 FROM questions q WHERE q.run_id=r.id AND q.stage='ranges')
        RETURNING r.id, greatest(0, extract(epoch FROM r.available_at-clock_timestamp()))::float8 AS delay
    """
    updated = await conn.fetchrow(
        updated_query,
        pair_id,
        version,
        delay,
    )
    if updated is not None:
        await notify_work(
            conn, "lint", [(updated["id"],)], delay_seconds=updated["delay"]
        )


@router.post("/runs/{run_id}/find-ranges")
async def find_ranges(run_id: int, request: Request):
    async with request_db(request) as conn:
        run_query: sql = """SELECT * FROM runs WHERE id=$1"""
        run = await conn.fetchrow(run_query, run_id)
        if run is None:
            raise HTTPException(404, "Run not found")
        pair = await lock_pair(conn, run["pair_id"])
        if not pair.file_label:
            raise HTTPException(409, "Label the file as violating first")
        lock_runs: sql = """SELECT 1 FROM runs WHERE id=$1 FOR UPDATE"""
        _ = await conn.execute(lock_runs, run_id)
        update_file_rules: sql = """
            UPDATE file_rules SET force_requested=true WHERE id=$1
        """
        _ = await conn.execute(update_file_rules, pair.id)
        await schedule(conn, pair.id, run["version"], 0)
        _ = await retry_run(conn, run_id)
    return {"trace_id": run["batch_id"]}


@router.post("/runs/{run_id}/retry")
async def retry(run_id: int, request: Request):
    async with request_db(request) as conn:
        if not await retry_run(conn, run_id):
            raise HTTPException(409, "The run is not a failed job")
    return {"status": "pending"}


async def retry_run(conn: Connection, run_id: int) -> bool:
    row_query: sql = """
        UPDATE runs r SET stage=CASE
            WHEN EXISTS (SELECT 1 FROM questions q WHERE q.run_id=r.id AND q.stage='ranges') THEN 'adjudication'
            WHEN EXISTS (SELECT 1 FROM questions q WHERE q.run_id=r.id AND q.stage='file') THEN 'ranges'
            ELSE 'file' END, attempts=0,available_at=now(),error=NULL
        WHERE id=$1 AND stage='failed' RETURNING id
    """
    row = await conn.fetchrow(
        row_query,
        run_id,
    )
    if row is not None:
        await notify_work(conn, "lint", [(run_id,)])
    return row is not None


@router.put("/pairs/{pair_id}/range")
async def annotate_range(pair_id: int, body: RangeAnnotation, request: Request):
    return await write_range_annotation(
        pair_id, body, principal_for(request), services_for(request.app)
    )


async def lock_range_target(
    conn: Connection, pair_id: int, end: int, run_id: int | None = None
) -> ReviewPair:
    pair = await lock_pair(conn, pair_id)
    source_query: sql = """
        SELECT body FROM texts WHERE (key_id,hash)=($1,$2)
        AND ($3::bigint IS NULL OR EXISTS (SELECT 1 FROM runs WHERE id=$3 AND pair_id=$4))
    """
    source = await conn.fetchval(
        source_query, pair.key_id, pair.file_hash, run_id, pair_id
    )
    if source is None:
        raise HTTPException(404, "Run not found for the requested review target")
    if end > len(source_lines(source)):
        raise HTTPException(422, "Range is outside the file")
    return pair


async def save_first_reviews(
    pair_id: int,
    bodies: Sequence[RangeAnnotation],
    principal: Principal,
    services: ReviewServices,
    *,
    run_id: int | None = None,
) -> None:
    if not bodies or len({(b.start, b.end) for b in bodies}) != len(bodies):
        raise HTTPException(422, "Supply distinct ranges for one pair")
    reviews: list[tuple[int, int, bool, str]] = []
    for body in bodies:
        kind = annotation_kind(principal, body)
        labeler = annotation_identity(
            principal,
            services.settings,
            body,
            ["range", pair_id, body.start, body.end],
            kind,
        )
        if body.decision is None or labeler is None:
            raise HTTPException(422, "First reviews must confirm or reject each range")
        reviews.append((body.start, body.end, body.decision, labeler))
    async with services.db.tenant(principal.user_id) as conn:
        pair = await lock_range_target(
            conn, pair_id, max(body.end for body in bodies), run_id
        )
        await insert_first_reviews(conn, pair_id, reviews)
        await revision(conn, pair)


async def write_range_annotation(
    pair_id: int, body: RangeAnnotation, principal: Principal, services: ReviewServices
) -> dict[str, bool | None]:
    if (
        body.require_unannotated
        and body.decision is not None
        and body.expected_agent_decision is None
    ):
        await save_first_reviews(pair_id, [body], principal, services)
        return {"decision": body.decision}
    kind = annotation_kind(principal, body)
    labeler = annotation_identity(
        principal,
        services.settings,
        body,
        ["range", pair_id, body.start, body.end],
        kind,
    )
    async with services.db.tenant(principal.user_id) as conn:
        pair = await lock_range_target(conn, pair_id, body.end)
        if (
            kind == "BOT"
            or body.require_unannotated
            or body.expected_agent_decision is not None
        ):
            existing_query: sql = """
                SELECT decision,labeler_identity FROM range_annotations
                WHERE (pair_id,start_line,end_line)=($1,$2,$3)
            """
            existing = await conn.fetchrow(
                existing_query,
                pair_id,
                body.start,
                body.end,
            )
            check_agent_decision(
                body.expected_agent_decision,
                existing["decision"] if existing else None,
                existing["labeler_identity"] if existing else None,
            )
            if body.require_unannotated and existing is not None:
                raise HTTPException(
                    409, "The range was annotated. Refresh the review queue."
                )
            if kind == "BOT" and existing is not None:
                protect_annotation(existing["labeler_identity"])
        if body.decision is None:
            result_query: sql = """
                DELETE FROM range_annotations WHERE (pair_id,start_line,end_line)=($1,$2,$3)
            """
            result = await conn.execute(
                result_query,
                pair_id,
                body.start,
                body.end,
            )
            changed = result != "DELETE 0"
        else:
            upsert_range_annotation: sql = """
                INSERT INTO range_annotations(pair_id,start_line,end_line,decision,labeler_identity) VALUES ($1,$2,$3,$4,$5::jsonb)
                ON CONFLICT (pair_id,start_line,end_line) DO UPDATE SET decision=$4,updated_at=now(),labeler_identity=$5::jsonb
                WHERE range_annotations.decision IS DISTINCT FROM $4
                   OR range_annotations.labeler_identity IS DISTINCT FROM $5::jsonb
            """
            result = await conn.execute(
                upsert_range_annotation,
                pair_id,
                body.start,
                body.end,
                body.decision,
                labeler,
            )
            changed = result != "INSERT 0 0"
        if changed:
            await record_annotation(
                conn,
                principal,
                pair_id,
                body.decision,
                labeler,
                kind,
                body.start,
                body.end,
            )
            await revision(conn, pair)
    return {"decision": body.decision}


class ReviewerFields(Strict, extra="ignore"):
    type: str | None = None
    origin: str | None = None


class ExportRange(LineRange):
    violates: bool
    labeler_identity: Json[dict[str, JsonValue] | None] | None


def check_reviewer(
    identity: dict[str, JsonValue] | None, origin: ReviewerOrigin | None
) -> bool:
    if origin is None:
        return True
    if identity is None:
        return origin == "unattributed"
    reviewer = ReviewerFields.model_validate(identity, strict=True)
    if origin == "human":
        return reviewer.type == "HUMAN"
    return reviewer.origin == origin


class TrainingQuestion(Strict):
    stage: str
    start: int | None
    end: int | None
    decision: bool | None
    confidence: float | None
    model: str
    provider_request_id: int | None


class TrainingRange(ReviewRange):
    snippet: str


class TrainingAnnotationEvent(Strict):
    start: int | None
    end: int | None
    decision: bool | None
    labeler_identity: dict[str, JsonValue] | None
    created_at: str


class TrainingRecord(Strict):
    trace_id: str
    run_id: int
    pair_id: int
    routing_version: str
    provider_version_id: int
    stage: str
    error: str | None
    project: str
    key_id: int
    trace_created_at: str
    file_path: str
    file_hash: str
    rule_id: str
    rule_path: str
    rule_hash: str
    rule_version: str
    prompt_hash: str
    file_label: bool | None
    labeler_identity: dict[str, JsonValue] | None
    source: str
    rule: str
    prompt: str
    questions: Json[list[TrainingQuestion]]
    ranges: list[TrainingRange] = Field(default_factory=list[TrainingRange])
    agentic_labels: list[TrainingAgentLabel] = Field(
        default_factory=list[TrainingAgentLabel]
    )
    annotation_history: list[TrainingAnnotationEvent] = Field(
        default_factory=list[TrainingAnnotationEvent]
    )


async def training_records(
    request: Request,
    key_id: int | None,
    project: str | None,
    rule: str | None,
    trace_id: str | None,
    rule_version: list[str],
    annotated_only: bool,
    include_agentic: bool,
    *,
    agent_only: bool = False,
    selection: str | None = None,
    include_history: bool = False,
    agent_labeler_ids: list[int] | None = None,
    include_review: bool = True,
    reviewer_origin: ReviewerOrigin | None = None,
) -> AsyncIterator[TrainingRecord]:
    query: sql = f"""
        SELECT tr.trace_id,r.id AS run_id,f.id AS pair_id,r.version AS routing_version,
               r.provider_version_id,r.stage,r.error,p.name AS project,f.key_id,
               trace.created_at::text AS trace_created_at,trace.file_path,f.file_hash,
               tr.rule_id,f.rule_path,f.rule_hash,{RULE_VERSION_ID} AS rule_version,
               f.prompt_hash,f.file_label,f.labeler_identity::text,s.body AS source,t.body AS rule,pr.body AS prompt,
               COALESCE((SELECT jsonb_agg(
                   jsonb_build_object('stage',q.stage,'start',nullif(q.start_line,0),
                       'end',nullif(q.end_line,0),'decision',q.decision,'confidence',q.confidence,
                       'model',q.model,'provider_request_id',q.provider_request_id)
                   ORDER BY CASE q.stage WHEN 'file' THEN 1 WHEN 'ranges' THEN 2 ELSE 3 END,
                       q.start_line,q.end_line)
                   FROM questions q WHERE q.run_id=r.id),'[]'::jsonb)::text AS questions
        FROM trace_runs tr JOIN traces trace ON trace.id=tr.trace_id
        JOIN runs r ON r.id=tr.run_id JOIN file_rules f ON f.id=r.pair_id
        JOIN projects p ON p.id=f.project_id
        JOIN texts s ON (s.key_id,s.hash)=(f.key_id,f.file_hash)
        JOIN texts t ON (t.key_id,t.hash)=(f.key_id,f.rule_hash)
        JOIN texts pr ON (pr.key_id,pr.hash)=(f.key_id,f.prompt_hash)
        WHERE ($1::bigint IS NULL OR f.key_id=$1) AND ($2::text IS NULL OR p.name=$2)
        AND ($3::text IS NULL OR f.rule_path=$3) AND ($4::text IS NULL OR tr.trace_id=$4)
        AND (cardinality($5::text[])=0 OR {RULE_VERSION_ID}=ANY($5::text[]))
        AND (NOT $6::boolean OR f.file_label IS NOT NULL OR EXISTS (
            SELECT 1 FROM range_annotations a WHERE a.pair_id=f.id
        ) OR ($7::boolean AND EXISTS (SELECT 1 FROM agentic_labels a WHERE a.run_id=r.id)))
        AND (NOT $8::boolean OR EXISTS (SELECT 1 FROM agentic_labels a WHERE a.run_id=r.id))
        AND ($9::jsonb IS NULL OR EXISTS (
            SELECT 1 FROM jsonb_to_recordset($9::jsonb) AS sel(trace_id text, run_id bigint)
            WHERE (tr.trace_id,r.id)=(sel.trace_id,sel.run_id)
        ))
        ORDER BY tr.trace_id,r.id
    """
    async with request_db(request, readonly=True) as conn:
        cursor = await conn.cursor(
            query,
            key_id,
            project,
            rule,
            trace_id,
            rule_version,
            annotated_only,
            include_agentic,
            agent_only,
            selection,
        )
        while rows := await cursor.fetch(100):
            ids = list({row["run_id"] for row in rows})
            ranges: dict[int, list[ReviewRange]] = (
                await review_ranges(conn, ids) if not agent_only else {}
            )
            labels: dict[int, list[TrainingAgentLabel]] = (
                await agent_labels(conn, ids) if include_agentic else {}
            )
            for row in rows:
                identity = decode_identity(row["labeler_identity"])
                show_review = include_review and check_reviewer(
                    identity, reviewer_origin
                )
                item = TrainingRecord.model_validate(
                    {
                        **dict(row),
                        "file_label": row["file_label"] if show_review else None,
                        "labeler_identity": identity if show_review else None,
                    }
                )
                if include_agentic:
                    item.agentic_labels = [
                        agent
                        for agent in labels[item.run_id]
                        if not agent_labeler_ids
                        or agent.labeler_id in agent_labeler_ids
                    ]
                if include_history:
                    events_query: sql = """
                        SELECT start_line AS start,end_line AS end,decision,labeler_identity::text,created_at::text
                        FROM annotation_history WHERE pair_id=$1 ORDER BY id
                    """
                    events = await conn.fetch(
                        events_query,
                        item.pair_id,
                    )
                    history: list[TrainingAnnotationEvent] = []
                    for event in events:
                        event_identity = decode_identity(event["labeler_identity"])
                        if check_reviewer(event_identity, reviewer_origin):
                            history.append(
                                TrainingAnnotationEvent.model_validate(
                                    {**dict(event), "labeler_identity": event_identity}
                                )
                            )
                    item.annotation_history = history
                lines = source_lines(item.source)
                output_ranges: list[TrainingRange] = []
                for region in ranges.get(item.run_id, []):
                    if not include_review or not check_reviewer(
                        region["labeler_identity"], reviewer_origin
                    ):
                        if not region["candidate"]:
                            continue
                        region = region.copy()
                        region["annotation"] = None
                        region["labeler_identity"] = None
                    output_ranges.append(
                        {
                            **region,
                            "snippet": "\n".join(
                                lines[region["start"] - 1 : region["end"]]
                            ),
                        }
                    )
                item.ranges = output_ranges
                yield item


class TraceSelection(Strict):
    trace_id: str = Field(min_length=1, max_length=128)
    run_id: int = Field(ge=1)


class SelectedExport(Strict):
    selection: list[TraceSelection] = Field(
        min_length=1,
        max_length=250,
        description="Exact trace and run pairs to download.",
    )
    include_agentic: bool = False
    include_history: bool = False
    include_review: bool = True
    reviewer_origin: ReviewerOrigin | None = None
    agent_labeler_ids: list[int] = Field(default_factory=list[int], max_length=100)


@router.post("/export/selection")
async def export_selection(body: SelectedExport, request: Request):
    selection = json.dumps([example.model_dump() for example in body.selection])

    async def records():
        async for row in training_records(
            request,
            None,
            None,
            None,
            None,
            [],
            False,
            body.include_agentic,
            selection=selection,
            include_history=body.include_history,
            include_review=body.include_review,
            reviewer_origin=body.reviewer_origin,
            agent_labeler_ids=body.agent_labeler_ids,
        ):
            yield row.model_dump_json(exclude_unset=True) + "\n"

    return StreamingResponse(
        records(),
        media_type="application/x-ndjson",
        headers={
            "Content-Disposition": 'attachment; filename="nllint-selection.jsonl"'
        },
    )


@router.get("/export/{kind}")
async def export(
    kind: Literal["files", "adjudication", "ranges", "all", "annotated"],
    request: Request,
    key_id: int | None = None,
    project: str | None = None,
    rule: str | None = None,
    trace_id: str | None = None,
    rule_version: list[str] = Query(default=[], max_length=100),
    include_agentic: bool = False,
):
    query: sql = f"""
        SELECT f.id AS pair_id,p.name AS project,f.key_id,f.file_path,f.rule_path,f.file_label,f.labeler_identity::text,
               s.body AS source,t.body AS rule,q.body AS prompt,f.file_hash,f.rule_hash
        FROM file_rules f JOIN projects p ON p.id=f.project_id
        JOIN texts s ON (s.key_id,s.hash)=(f.key_id,f.file_hash)
        JOIN texts t ON (t.key_id,t.hash)=(f.key_id,f.rule_hash)
        JOIN texts q ON (q.key_id,q.hash)=(f.key_id,f.prompt_hash)
        WHERE ($1::bigint IS NULL OR f.key_id=$1) AND ($2::text IS NULL OR p.name=$2)
        AND ($3::text IS NULL OR f.rule_path=$3) AND f.revision>0
        AND (($4::text IS NULL AND cardinality($5::text[])=0) OR EXISTS (
            SELECT 1 FROM trace_runs tr JOIN runs r ON r.id=tr.run_id
            WHERE r.pair_id=f.id AND ($4::text IS NULL OR tr.trace_id=$4)
            AND (cardinality($5::text[])=0 OR {RULE_VERSION_ID}=ANY($5::text[]))
        )) ORDER BY f.id
    """

    async def records():
        async with request_db(request, readonly=True) as conn:
            async for row in conn.cursor(
                query, key_id, project, rule, trace_id, rule_version
            ):
                item = dict(row)
                item["labeler_identity"] = decode_identity(item["labeler_identity"])
                pair_id = item.pop("pair_id")
                label = item.pop("file_label")
                if kind == "files":
                    if label is not None:
                        yield (
                            json.dumps({**item, "violates": label}, ensure_ascii=False)
                            + "\n"
                        )
                    continue
                region_rows_query: sql = """
                    SELECT start_line AS start,end_line AS end,decision AS violates,labeler_identity::text
                    FROM range_annotations WHERE pair_id=$1 ORDER BY start_line,end_line
                """
                region_rows = await conn.fetch(
                    region_rows_query,
                    pair_id,
                )
                regions = [
                    ExportRange.model_validate(dict(r), strict=True)
                    for r in region_rows
                ]
                if kind == "ranges":
                    if label is False:
                        yield (
                            json.dumps(
                                {**item, "ranges": [], "coverage": "file-negative"},
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                    elif any(r.violates for r in regions):
                        accepted = [
                            r.model_dump(exclude={"violates"})
                            for r in regions
                            if r.violates
                        ]
                        yield (
                            json.dumps(
                                {
                                    **item,
                                    "ranges": accepted,
                                    "coverage": "reviewed-positives",
                                },
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                else:
                    lines = source_lines(item["source"])
                    for region in regions:
                        snippet = "\n".join(lines[region.start - 1 : region.end])
                        yield (
                            json.dumps(
                                {**item, **region.model_dump(), "snippet": snippet},
                                ensure_ascii=False,
                            )
                            + "\n"
                        )

    async def examples():
        async for record in records():
            yield record
        if not include_agentic:
            return
        async for item in training_records(
            request,
            key_id,
            project,
            rule,
            trace_id,
            rule_version,
            True,
            True,
            agent_only=True,
        ):
            metadata = item.model_dump(
                mode="json",
                exclude_unset=True,
                exclude={
                    "questions",
                    "ranges",
                    "file_label",
                    "labeler_identity",
                    "agentic_labels",
                },
            )
            for agent in item.agentic_labels:
                base = {
                    **metadata,
                    "labeler_identity": agent.labeler_identity.model_dump(
                        mode="json", exclude_unset=True
                    ),
                }
                if kind == "files":
                    yield (
                        json.dumps(
                            {**base, "violates": agent.violates}, ensure_ascii=False
                        )
                        + "\n"
                    )
                elif kind == "ranges":
                    yield (
                        json.dumps(
                            {
                                **base,
                                "ranges": [
                                    region.model_dump() for region in agent.ranges
                                ],
                                "coverage": "agentic",
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
                else:
                    lines = source_lines(item.source)
                    for region in agent.ranges:
                        snippet = "\n".join(lines[region.start - 1 : region.end])
                        yield (
                            json.dumps(
                                {
                                    **base,
                                    **region.model_dump(),
                                    "violates": True,
                                    "snippet": snippet,
                                },
                                ensure_ascii=False,
                            )
                            + "\n"
                        )

    async def dataset():
        async for row in training_records(
            request,
            key_id,
            project,
            rule,
            trace_id,
            rule_version,
            kind == "annotated",
            include_agentic,
        ):
            yield row.model_dump_json(exclude_unset=True) + "\n"

    return StreamingResponse(
        dataset() if kind in {"all", "annotated"} else examples(),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": f'attachment; filename="nllint-{kind}.jsonl"'},
    )
