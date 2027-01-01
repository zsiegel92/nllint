"""Replay frozen traces through the regular reviewer and context queries."""

import asyncio
import subprocess
import tempfile
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

import httpx
from nllint_gateway.agentic import LabelerSnapshot, ReviewTarget, run_agent
from nllint_gateway.db import Database, migrate
from nllint_gateway.providers import Providers
from nllint_gateway.routing import Routing
from nllint_gateway.services import Principal, ReviewServices
from nllint_gateway.settings import Settings
from nllint_gateway.sql_annotation_singleton import sql
from pydantic import BaseModel

from .fixtures import Trace

OWNER = Principal(0, "cli")


@asynccontextmanager
async def replay_database(traces: Sequence[Trace]) -> AsyncGenerator[Database]:
    with tempfile.TemporaryDirectory(prefix="nllint-eval-", dir="/tmp") as directory:
        data = Path(directory) / "pg"
        _ = subprocess.run(
            ["initdb", "-D", data, "-A", "trust", "-E", "UTF8", "--no-locale"],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        _ = subprocess.run(
            [
                "pg_ctl",
                "-D",
                data,
                "-l",
                Path(directory) / "postgres.log",
                "-o",
                f"-k {directory} -c listen_addresses='' ",
                "-w",
                "start",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        try:
            url = "postgresql:///postgres?" + urlencode({"host": directory})
            await migrate(url)
            db = await Database.connect(url)
            try:
                await restore(db, traces)
                yield db
            finally:
                await db.close()
        finally:
            _ = subprocess.run(
                ["pg_ctl", "-D", data, "-m", "fast", "-w", "stop"],
                check=True,
                stdout=subprocess.DEVNULL,
            )


async def restore(db: Database, traces: Sequence[Trace]) -> None:
    await db.register(OWNER.user_id)
    async with db.tenant(OWNER.user_id) as conn:
        projects: dict[str, tuple[int, int]] = {}
        keys: dict[int, int] = {}
        for name in sorted({trace.project for trace in traces}):
            project_query: sql = """
                INSERT INTO projects(name) VALUES ($1) RETURNING id
            """
            project = await conn.fetchval(project_query, name)
            version_query: sql = """
                INSERT INTO provider_versions(project_id,version,routing) VALUES ($1,'offline', ''::bytea) RETURNING id
            """
            version = await conn.fetchval(
                version_query,
                project,
            )
            projects[name] = (project, version)
        for original in sorted({trace.key_id for trace in traces}):
            insert_api_keys: sql = """
                INSERT INTO api_keys(name,digest,prefix) VALUES ('offline',$1,'offline') RETURNING id
            """
            keys[original] = await conn.fetchval(
                insert_api_keys,
                f"offline-{original}",
            )
        for trace in sorted(traces, key=lambda item: item.trace_created_at):
            project, version = projects[trace.project]
            key = keys[trace.key_id]
            insert_streams: sql = """
                INSERT INTO streams(key_id,project_id) VALUES ($1,$2) ON CONFLICT DO NOTHING
            """
            _ = await conn.execute(
                insert_streams,
                key,
                project,
            )
            insert_texts: sql = """
                INSERT INTO texts(key_id,hash,body) VALUES ($1,$2,$3) ON CONFLICT DO NOTHING
            """
            await conn.executemany(
                insert_texts,
                [
                    (key, trace.file_hash, trace.source),
                    (key, trace.rule_hash, trace.rule),
                    (key, trace.prompt_hash, trace.prompt),
                ],
            )
            insert_traces: sql = """
                INSERT INTO traces(id,key_id,project_id,file_path,version,created_at)
                VALUES ($1,$2,$3,$4,'offline',$5) ON CONFLICT DO NOTHING
            """
            _ = await conn.execute(
                insert_traces,
                trace.trace_id,
                key,
                project,
                trace.file_path,
                trace.trace_created_at,
            )
            pair_query: sql = """
                INSERT INTO file_rules(key_id,project_id,file_path,rule_path,file_hash,rule_hash,prompt_hash)
                VALUES ($1,$2,$3,$4,$5,$6,$7)
                ON CONFLICT (key_id,project_id,file_path,rule_path,file_hash,rule_hash,prompt_hash)
                DO UPDATE SET file_path=EXCLUDED.file_path RETURNING id
            """
            pair = await conn.fetchval(
                pair_query,
                key,
                project,
                trace.file_path,
                trace.rule_path,
                trace.file_hash,
                trace.rule_hash,
                trace.prompt_hash,
            )
            insert_runs: sql = """
                INSERT INTO runs(id,pair_id,version,batch_id,cache_identity,stage,provider_version_id)
                OVERRIDING SYSTEM VALUE VALUES ($1,$2,$3,$4,$3,'ready',$5) ON CONFLICT (id) DO NOTHING
            """
            _ = await conn.execute(
                insert_runs,
                trace.run_id,
                pair,
                str(trace.run_id),
                trace.trace_id,
                version,
            )
            insert_trace_runs: sql = """
                INSERT INTO trace_runs(trace_id,run_id,rule_id) VALUES ($1,$2,$3) ON CONFLICT DO NOTHING
            """
            _ = await conn.execute(
                insert_trace_runs,
                trace.trace_id,
                trace.run_id,
                trace.rule_id,
            )


class ReviewInput(BaseModel):
    trace_id: str
    run_id: int
    labeler: LabelerSnapshot


class Prediction(BaseModel):
    ranges: list[tuple[int, int]]
    tool_calls: int
    model_requests: int
    resolved_model: str | None


class HostedReviewer:
    def __init__(
        self, database: Database, settings: Settings, providers: Providers
    ) -> None:
        self.services = ReviewServices(database, settings, Routing(settings), providers)

    async def __call__(self, case: ReviewInput) -> Prediction:
        async with self.services.db.tenant(OWNER.user_id, readonly=True) as conn:
            target_query: sql = """
                SELECT f.key_id,p.name AS project,f.file_path,s.body AS source,
                       t.body AS rule,pr.body AS prompt,trace.created_at AS started_at
                FROM traces trace JOIN trace_runs tr ON tr.trace_id=trace.id
                JOIN runs r ON r.id=tr.run_id JOIN file_rules f ON f.id=r.pair_id
                JOIN projects p ON p.id=f.project_id
                JOIN texts s ON (s.key_id,s.hash)=(f.key_id,f.file_hash)
                JOIN texts t ON (t.key_id,t.hash)=(f.key_id,f.rule_hash)
                JOIN texts pr ON (pr.key_id,pr.hash)=(f.key_id,f.prompt_hash)
                WHERE trace.id=$1 AND r.id=$2
            """
            row = await conn.fetchrow(
                target_query,
                case.trace_id,
                case.run_id,
            )
        if row is None:
            raise ValueError(f"Missing fixture run {case.run_id}")
        target = ReviewTarget.model_validate(dict(row), strict=True)

        async def reserve(_request: httpx.Request) -> None:
            await self.services.wait_for_agent_capacity()

        async with (
            asyncio.timeout(180),
            httpx.AsyncClient(timeout=90, event_hooks={"request": [reserve]}) as http,
        ):
            result = await run_agent(OWNER, self.services, target, case.labeler, http)
        return Prediction(
            ranges=[(region.start, region.end) for region in result.output.ranges],
            tool_calls=result.usage.tool_calls,
            model_requests=result.usage.requests,
            resolved_model=result.response.model_name,
        )
