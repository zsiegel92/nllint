import json
from collections import defaultdict
from typing import Annotated, Literal

from asyncpg import Record
from blake3 import blake3
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from .auth import client_key
from .contracts import LineRange, LintRequest, ProjectName, Strict
from .db import Connection, identity, notify_work
from .services import request_db, services_for
from .sql_annotation_singleton import sql

router = APIRouter(prefix="/v1", tags=["Lint clients"])


class LintFinding(LineRange):
    confidence: float | None = Field(ge=0, le=1)


class RuleResult(Strict):
    rule_id: str
    pair_id: int
    run_id: int
    evaluated: bool
    ranges: list[LintFinding]


class PendingLintResult(Strict):
    id: str
    version: str
    status: Literal["pending", "failed"]


class ReadyLintResult(Strict):
    id: str
    version: str
    status: Literal["ready"] = "ready"
    results: list[RuleResult]


LintResult = PendingLintResult | ReadyLintResult
TraceId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class LintStatusRequest(Strict):
    ids: list[TraceId] = Field(min_length=1, max_length=256)


def digest(text: str) -> str:
    return blake3(text.encode()).hexdigest()


@router.post(
    "/lint",
    summary="Submit a file for linting",
    description="Submit source and one or more Markdown rules. HTTP 202 means the trace is queued.",
    responses={202: {"description": "Lint work is pending"}},
)
async def lint(body: LintRequest, request: Request, key_id: int = Depends(client_key)):
    routing = services_for(request.app).routing
    source_hash = digest(body.source)
    prompt_hash = digest(body.prompt)
    rules = sorted(
        [(rule.id, rule.path, digest(rule.text), rule.text) for rule in body.rules]
    )
    new_rule_ids: list[str] = []
    async with request_db(request) as conn:
        project_query: sql = """
            SELECT id,routing FROM projects WHERE name=$1 FOR SHARE
        """
        project = await conn.fetchrow(project_query, body.project)
        if project is None:
            insert_projects: sql = """
                INSERT INTO projects(name) VALUES ($1) ON CONFLICT DO NOTHING
            """
            _ = await conn.execute(
                insert_projects,
                body.project,
            )
            project = await conn.fetchrow(project_query, body.project)
        assert project is not None  # Project was selected or created above.
        project_id = project["id"]
        routes = routing.effective(project["routing"])
        version = routing.version(routes)
        trace_id = digest(
            json.dumps(
                [
                    key_id,
                    version,
                    body.project,
                    body.path,
                    source_hash,
                    prompt_hash,
                    [rule[:3] for rule in rules],
                ]
            )
        )[:32]
        insert_streams: sql = """
            INSERT INTO streams(key_id, project_id) VALUES ($1,$2) ON CONFLICT DO NOTHING
        """
        _ = await conn.execute(
            insert_streams,
            key_id,
            project_id,
        )
        lock_streams: sql = """
            SELECT 1 FROM streams WHERE key_id=$1 AND project_id=$2 FOR UPDATE
        """
        _ = await conn.execute(
            lock_streams,
            key_id,
            project_id,
        )
        created_query: sql = """
            INSERT INTO traces(id,key_id,project_id,file_path,version) VALUES ($1,$2,$3,$4,$5)
            ON CONFLICT DO NOTHING RETURNING id
        """
        created = await conn.fetchval(
            created_query,
            trace_id,
            key_id,
            project_id,
            body.path,
            version,
        )
        if created:
            provider_id = await routing.snapshot(conn, project_id, version, routes)
            texts = {source_hash: body.source, prompt_hash: body.prompt}
            texts.update({rule_hash: text for _, _, rule_hash, text in rules})
            insert_texts: sql = """
                INSERT INTO texts(key_id,hash,body) VALUES ($1,$2,$3) ON CONFLICT DO NOTHING
            """
            await conn.executemany(
                insert_texts,
                [
                    (key_id, hash_value, text)
                    for hash_value, text in sorted(texts.items())
                ],
            )
            batch_run_id = None
            for rule_id, rule_path, rule_hash, _ in rules:
                args = (
                    key_id,
                    project_id,
                    body.path,
                    rule_path,
                    source_hash,
                    rule_hash,
                    prompt_hash,
                )
                pair_id_query: sql = """
                    INSERT INTO file_rules(key_id, project_id, file_path, rule_path, file_hash, rule_hash, prompt_hash)
                    VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT DO NOTHING RETURNING id
                """
                pair_id = await conn.fetchval(
                    pair_id_query,
                    *args,
                )
                if pair_id is None:
                    existing_pair_query: sql = """
                        SELECT id FROM file_rules WHERE (key_id,project_id,file_path,rule_path,file_hash,rule_hash,prompt_hash)
                        =($1,$2,$3,$4,$5,$6,$7)
                    """
                    pair_id = await conn.fetchval(
                        existing_pair_query,
                        *args,
                    )
                cache_identity = digest(
                    json.dumps([key_id, source_hash, rule_hash, prompt_hash, version])
                )
                run_id_query: sql = """
                    INSERT INTO runs(pair_id,version,batch_id,cache_identity,provider_version_id) VALUES ($1,$2,$3,$4,$5)
                    ON CONFLICT DO NOTHING RETURNING id
                """
                run_id = await conn.fetchval(
                    run_id_query,
                    pair_id,
                    version,
                    trace_id,
                    cache_identity,
                    provider_id,
                )
                if run_id is None:
                    existing_run_query: sql = """
                        SELECT id FROM runs WHERE pair_id=$1 AND version=$2
                    """
                    run_id = await conn.fetchval(
                        existing_run_query,
                        pair_id,
                        version,
                    )
                else:
                    batch_run_id = run_id
                    new_rule_ids.append(rule_id)
                insert_trace_runs: sql = """
                    INSERT INTO trace_runs(trace_id,run_id,rule_id) VALUES ($1,$2,$3)
                """
                _ = await conn.execute(
                    insert_trace_runs,
                    trace_id,
                    run_id,
                    rule_id,
                )
            if batch_run_id is not None:
                # File decisions for a newly submitted trace are claimed as one batch.
                await notify_work(conn, "lint", [(batch_run_id,)])
        result = await read_result(conn, trace_id, key_id)
    return JSONResponse(
        {**result.model_dump(mode="json"), "new_rule_ids": new_rule_ids},
        status_code=202 if result.status == "pending" else 200,
    )


@router.post("/lint/results", summary="Read lint results for up to 256 traces")
async def results(
    body: LintStatusRequest, request: Request, key_id: int = Depends(client_key)
) -> list[LintResult]:
    async with request_db(request, readonly=True) as conn:
        response = await read_results(conn, body.ids, key_id)
    if services_for(request.app).db.dispatch is not None:
        pending = [result.id for result in response if result.status == "pending"]
        if pending:
            async with request_db(request) as conn:
                await recover_polled_runs(conn, pending, key_id)
    return response


async def recover_polled_runs(
    conn: Connection, trace_ids: list[str], key_id: int
) -> None:
    # Give the original dispatch a head start and skip runs a worker already holds.
    rows_query: sql = """
        WITH due AS (
            SELECT r.id FROM runs r
            JOIN file_rules f ON f.id=r.pair_id
            WHERE r.stage IN ('file','ranges','adjudication')
              AND r.available_at <= now() - interval '5 seconds'
              AND (r.last_recovery_at IS NULL
                   OR r.last_recovery_at <= now() - interval '15 seconds')
              AND f.file_label IS DISTINCT FROM false
              AND EXISTS (
                  SELECT 1 FROM trace_runs tr JOIN traces t ON t.id=tr.trace_id
                  WHERE tr.run_id=r.id AND t.id=ANY($1::text[]) AND t.key_id=$2
              )
            ORDER BY r.id
            FOR UPDATE OF r SKIP LOCKED
        ), requeued AS (
            UPDATE runs r SET last_recovery_at=now()
            FROM due WHERE r.id=due.id
            RETURNING r.id, r.stage, r.batch_id
        )
        SELECT min(id) AS id FROM requeued
        GROUP BY CASE WHEN stage='file' THEN batch_id END,
                 CASE WHEN stage<>'file' THEN id END
    """
    rows = await conn.fetch(
        rows_query,
        trace_ids,
        key_id,
    )
    if rows:
        await notify_work(conn, "lint", [(row["id"],) for row in rows])


@router.get(
    "/lint/{trace_id}",
    summary="Read lint results",
    description="Poll the trace ID returned by submission until the status is ready or failed.",
    responses={202: {"description": "Lint work is pending"}},
)
async def result(trace_id: str, request: Request, key_id: int = Depends(client_key)):
    async with request_db(request, readonly=True) as conn:
        response = await read_result(conn, trace_id, key_id)
    return JSONResponse(
        response.model_dump(mode="json"),
        status_code=202 if response.status == "pending" else 200,
    )


async def read_result(conn: Connection, trace_id: str, key_id: int) -> LintResult:
    return (await read_results(conn, [trace_id], key_id))[0]


async def read_results(
    conn: Connection, trace_ids: list[str], key_id: int
) -> list[LintResult]:
    trace_ids = list(dict.fromkeys(trace_ids))
    rows_query: sql = """
        SELECT t.id AS trace_id,tr.rule_id,r.id,r.stage,r.pair_id,t.version,f.file_label,
               EXISTS (
                   SELECT 1 FROM questions q JOIN provider_requests p ON p.id=q.provider_request_id
                   WHERE q.run_id=r.id AND p.run_ids @> ARRAY[r.id]
               ) AS evaluated
        FROM traces t
        JOIN trace_runs tr ON tr.trace_id=t.id JOIN runs r ON r.id=tr.run_id
        JOIN file_rules f ON f.id=r.pair_id
        WHERE t.id=ANY($1::text[]) AND t.key_id=$2 ORDER BY tr.rule_id
    """
    rows = await conn.fetch(
        rows_query,
        trace_ids,
        key_id,
    )
    by_trace: defaultdict[str, list[Record]] = defaultdict(list)
    for row in rows:
        by_trace[row["trace_id"]].append(row)
    if len(by_trace) != len(trace_ids):
        raise HTTPException(404, "Lint job not found")

    statuses: dict[str, Literal["pending", "failed", "ready"]] = {}
    ready_ids: set[int] = set()
    for trace_id, trace_rows in by_trace.items():
        stages: set[str] = {
            row["stage"] for row in trace_rows if row["file_label"] is not False
        }
        if "failed" in stages:
            statuses[trace_id] = "failed"
        elif stages - {"ready"}:
            statuses[trace_id] = "pending"
        else:
            statuses[trace_id] = "ready"
            ready_ids.update(row["id"] for row in trace_rows)
    by_run = await result_ranges(conn, list(ready_ids)) if ready_ids else {}

    results: list[LintResult] = []
    for trace_id in trace_ids:
        trace_rows = by_trace[trace_id]
        version = trace_rows[0]["version"]
        status = statuses[trace_id]
        if status == "ready":
            results.append(
                ReadyLintResult(
                    id=trace_id,
                    version=version,
                    results=[
                        RuleResult(
                            rule_id=row["rule_id"],
                            pair_id=row["pair_id"],
                            run_id=row["id"],
                            evaluated=row["evaluated"],
                            ranges=by_run.get(row["id"], []),
                        )
                        for row in trace_rows
                    ],
                )
            )
        else:
            results.append(
                PendingLintResult(id=trace_id, version=version, status=status)
            )
    return results


async def result_ranges(
    conn: Connection, run_ids: list[int]
) -> dict[int, list[LintFinding]]:
    ranges_query: sql = """
        SELECT r.id AS run_id, labels.start, labels.end, labels.confidence
        FROM runs r JOIN file_rules f ON f.id=r.pair_id
        CROSS JOIN LATERAL (
            SELECT coalesce(q.start_line,a.start_line) AS start,
                   coalesce(q.end_line,a.end_line) AS end,
                   CASE WHEN a.decision THEN 1.0 ELSE q.confidence END AS confidence
            FROM (SELECT * FROM questions WHERE run_id=r.id AND stage='adjudication') q
            FULL JOIN (SELECT * FROM range_annotations WHERE pair_id=r.pair_id) a
            USING (start_line,end_line)
            WHERE coalesce(a.decision,q.decision)
            AND (f.file_label IS DISTINCT FROM false OR (
                f.labeler_identity->>'type'='BOT' AND a.decision
                AND a.labeler_identity->>'type' IS DISTINCT FROM 'BOT'
            ))
        ) labels
        WHERE r.id=ANY($1::bigint[])
        ORDER BY labels.start, labels.end
    """
    ranges = await conn.fetch(
        ranges_query,
        run_ids,
    )
    by_run: dict[int, list[LintFinding]] = {}
    for row in ranges:
        by_run.setdefault(row["run_id"], []).append(
            LintFinding(
                start=row["start"], end=row["end"], confidence=row["confidence"]
            )
        )
    return by_run


@router.get("/sync", summary="Check for pipeline and annotation changes")
async def sync(
    project: ProjectName,
    request: Request,
    key_id: int = Depends(client_key),
    cursor: int = Query(0, ge=0),
):
    routing = services_for(request.app).routing
    async with request_db(request, readonly=True) as conn:
        row_query: sql = """
            SELECT s.cursor, p.id AS project_id,p.routing FROM projects p
            LEFT JOIN streams s ON s.project_id=p.id AND s.key_id=$1
            WHERE p.name=$2
        """
        row = await conn.fetchrow(
            row_query,
            key_id,
            project,
        )
        current = (row["cursor"] or 0) if row else 0
        rows_query: sql = """
            SELECT file_path,rule_path,file_hash,rule_hash,prompt_hash,revision,file_label
            FROM file_rules WHERE key_id=$1 AND project_id=$2 AND revision>$3 ORDER BY revision
        """
        rows = (
            await conn.fetch(
                rows_query,
                key_id,
                row["project_id"],
                cursor if cursor <= current else 0,
            )
            if row is not None and current and cursor != current
            else []
        )
        version = routing.version(routing.effective(row["routing"] if row else None))
    return {
        "version": version,
        "cursor": current,
        "changes": [
            {
                "identity": identity(row),
                "revision": row["revision"],
                "has_violation": row["file_label"],
            }
            for row in rows
        ],
    }
