import asyncio
import os
from collections import defaultdict
from pathlib import Path
from random import uniform
from time import monotonic

import modal

from nllint_gateway.dispatch import Job, JobKind
from nllint_gateway.sql_annotation_singleton import sql

ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web" / "dist"

app = modal.App("nllint-gateway")
image = (
    modal.Image.debian_slim(python_version="3.13")
    .uv_sync(uv_project_dir=str(ROOT), extra_options="--no-dev")
    .env(
        {
            "NLLINT_WEB_DIR": "/opt/nllint/web",
            "NLLINT_REVIEWER_REVISION": os.environ.get("NLLINT_REVIEWER_REVISION", ""),
        }
    )
    .add_local_python_source("nllint_gateway")
    .add_local_file(
        ROOT / "nllint_gateway" / "schema.sql", "/root/nllint_gateway/schema.sql"
    )
)

if modal.is_local():
    if not (WEB_DIR / "index.html").is_file():
        raise RuntimeError(
            "Build the control plane with pnpm --dir web install --frozen-lockfile && pnpm --dir web run build"
        )
    image = image.add_local_dir(WEB_DIR, "/opt/nllint/web")


secrets = [modal.Secret.from_name(os.getenv("NLLINT_MODAL_SECRET", "nllint-gateway"))]


async def dispatch_jobs(jobs: list[Job]) -> None:
    workers = {"lint": process_lint, "agent": process_agent}
    batches: defaultdict[JobKind, list[str]] = defaultdict(list)
    for job in jobs:
        batches[job.kind].append(job.model_dump_json())
    _ = await asyncio.gather(
        # Modal 1.x leaves the variadic iterator type unspecified in its SDK.
        *(workers[kind].spawn_map.aio(batch) for kind, batch in batches.items())  # pyright: ignore[reportUnknownMemberType]
    )


@app.function(image=image, secrets=secrets, max_containers=32, timeout=3900)
async def process_lint(payload: str) -> None:
    from nllint_gateway.jobs import Worker
    from nllint_gateway.main import open_services

    job = Job.receive(payload, "lint")
    if job.delay_seconds:
        await asyncio.sleep(job.delay_seconds)
    async with open_services(dispatch_jobs, migrate=False) as services:
        worker = Worker(
            services.db, services.providers, services.settings, services.routing
        )
        retry_until = monotonic() + 75
        while delay := await worker.tick(slot=None, user_id=job.user_id, run_id=job.id):
            delay += uniform(0.01, 0.05)
            if monotonic() + delay > retry_until:
                break
            await asyncio.sleep(delay)


@app.function(image=image, secrets=secrets, max_containers=8, timeout=3900)
async def process_agent(payload: str) -> None:
    from nllint_gateway.agent_worker import AgentWorker
    from nllint_gateway.main import open_services

    job = Job.receive(payload, "agent")
    async with open_services(dispatch_jobs, migrate=False) as services:
        _ = await AgentWorker(services).tick_for_user(
            slot=None, user_id=job.user_id, request_id=job.id, position=job.position
        )


@app.function(
    image=image, secrets=secrets, schedule=modal.Period(minutes=20), max_containers=1
)
async def recover_due_jobs():
    """Resubmit delayed work and recover a missed submission after database commit."""
    from nllint_gateway.main import open_services

    async with open_services(migrate=False) as services:
        for user_id in await services.db.worker_users():
            async with services.db.tenant(user_id) as conn:
                runs_query: sql = """SELECT min(id) AS id FROM (
                        SELECT id, stage, batch_id FROM runs
                        WHERE stage IN ('file','ranges','adjudication') AND available_at <= now()
                        FOR UPDATE SKIP LOCKED
                    ) due GROUP BY CASE WHEN stage='file' THEN batch_id END,
                                   CASE WHEN stage<>'file' THEN id END"""
                runs = await conn.fetch(runs_query)
                items_query: sql = """SELECT request_id,position FROM agent_request_items
                    WHERE status='pending' FOR UPDATE SKIP LOCKED"""
                items = await conn.fetch(items_query)
            jobs = [Job(user_id=user_id, kind="lint", id=row["id"]) for row in runs]
            jobs.extend(
                Job(
                    user_id=user_id,
                    kind="agent",
                    id=row["request_id"],
                    position=row["position"],
                )
                for row in items
            )
            if jobs:
                await dispatch_jobs(jobs)


@app.function(image=image, secrets=secrets, max_containers=4)
@modal.concurrent(max_inputs=12)
@modal.asgi_app(label="nllint-gateway")  # pyright: ignore[reportUnknownMemberType] # Modal decorator overloads
def gateway():
    from nllint_gateway.main import create_app

    return create_app(dispatch_jobs)
