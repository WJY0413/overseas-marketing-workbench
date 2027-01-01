"""No sockets, accounts or DB. Exercise the disposable IDLE notification wait."""

import asyncio
import unittest

from app.services import idle


class LiveInbox(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        self.assertFalse(idle._waiters)

    async def test_commit_before_registration_returns_immediately(self):
        seen = idle.revision()
        idle._publish()
        self.assertEqual(
            await asyncio.wait_for(anext(idle.notification(seen)), 1), idle.revision()
        )

    async def test_concurrent_views_get_one_revision_without_blocking_publisher(self):
        seen = idle.revision()
        tasks = [
            asyncio.create_task(anext(idle.notification(seen))) for _ in range(4)
        ]
        await asyncio.sleep(0)
        self.assertEqual(len(idle._waiters), 4)
        self.assertEqual(await anext(idle.notification(seen)), "busy")
        await asyncio.to_thread(idle._publish)
        results = await asyncio.wait_for(asyncio.gather(*tasks), 1)
        self.assertNotEqual(seen, idle.revision())
        self.assertEqual(results, [idle.revision()] * 4)

    async def test_client_abort_releases_wait_without_update(self):
        seen = idle.revision()
        request = asyncio.create_task(anext(idle.notification(seen)))
        await asyncio.sleep(0)
        self.assertEqual(len(idle._waiters), 1)
        request.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await request
        self.assertEqual(idle.revision(), seen)
