import asyncio
from dataclasses import dataclass
from typing import Literal

from fastapi import FastAPI, HTTPException, Request

from .db import Database
from .providers import Providers
from .routing import Routing
from .settings import Settings

AGENT_REQUESTS_PER_MINUTE = 60


@dataclass(frozen=True)
class ReviewServices:
    db: Database
    settings: Settings
    routing: Routing
    providers: Providers

    async def wait_for_agent_capacity(self):
        while delay := await self.db.reserve("agent", AGENT_REQUESTS_PER_MINUTE):
            await asyncio.sleep(delay)


def services_for(app: FastAPI) -> ReviewServices:
    services: object = app.state.services
    if not isinstance(services, ReviewServices):
        raise RuntimeError("Gateway services are unavailable")
    return services


PrincipalOrigin = Literal["api", "webapp", "ide", "mcp", "cli"]


@dataclass(frozen=True)
class Principal:
    user_id: int
    origin: PrincipalOrigin
    key_id: int | None = None


def principal_for(request: Request) -> Principal:
    principal: object = getattr(request.state, "principal", None)
    if not isinstance(principal, Principal):
        raise HTTPException(401, "Authenticated principal required")
    return principal


def request_db(request: Request, *, readonly: bool = False):
    return services_for(request.app).db.tenant(
        principal_for(request).user_id, readonly=readonly
    )
