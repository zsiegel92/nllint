import json
from hmac import digest
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from fastapi import HTTPException
from pydantic import BaseModel, Field, SecretStr

from .contracts import RangeServiceTier, Strict
from .db import Connection
from .provider_requests import ProviderRequestModel
from .settings import Settings
from .sql_annotation_singleton import sql


class ProviderRoute(ProviderRequestModel):
    base_url: str
    model: str
    api_key: str = Field(repr=False)


class RangeRoute(ProviderRoute):
    service_tier: RangeServiceTier | None = None


class ProviderRoutes(ProviderRequestModel):
    decision: ProviderRoute
    ranges: RangeRoute


class RouteEdit(Strict):
    base_url: str | None = Field(default=None, max_length=2048)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    api_key: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    reset: bool = False


class RangeRouteEdit(RouteEdit):
    service_tier: RangeServiceTier | None = None


class RoutingEdit(Strict):
    decision: RouteEdit = Field(default_factory=RouteEdit)
    ranges: RangeRouteEdit = Field(default_factory=RangeRouteEdit)


def normalize_base(base: str) -> str:
    parsed = urlsplit(base)
    if (
        parsed.scheme not in {"https", "http"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.fragment
        or parsed.query
    ):
        raise ValueError(
            "Provider base URL must be an HTTP or HTTPS URL without credentials or query"
        )
    return base.rstrip("/")


class RouteOverride(ProviderRequestModel):
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = Field(default=None, repr=False)


class RangeRouteOverride(RouteOverride):
    service_tier: RangeServiceTier | None = None


class RoutingOverrides(ProviderRequestModel):
    decision: RouteOverride | None = None
    ranges: RangeRouteOverride | None = None


def effective_route[Route: ProviderRoute](
    default: Route, override: RouteOverride | None
) -> Route:
    if override is None:
        return default
    if override.api_key is None and override.base_url not in {None, default.base_url}:
        raise ValueError("A custom provider base URL requires a project API key")
    return type(default).model_validate(
        {**default.model_dump(), **override.model_dump(exclude_unset=True)}
    )


class Routing:
    def __init__(self, settings: Settings):
        self.secret = (
            settings.nllint_provider_encryption_key.get_secret_value().encode()
        )
        self.crypto = Fernet(self.secret)
        self.defaults = ProviderRoutes(
            decision=ProviderRoute(
                base_url=normalize_base(settings.typesafe_base_url),
                model=settings.nllint_decision_model,
                api_key=settings.typesafe_api_key.get_secret_value(),
            ),
            ranges=RangeRoute(
                base_url=normalize_base(settings.nllint_range_base_url),
                model=settings.nllint_range_model,
                service_tier=settings.nllint_range_service_tier,
                api_key=settings.openrouter_api_key.get_secret_value(),
            ),
        )
        self.allowed_bases = {
            normalize_base(base.strip())
            for base in settings.nllint_allowed_provider_base_urls.split(",")
            if base.strip()
        }
        self.epoch = settings.nllint_cache_epoch

    def encode(self, values: BaseModel) -> bytes:
        return self.crypto.encrypt(
            self.serialize(values.model_dump(mode="json", exclude_unset=True))
        )

    def decode(self, values: bytes) -> ProviderRoutes:
        return ProviderRoutes.model_validate_json(self.crypto.decrypt(values))

    def overrides(self, stored: bytes | None) -> RoutingOverrides:
        if stored is None:
            return RoutingOverrides()
        return RoutingOverrides.model_validate_json(self.crypto.decrypt(stored))

    @staticmethod
    def serialize(values: object) -> bytes:
        return json.dumps(values, sort_keys=True, separators=(",", ":")).encode()

    def effective(self, stored: bytes | None) -> ProviderRoutes:
        overrides = self.overrides(stored)
        return ProviderRoutes(
            decision=effective_route(self.defaults.decision, overrides.decision),
            ranges=effective_route(self.defaults.ranges, overrides.ranges),
        )

    def version(self, values: ProviderRoutes) -> str:
        # Bump the protocol version when the prompt or result contract changes.
        return digest(
            self.secret,
            self.serialize([3, self.epoch, values.model_dump(mode="json")]),
            "sha256",
        ).hex()

    async def snapshot(
        self, conn: Connection, project_id: int, version: str, routes: ProviderRoutes
    ) -> int:
        query: sql = """
            SELECT id FROM provider_versions WHERE project_id=$1 AND version=$2
        """
        version_id = await conn.fetchval(query, project_id, version)
        if version_id is None:
            insert_provider_versions: sql = """
                INSERT INTO provider_versions(project_id,version,routing) VALUES ($1,$2,$3)
                ON CONFLICT DO NOTHING
            """
            _ = await conn.execute(
                insert_provider_versions,
                project_id,
                version,
                self.encode(routes),
            )
            version_id = await conn.fetchval(query, project_id, version)
        if type(version_id) is not int:
            raise TypeError("Expected an integer provider version ID")
        return version_id

    def view(self, stored: bytes | None):
        overrides = self.overrides(stored)
        routes = self.effective(stored)
        return {
            "decision": {
                "base_url": routes.decision.base_url,
                "model": routes.decision.model,
                "custom_key": overrides.decision is not None
                and overrides.decision.api_key is not None,
                "overridden": bool(
                    overrides.decision and overrides.decision.model_fields_set
                ),
            },
            "ranges": {
                "base_url": routes.ranges.base_url,
                "model": routes.ranges.model,
                "service_tier": routes.ranges.service_tier,
                "custom_key": overrides.ranges is not None
                and overrides.ranges.api_key is not None,
                "overridden": bool(
                    overrides.ranges and overrides.ranges.model_fields_set
                ),
            },
        }

    def update_override[Override: RouteOverride](
        self,
        default: ProviderRoute,
        override: Override,
        change: RouteEdit,
    ) -> Override | None:
        if change.reset:
            return None
        updated = override.model_dump(exclude_unset=True)
        if change.base_url is not None:
            try:
                base = normalize_base(change.base_url)
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
            if base != default.base_url and base not in self.allowed_bases:
                raise HTTPException(
                    422,
                    "This provider base URL is outside the gateway's approved list",
                )
            if base != (override.base_url or default.base_url):
                # An API key configured for one origin must not be forwarded to another.
                updated.pop("api_key", None)
            updated["base_url"] = base
        if change.model is not None:
            updated["model"] = change.model
        if isinstance(change, RangeRouteEdit) and change.service_tier is not None:
            updated["service_tier"] = change.service_tier
        if change.api_key is not None:
            updated["api_key"] = change.api_key.get_secret_value()
        result = type(override).model_validate(updated)
        if result.base_url not in {None, default.base_url} and result.api_key is None:
            raise HTTPException(
                422, "Set a project API key when using a custom provider base URL"
            )
        return result if result.model_fields_set else None

    def update(self, stored: bytes | None, body: RoutingEdit) -> bytes | None:
        overrides = self.overrides(stored)
        decision = self.update_override(
            self.defaults.decision, overrides.decision or RouteOverride(), body.decision
        )
        ranges = self.update_override(
            self.defaults.ranges, overrides.ranges or RangeRouteOverride(), body.ranges
        )
        updated = RoutingOverrides()
        if decision is not None:
            updated.decision = decision
        if ranges is not None:
            updated.ranges = ranges
        return self.encode(updated) if updated.model_fields_set else None
