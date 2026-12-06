"""Post-commit dispatch must never publish rolled-back work."""

import os
import unittest
from unittest.mock import AsyncMock

from pydantic import ValidationError

from nllint_gateway.db import Database, claim_worker_slot, notify_work
from nllint_gateway.dispatch import Job


class JobPayloadTest(unittest.TestCase):
    def test_worker_rejects_invalid_payload_before_processing(self):
        for payload in (
            '{"kind":"lint","id":"12","user_id":3}',
            '{"kind":"lint","id":12,"user_id":3,"unknown":1}',
        ):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                _ = Job.receive(payload, "lint")
        with self.assertRaises(ValueError):
            _ = Job.receive('{"kind":"agent","id":12,"user_id":3}', "lint")


@unittest.skipUnless(os.getenv("NLLINT_TEST_DATABASE_URL"), "needs disposable Postgres")
class JobDispatchTest(unittest.IsolatedAsyncioTestCase):
    async def test_dispatch_after_commit_only(self):
        db = await Database.connect(os.environ["NLLINT_TEST_DATABASE_URL"])
        self.addAsyncCleanup(db.close)
        db.dispatch = AsyncMock()

        with self.assertRaises(ValueError):
            async with db.tenant(1) as conn:
                await notify_work(conn, "lint", [(17,)])
                raise ValueError("rollback")
        db.dispatch.assert_not_awaited()

        async with db.tenant(2) as conn:
            await notify_work(conn, "agent", [(18, 1), (18, 1)])
            db.dispatch.assert_not_awaited()
        db.dispatch.assert_awaited_once_with(
            [Job(user_id=2, kind="agent", id=18, position=1)]
        )

    async def test_worker_slots_are_exclusive_within_each_pool(self):
        db = await Database.connect(os.environ["NLLINT_TEST_DATABASE_URL"])
        self.addAsyncCleanup(db.close)
        async with db.tenant(1) as first, db.tenant(2) as second:
            self.assertTrue(await claim_worker_slot(first, "agent", 0))
            self.assertFalse(await claim_worker_slot(second, "agent", 0))
            self.assertTrue(await claim_worker_slot(second, "lint", 0))
            self.assertFalse(await claim_worker_slot(first, "lint", 0))
