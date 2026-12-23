"""顺序调度器：顺序执行、失败即停并上抛、可等待启动、装饰器约束（离线）。"""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime

from ai_comment.runtime.scheduler import BatchFailedError, SequentialTaskScheduler, schedule_at


class SequentialSchedulerTest(unittest.TestCase):
    def test_tasks_run_in_order(self):
        calls = []

        async def one(tag):
            calls.append(tag)
            return tag

        scheduler = SequentialTaskScheduler()
        scheduler.create_batch(
            tasks=[(one, ("a",), {}), (one, ("b",), {}), (one, ("c",), {})],
            trigger_time=datetime(2025, 12, 21, 18, 0),
        )
        asyncio.run(scheduler.run())
        self.assertEqual(calls, ["a", "b", "c"])
        self.assertEqual(scheduler._batches, [])

    def test_batches_are_sorted_by_trigger_time(self):
        calls = []

        async def one(tag):
            calls.append(tag)

        scheduler = SequentialTaskScheduler()
        scheduler.create_batch([(one, ("later",), {})], datetime(2025, 12, 22))
        scheduler.create_batch([(one, ("earlier",), {})], datetime(2025, 12, 21))
        asyncio.run(scheduler.run())
        self.assertEqual(calls, ["earlier", "later"])

    def test_failure_stops_batch_and_raises(self):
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
        with self.assertRaises(BatchFailedError) as ctx:
            asyncio.run(scheduler.run())
        self.assertIsInstance(ctx.exception.cause, RuntimeError)
        self.assertEqual(ctx.exception.trigger_date, "2025-12-21")
        self.assertEqual(calls, ["a"])

    def test_run_is_awaitable_and_waits(self):
        done = []

        async def slow():
            await asyncio.sleep(0.05)
            done.append(1)

        async def go():
            scheduler = SequentialTaskScheduler()
            scheduler.create_batch([(slow, (), {})], datetime(2025, 12, 21))
            await scheduler.run()
            return bool(done)

        self.assertTrue(asyncio.run(go()))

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
