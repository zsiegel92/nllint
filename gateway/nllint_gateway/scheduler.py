import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress

from .db import Database

LOG = logging.getLogger(__name__)


class QueueScheduler:
    def __init__(self, db: Database):
        self.db = db
        self.signal = asyncio.Event()

    def wake(self, *_: object) -> None:
        waiting, self.signal = self.signal, asyncio.Event()
        waiting.set()

    async def run(
        self, slot: int, process: Callable[[int, int], Awaitable[bool]]
    ) -> None:
        offset = slot
        while True:
            wake = self.signal
            try:
                users = await self.db.worker_users()
                for index in range(len(users)):
                    position = (offset + index) % len(users)
                    if await process(slot, users[position]):
                        offset = position + 1
                        break
                else:
                    with suppress(TimeoutError):
                        _ = await asyncio.wait_for(wake.wait(), timeout=0.75)
            except Exception:
                LOG.exception("Queue worker failed")
                await asyncio.sleep(0.75)


async def stop_workers(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        _ = task.cancel()
    for task in tasks:
        with suppress(asyncio.CancelledError):
            await task
