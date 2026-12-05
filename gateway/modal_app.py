import asyncio
import os
from collections import defaultdict
from pathlib import Path

import modal
from nllint_gateway.dispatch import Job, JobKind

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web" / "dist"
API_ONLY = os.getenv("NLLINT_MODAL_API_ONLY") == "1"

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

if modal.is_local() and not API_ONLY:
    if not (WEB / "index.html").is_file():
        raise RuntimeError(
            "Build the control plane with npm --prefix web ci && npm --prefix web run build"
        )
    image = image.add_local_dir(WEB, "/opt/nllint/web")


secrets = [modal.Secret.from_name(os.getenv("NLLINT_MODAL_SECRET", "nllint-gateway"))]


async def dispatch_jobs(jobs: list[Job]) -> None:
    workers = {"lint": process_lint, "agent": process_agent}
    batches: defaultdict[JobKind, list[str]] = defaultdict(list)
    for job in jobs:
        batches[job.kind].append(job.model_dump_json())
    await asyncio.gather(
        # Modal 1.x leaves the variadic iterator type unspecified in its SDK.
        *(workers[kind].spawn_map.aio(batch) for kind, batch in batches.items())  # pyright: ignore[reportUnknownMemberType]
    )


@app.function(image=image, secrets=secrets, max_containers=32, timeout=3900)
async def process_lint(payload: str) -> None:
    from nllint_gateway.jobs import Worker
    from nllint_gateway.main import open_services

    job = Job.receive(payload, "lint")
    async with open_services(dispatch_jobs, migrate=False) as services:
        worker = Worker(
            services.db, services.providers, services.settings, services.routing
        )
        await worker.tick_for_user(slot=None, user_id=job.user_id, run_id=job.id)


@app.function(image=image, secrets=secrets, max_containers=8, timeout=3900)
async def process_agent(payload: str) -> None:
    from nllint_gateway.agent_queue import AgentWorker
    from nllint_gateway.main import open_services

    job = Job.receive(payload, "agent")
    async with open_services(dispatch_jobs, migrate=False) as services:
        await AgentWorker(services).tick_for_user(
            slot=None, user_id=job.user_id, request_id=job.id, position=job.position
        )


@app.function(
    image=image, secrets=secrets, schedule=modal.Period(minutes=1), max_containers=1
)
async def recover_due_jobs():
    """Resubmit delayed work and recover a missed submission after database commit."""
    from nllint_gateway.main import open_services

    async with open_services(migrate=False) as services:
        for user_id in await services.db.worker_users():
            async with services.db.tenant(user_id) as conn:
                runs = await conn.fetch("""SELECT min(id) AS id FROM (
                        SELECT id, stage, batch_id FROM runs
                        WHERE stage IN ('file','ranges','adjudication') AND available_at <= now()
                        FOR UPDATE SKIP LOCKED
                    ) due GROUP BY CASE WHEN stage='file' THEN batch_id END,
                                   CASE WHEN stage<>'file' THEN id END""")
                items = await conn.fetch("""SELECT request_id,position FROM agent_request_items
                    WHERE status='pending' FOR UPDATE SKIP LOCKED""")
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
