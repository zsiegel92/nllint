import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security.utils import get_authorization_scheme_param
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.middleware.base import RequestResponseEndpoint
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from . import (
    agent_queue,
    agent_triggers,
    agent_worker,
    agentic,
    alignment,
    annotation_workflow,
    auth,
    evaluation,
    headless,
    lint,
    mcp_server,
    review,
    reviewer_eval,
    reviewer_prompt_optimization,
)
from .db import Database
from .dispatch import DispatchJobs
from .jobs import Worker
from .providers import Providers
from .routing import Routing
from .scheduler import QueueScheduler, stop_workers
from .services import ReviewServices, services_for
from .settings import Settings

WEB_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)
WEB_DIR = Path(
    os.environ.get(
        "NLLINT_WEB_DIR", Path(__file__).resolve().parents[1] / "web" / "dist"
    )
)


@asynccontextmanager
async def open_services(
    dispatch: DispatchJobs | None = None, *, migrate: bool = True
) -> AsyncGenerator[ReviewServices]:
    settings = Settings.from_env()
    async with AsyncExitStack() as stack:
        db = (
            await Database.open(settings, dispatch=dispatch)
            if migrate
            else await Database.connect(
                settings.database_url.get_secret_value(), dispatch=dispatch
            )
        )
        _ = stack.push_async_callback(db.close)
        providers = Providers(settings)
        _ = stack.push_async_callback(providers.close)
        yield ReviewServices(db, settings, Routing(settings), providers)


@asynccontextmanager
async def lifespan(
    app: FastAPI, *, dispatch: DispatchJobs | None = None
) -> AsyncGenerator[None]:
    async with AsyncExitStack() as stack:
        services = await stack.enter_async_context(open_services(dispatch))
        app.state.services = services
        db, settings = services.db, services.settings
        mcp = mcp_server.make_mcp(services)
        app.state.mcp_app = mcp.streamable_http_app()
        await stack.enter_async_context(mcp.session_manager.run())
        if dispatch is None and settings.nllint_worker_enabled:
            worker = Worker(db, services.providers, settings, services.routing)
            scheduler = QueueScheduler(db)
            await stack.enter_async_context(db.listen(scheduler.wake))
            agent_worker_instance = agent_worker.AgentWorker(services)
            tasks = [
                asyncio.create_task(scheduler.run(slot, queue.tick_for_user))
                for queue, slots in (
                    (worker, settings.nllint_worker_slots),
                    (agent_worker_instance, settings.nllint_agent_worker_slots),
                )
                for slot in range(slots)
            ]
            _ = stack.push_async_callback(stop_workers, tasks)
        yield


class McpTransport:
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        services = services_for(scope["app"])
        # This bearer-only transport is intended for native clients.
        if "origin" in headers:
            response = JSONResponse(
                {"detail": "Browser origins are unsupported"}, status_code=403
            )
            await response(scope, receive, send)
            return
        try:
            scheme, token = get_authorization_scheme_param(headers.get("authorization"))
            actor = await auth.authenticate_key(
                services.db,
                services.settings,
                token if scheme.lower() == "bearer" else None,
            )
        except HTTPException as error:
            response = JSONResponse(
                {"detail": error.detail},
                status_code=error.status_code,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return
        scope.setdefault("state", {})["principal"] = replace(actor, origin="mcp")
        transport: object = scope["app"].state.mcp_app
        if not isinstance(transport, Starlette):
            raise RuntimeError("MCP transport is unavailable")
        await transport(scope, receive, send)


def create_app(dispatch: DispatchJobs | None = None) -> FastAPI:
    app = FastAPI(
        title="NLLint Gateway API",
        description=(
            "Use `/v1` routes with a gateway API key as a bearer token. Lint and editor "
            "operations are scoped to that key. Review routes can access the owning account’s "
            "traces across projects and keys. Routes under `/api` serve the signed-in web app. "
            "MCP clients connect to `/mcp` over Streamable HTTP with the same bearer token."
        ),
        lifespan=partial(lifespan, dispatch=dispatch),
    )
    app.include_router(auth.session_router)
    app.include_router(lint.router)
    app.include_router(review.router)
    app.include_router(agentic.router)
    for router in (
        agent_queue.router,
        agent_triggers.router,
        annotation_workflow.router,
        alignment.router,
        reviewer_prompt_optimization.router,
        reviewer_eval.router,
    ):
        app.include_router(router, prefix="/api", dependencies=[Depends(auth.operator)])
    app.include_router(evaluation.router)
    app.include_router(headless.router)

    @app.middleware("http")
    async def privacy(request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        if request.url.path.startswith(("/api/", "/v1/", "/mcp")):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Content-Security-Policy"] = WEB_CONTENT_SECURITY_POLICY
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/healthz")
    async def health():
        await services_for(app).db.health()
        return {"status": "ok", "launch_id": os.environ.get("NLLINT_LAUNCH_ID")}

    if WEB_DIR.is_dir():
        app.frontend("/", directory=WEB_DIR, fallback="index.html")

    app.router.routes.extend(
        [
            Route("/mcp", McpTransport(), methods=["POST", "GET", "DELETE"]),
        ]
    )

    return app


app = create_app()
