from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, Callable, Iterable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path

import asyncpg

from .dispatch import DispatchJobs, Job, JobKind
from .settings import Settings

# Each tenant transaction collects its own dispatches until commit.
_pending: ContextVar[set[tuple[JobKind, int, int]] | None] = ContextVar(
    "pending_jobs", default=None
)


async def migrate(url: str):
    connection = await asyncpg.connect(url)
    try:
        async with connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(160304, 0)")
            await connection.execute(Path(__file__).with_name("schema.sql").read_text())
    finally:
        await connection.close()


class Database:
    def __init__(
        self, pool: asyncpg.Pool[asyncpg.Record], dispatch: DispatchJobs | None = None
    ):
        self._pool = pool
        self.dispatch = dispatch

    @classmethod
    async def open(cls, settings: Settings, *, dispatch: DispatchJobs | None = None):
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
    ):
        pool = await asyncpg.create_pool(
            url,
            min_size=1,
            max_size=workers + 8,
        )
        db = cls(pool, dispatch)
        try:
            async with db._control() as conn:
                await conn.fetchval("SELECT public.nllint_user_id()")
                privileged = await conn.fetchval("""
                    SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user
                """)
                if privileged:
                    raise RuntimeError(
                        "The nllint_runtime role must be subject to row-level security"
                    )
        except BaseException:
            await db.close()
            raise
        return db

    @asynccontextmanager
    async def _control(
        self, *, readonly: bool = False
    ) -> AsyncGenerator[asyncpg.pool.PoolConnectionProxy[asyncpg.Record]]:
        async with (
            self._pool.acquire() as connection,
            connection.transaction(
                isolation="repeatable_read" if readonly else None, readonly=readonly
            ),
        ):
            await connection.execute("SET LOCAL ROLE nllint_runtime")
            await connection.execute("SET LOCAL search_path=pg_catalog,public")
            yield connection

    @asynccontextmanager
    async def tenant(
        self, user_id: int, *, readonly: bool = False
    ) -> AsyncGenerator[asyncpg.pool.PoolConnectionProxy[asyncpg.Record]]:
        if type(user_id) is not int or user_id < 0:
            raise ValueError("An authenticated user ID is required")
        dispatch = self.dispatch
        pending: set[tuple[JobKind, int, int]] | None = (
            set() if dispatch is not None and not readonly else None
        )
        token = _pending.set(pending)
        try:
            async with self._control(readonly=readonly) as connection:
                await connection.execute(
                    "SELECT set_config('nllint.user_id',$1,true)", str(user_id)
                )
                yield connection
        finally:
            _pending.reset(token)
        if dispatch is not None and pending:
            try:
                await dispatch(
                    [
                        Job(user_id=user_id, kind=kind, id=id_, position=pos)
                        for kind, id_, pos in pending
                    ]
                )
            except Exception:
                logging.exception(
                    "Job submission failed after commit; scheduled sweep will retry"
                )

    async def lookup_key(self, digest: str):
        async with self._control() as conn:
            return await conn.fetchrow(
                "SELECT * FROM public.nllint_lookup_key($1)", digest
            )

    async def register(self, user_id: int):
        async with self._control() as conn:
            await conn.fetchval("SELECT public.nllint_register_user($1)", user_id)

    async def worker_users(self) -> list[int]:
        async with self._control() as conn:
            return [
                row[0]
                for row in await conn.fetch("SELECT public.nllint_worker_users()")
            ]

    async def reserve(self, provider: str, requests_per_minute: int) -> float:
        async with self._control() as conn:
            return float(
                await conn.fetchval(
                    "SELECT public.nllint_reserve_provider($1,$2)",
                    provider,
                    60 / requests_per_minute,
                )
            )

    @asynccontextmanager
    async def listen(self, wake: Callable[[object, int, str, object], None]):
        async with self._pool.acquire() as conn:
            await conn.add_listener("nllint_queue", wake)
            try:
                yield
            finally:
                if not conn.is_closed():
                    await conn.remove_listener("nllint_queue", wake)

    async def health(self):
        async with self._control() as conn:
            await conn.fetchval("SELECT 1")

    async def close(self):
        await self._pool.close()


# Keep these PostgreSQL advisory-lock namespaces stable across rolling upgrades.
_SLOT_NAMESPACE: dict[JobKind, int] = {"lint": 160305, "agent": 160309}


async def claim_worker_slot(
    conn: asyncpg.pool.PoolConnectionProxy[asyncpg.Record],
    kind: JobKind,
    slot: int | None,
) -> bool:
    """Local processes share numbered slots. Modal grants capacity before invocation."""
    if slot is None:
        return True
    return await conn.fetchval(
        "SELECT pg_try_advisory_xact_lock($1::int, $2::int)",
        _SLOT_NAMESPACE[kind],
        slot,
    )


async def notify_work(
    conn: asyncpg.pool.PoolConnectionProxy[asyncpg.Record],
    kind: JobKind,
    ids: Iterable[tuple[int] | tuple[int, int]],
):
    if (pending := _pending.get()) is not None:
        pending.update((kind, key[0], key[1] if len(key) == 2 else 0) for key in ids)
        return
    await conn.execute("SELECT pg_notify('nllint_queue', '')")


def identity(pair: asyncpg.Record) -> list[str]:
    return [
        pair[column]
        for column in (
            "file_path",
            "rule_path",
            "file_hash",
            "rule_hash",
            "prompt_hash",
        )
    ]
