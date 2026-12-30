import json
from collections.abc import Awaitable, Callable
from typing import cast

import httpx
from pydantic import BaseModel, JsonValue, field_validator

from .db import Database
from .provider_requests import ProviderRequestOptions
from .sql_annotation_singleton import sql


class AuditedResponse(BaseModel):
    id: str | None = None
    model: str | None = None
    service_tier: str | None = None
    usage: dict[str, JsonValue] | None = None

    @field_validator("id", "model", "service_tier", mode="before")
    @classmethod
    def text_or_none(cls, value: object) -> str | None:
        return value if isinstance(value, str) else None

    @field_validator("usage", mode="before")
    @classmethod
    def object_or_none(cls, value: object) -> object:
        return cast(dict[object, object], value) if isinstance(value, dict) else None


class ProviderAudit:
    def __init__(
        self,
        db: Database,
        user_id: int,
        provider_version_id: int,
        trace_id: str,
        stage: str,
        run_ids: list[int],
    ):
        self.db = db
        self.user_id = user_id
        self.provider_version_id = provider_version_id
        self.trace_id = trace_id
        self.stage = stage
        self.run_ids = run_ids
        self.request_id: int | None = None

    async def record(
        self,
        options: ProviderRequestOptions,
        send: Callable[[], Awaitable[httpx.Response]],
        *,
        question_count: int | None = None,
    ) -> httpx.Response:
        # Commit independently so a rejected result, retry, or failed run write
        # cannot erase a provider attempt that may already have incurred usage.
        async with self.db.tenant(self.user_id) as conn:
            insert_provider_requests: sql = """
                INSERT INTO provider_requests(provider_version_id,trace_id,stage,run_ids,question_count,request_options)
                VALUES ($1,$2,$3,$4,$5,$6::jsonb) RETURNING id
            """
            self.request_id = await conn.fetchval(
                insert_provider_requests,
                self.provider_version_id,
                self.trace_id,
                self.stage,
                self.run_ids,
                question_count,
                options.model_dump_json(by_alias=True, exclude_none=True),
            )
        try:
            response = await send()
        except httpx.RequestError as error:
            await self.finish(transport_error=type(error).__name__)
            raise
        await self.finish(response=response)
        return response

    async def finish(
        self,
        *,
        response: httpx.Response | None = None,
        transport_error: str | None = None,
    ):
        payload = AuditedResponse()
        if response is not None:
            try:
                data = response.json()
                if isinstance(data, dict):
                    payload = AuditedResponse.model_validate(data)
            except ValueError:
                pass
        request_id = (
            response.headers.get("x-request-id") if response is not None else None
        )
        async with self.db.tenant(self.user_id) as conn:
            insert_provider_request_results: sql = """
                INSERT INTO provider_request_results(
                    request_id,http_status,transport_error,upstream_request_id,
                    resolved_model,resolved_service_tier,usage
                ) VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb)
            """
            _ = await conn.execute(
                insert_provider_request_results,
                self.request_id,
                response.status_code if response is not None else None,
                transport_error,
                payload.id or request_id,
                payload.model,
                payload.service_tier,
                json.dumps(payload.usage) if payload.usage is not None else None,
            )
