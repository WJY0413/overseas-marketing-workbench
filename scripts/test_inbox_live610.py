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

    async def test_transition_wakes_visible_view_only_once_and_ends(self):
        previous = idle.view()
        try:
            idle._publish("正在连接收件箱")
            seen = idle.revision()
            request = asyncio.create_task(anext(idle.notification(seen)))
            await asyncio.sleep(0)
            idle._publish("后台收件已连接")
            current = await asyncio.wait_for(request, 1)
            self.assertEqual(idle.view(), (current, "后台收件已连接", False))
            idle._publish("后台收件已连接")
            self.assertEqual(idle.revision(), current)
            idle._publish("服务器不支持 IDLE，请手动刷新", terminal=True)
            self.assertTrue(idle.view()[2])
            self.assertNotEqual(idle.revision(), current)
        finally:
            idle._publish(previous[1], terminal=previous[2])

    async def test_stop_returns_terminal_status_even_on_early_return(self):
        from unittest.mock import patch
        previous = idle.view()
        worker = idle.Watcher("offline")
        try:
            with patch.object(worker, "_listen", lambda: worker.done.wait(5)):
                worker.start()
                await asyncio.to_thread(worker.close)
            self.assertFalse(worker.thread.is_alive())
            self.assertEqual(idle.view()[1:], ("后台收件已停止", True))
        finally:
            idle._publish(previous[1], terminal=previous[2])
