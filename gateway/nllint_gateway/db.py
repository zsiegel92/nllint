from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from time import monotonic

import asyncpg
from pydantic import TypeAdapter

from .contracts import Strict
from .dispatch import DispatchJobs, Job, JobKind
from .settings import Settings
from .sql_annotation_singleton import sql

# Each tenant transaction collects its own dispatches until commit.
_pending: ContextVar[dict[tuple[JobKind, int, int], float] | None] = ContextVar(
    "pending_jobs", default=None
)


type Connection = asyncpg.pool.PoolConnectionProxy[asyncpg.Record]


class ApiKeyOwner(Strict):
    user_id: int
    key_id: int


_USER_IDS = TypeAdapter(list[int])
_DELAY = TypeAdapter(float)
_BOOLEAN = TypeAdapter(bool)
_PAIR_IDENTITY = TypeAdapter(list[str])


async def migrate(url: str) -> None:
    connection = await asyncpg.connect(url)
    try:
        async with connection.transaction():
            pg_advisory_xact_lock_query: sql = """
                SELECT pg_advisory_xact_lock(160304, 0)
            """
            _ = await connection.execute(pg_advisory_xact_lock_query)
            _ = await connection.execute(
                Path(__file__).with_name("schema.sql").read_text()
            )
    finally:
        await connection.close()


@dataclass
class Reservation:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    checked_at: float = 0
    retry_at: float = 0

    async def reserve(
        self, interval: float, check: Callable[[], Awaitable[float]]
    ) -> float:
        # Only concurrent callers can share a denial. Later calls must see
        # cooldown extensions from other processes.
        requested = monotonic()
        async with self.lock:
            remaining = self.retry_at - monotonic()
            if requested < self.checked_at and remaining > 0:
                return remaining
            started = monotonic()
            delay = await check()
            self.checked_at = monotonic()
            self.retry_at = started + (delay or interval)
            return delay


class Database:
    def __init__(
        self, pool: asyncpg.Pool[asyncpg.Record], dispatch: DispatchJobs | None = None
    ) -> None:
        self._pool = pool
        self.dispatch = dispatch
        self._reservations: defaultdict[str, Reservation] = defaultdict(Reservation)

    @classmethod
    async def open(
        cls, settings: Settings, *, dispatch: DispatchJobs | None = None
    ) -> Database:
        if settings.database_migration_url is not None:
            await migrate(settings.database_migration_url.get_secret_value())
        return await cls.connect(
            settings.database_url.get_secret_value(),
            settings.nllint_worker_slots,
            dispatch=dispatch,
        )

    @classmethod
    async def connect(
        cls, url: str, workers: int = 0, *, dispatch: DispatchJobs | None = None
    ) -> Database:
        pool = await asyncpg.create_pool(
            url,
            min_size=1,
            max_size=workers + 8,
        )
        db = cls(pool, dispatch)
        try:
            async with db._control() as conn:
                nllint_user_id_query: sql = """SELECT public.nllint_user_id()"""
                await conn.fetchval(nllint_user_id_query)
                privileged_query: sql = """
                    SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user
                """
                privileged = await conn.fetchval(privileged_query)
                if _BOOLEAN.validate_python(privileged, strict=True):
                    raise RuntimeError(
                        "The nllint_runtime role must be subject to row-level security"
                    )
        except BaseException:
            await db.close()
            raise
        return db

    @asynccontextmanager
    async def _control(self, *, readonly: bool = False) -> AsyncGenerator[Connection]:
        async with (
            self._pool.acquire(timeout=10) as connection,
            connection.transaction(
                isolation="repeatable_read" if readonly else None, readonly=readonly
            ),
        ):
            session_query: sql = """
                SET LOCAL ROLE nllint_runtime;
                SET LOCAL search_path=pg_catalog,public
            """
            _ = await connection.execute(session_query)
            yield connection

    @asynccontextmanager
    async def tenant(
        self, user_id: int, *, readonly: bool = False
    ) -> AsyncGenerator[Connection]:
        if type(user_id) is not int or user_id < 0:
            raise ValueError("An authenticated user ID is required")
        dispatch = self.dispatch
        pending: dict[tuple[JobKind, int, int], float] | None = (
            {} if dispatch is not None and not readonly else None
        )
        token = _pending.set(pending)
        try:
            async with self._control(readonly=readonly) as connection:
                set_config_query: sql = """
                    SELECT set_config('nllint.user_id',$1,true)
                """
                _ = await connection.execute(set_config_query, str(user_id))
                yield connection
        finally:
            _pending.reset(token)
        if dispatch is not None and pending:
            try:
                await dispatch(
                    [
                        Job(
                            user_id=user_id,
                            kind=kind,
                            id=id_,
                            position=pos,
                            delay_seconds=delay,
                        )
                        for (kind, id_, pos), delay in pending.items()
                    ]
                )
            except Exception:
                logging.exception(
                    "Job submission failed after commit; scheduled sweep will retry"
                )

    async def lookup_key(self, digest: str) -> ApiKeyOwner | None:
        async with self._control() as conn:
            row_query: sql = """
                SELECT user_id,key_id FROM public.nllint_lookup_key($1)
            """
            row = await conn.fetchrow(row_query, digest)
            if row is None:
                return None
            return ApiKeyOwner.model_validate(dict(row), strict=True)

    async def register(self, user_id: int) -> None:
        async with self._control() as conn:
            nllint_register_user_query: sql = """
                SELECT public.nllint_register_user($1)
            """
            _ = await conn.execute(nllint_register_user_query, user_id)

    async def worker_users(self) -> list[int]:
        async with self._control() as conn:
            ids_query: sql = """SELECT public.nllint_worker_users() AS user_id"""
            ids = await conn.fetch(ids_query)
            return _USER_IDS.validate_python(
                [row["user_id"] for row in ids], strict=True
            )

    async def reserve(self, provider: str, requests_per_minute: int) -> float:
        interval = 60 / requests_per_minute

        async def check() -> float:
            async with self._control() as conn:
                delay_query: sql = """SELECT public.nllint_reserve_provider($1,$2)"""
                delay = await conn.fetchval(delay_query, provider, interval, timeout=5)
                return _DELAY.validate_python(delay, strict=True)

        return await self._reservations[provider].reserve(interval, check)

    async def backoff(self, provider: str, retry_at: datetime | None) -> float:
        async with self._control() as conn:
            delay_query: sql = """SELECT public.nllint_backoff_provider($1,$2)"""
            delay = await conn.fetchval(
                delay_query,
                provider,
                retry_at,
                timeout=5,
            )
            return _DELAY.validate_python(delay, strict=True)

    @asynccontextmanager
    async def listen(
        self, wake: Callable[[object, int, str, object], None]
    ) -> AsyncGenerator[None]:
        async with self._pool.acquire() as conn:
            await conn.add_listener("nllint_queue", wake)
            try:
                yield
            finally:
                if not conn.is_closed():
                    await conn.remove_listener("nllint_queue", wake)

    async def health(self) -> None:
        async with self._control() as conn:
            query: sql = """SELECT 1"""
            await conn.fetchval(query)

    async def close(self) -> None:
        await self._pool.close()


# Keep these PostgreSQL advisory-lock namespaces stable across rolling upgrades.
_SLOT_NAMESPACE: dict[JobKind, int] = {"lint": 160305, "agent": 160309}


async def claim_worker_slot(
    conn: Connection,
    kind: JobKind,
    slot: int | None,
) -> bool:
    """Local processes share numbered slots. Modal grants capacity before invocation."""
    if slot is None:
        return True
    acquired_query: sql = """SELECT pg_try_advisory_xact_lock($1::int, $2::int)"""
    acquired = await conn.fetchval(
        acquired_query,
        _SLOT_NAMESPACE[kind],
        slot,
    )
    return _BOOLEAN.validate_python(acquired, strict=True)


async def notify_work(
    conn: Connection,
    kind: JobKind,
    ids: Iterable[tuple[int] | tuple[int, int]],
    *,
    delay_seconds: float = 0,
) -> None:
    if (pending := _pending.get()) is not None:
        for key in ids:
            job = (kind, key[0], key[1] if len(key) == 2 else 0)
            pending[job] = min(pending.get(job, delay_seconds), delay_seconds)
        return
    pg_notify_query: sql = """SELECT pg_notify('nllint_queue', '')"""
    _ = await conn.execute(pg_notify_query)


def identity(pair: asyncpg.Record) -> list[str]:
    values = [
        pair[column]
        for column in (
            "file_path",
            "rule_path",
            "file_hash",
            "rule_hash",
            "prompt_hash",
        )
    ]
    return _PAIR_IDENTITY.validate_python(values, strict=True)
