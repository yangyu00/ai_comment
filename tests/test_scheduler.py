"""顺序调度器：顺序执行、失败即停、装饰器约束（离线）。"""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta

from ai_comment.tools.scheduler import SequentialTaskScheduler, schedule_at


class SequentialSchedulerTest(unittest.TestCase):
    def test_tasks_run_in_order(self):
        calls = []

        async def one(tag):
            calls.append(tag)
            return tag

        scheduler = SequentialTaskScheduler()
        trigger = datetime(2025, 12, 21, 18, 0)
        scheduler.create_batch(
            tasks=[(one, ("a",), {}), (one, ("b",), {}), (one, ("c",), {})],
            trigger_time=trigger,
        )
        asyncio.run(scheduler.start_sync())
        self.assertEqual(calls, ["a", "b", "c"])

    def test_failure_stops_batch(self):
        calls = []

        async def ok(tag):
            calls.append(tag)

        async def bad():
            raise RuntimeError("boom")

        scheduler = SequentialTaskScheduler()
        scheduler.create_batch(
            tasks=[(ok, ("a",), {}), (bad, (), {}), (ok, ("c",), {})],
            trigger_time=datetime(2025, 12, 21, 18, 0),
        )
        asyncio.run(scheduler.start_sync())
        self.assertEqual(calls, ["a"])
        self.assertEqual(scheduler.get_batch_status("2025-12-21"), {"status": "not_found"})

    def test_schedule_at_requires_coroutine_function(self):
        with self.assertRaises(TypeError):
            schedule_at(hour=18)(lambda: None)

    def test_schedule_at_wraps_coroutine(self):
        @schedule_at(hour=18, minute=5, day_of_month=31)
        async def job():
            return 1
        self.assertEqual(job.__name__, "job")
        self.assertTrue(asyncio.iscoroutinefunction(job))


if __name__ == "__main__":
    unittest.main(verbosity=2)
