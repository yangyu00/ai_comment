"""回归：状态心跳、健康检查、跨进程配额、监督/补跑/时钟/清理口径（离线）。"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from ai_comment import cli
from ai_comment.clients.model_client import ModelClient
from ai_comment.config import settings as sm
from ai_comment.config.settings import Settings
from ai_comment.runtime import healthcheck, model_quota, status as batch_status
from ai_comment.runtime import scheduler as scheduler_mod

TRIGGER = datetime(2025, 12, 21)


def _settings(root: Path, **extra) -> Settings:
    (root / "inbox").mkdir(exist_ok=True)
    (root / "output").mkdir(exist_ok=True)
    return Settings.from_env({
        "AC_LOCAL_INPUT_DIR": str(root / "inbox"),
        "AC_LOCAL_OUTPUT_DIR": str(root / "output"),
        **extra,
    })


class StatusFileTest(unittest.TestCase):
    def test_start_and_result_are_observable(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp))
            batch_status.record_start(s)
            path = batch_status.status_path(s)
            self.assertEqual(path.name, ".batch.frontline.status")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["phase"], "running")
            self.assertTrue(data["batch_started_at"])
            self.assertEqual(data["stale_seconds"], s.status_stale_seconds)
            self.assertTrue(data["heartbeat_at"])

            batch_status.record_heartbeat(s)
            self.assertEqual(batch_status.read_status(s)["phase"], "running")

            batch_status.record_result(s, "failure", RuntimeError("boom"))
            data = batch_status.read_status(s)
            self.assertEqual(data["last_result"], "failure")
            self.assertEqual(data["consecutive_failures"], 1)
            self.assertIn("boom", data["last_error"])
            self.assertEqual(data["phase"], "idle")
            self.assertTrue(data["last_failure_at"])

            batch_status.record_result(s, "success")
            data = batch_status.read_status(s)
            self.assertEqual(data["consecutive_failures"], 0)
            self.assertIsNone(data["last_error"])
            self.assertTrue(data["last_success_at"])

    def test_missing_directory_does_not_create_files_or_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp), AC_LOCAL_OUTPUT_DIR=str(Path(tmp) / "absent"))
            batch_status.record_start(s)
            batch_status.record_result(s, "failure", "x")
            self.assertFalse((Path(tmp) / "absent").exists())

    def test_corrupted_status_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp))
            batch_status.status_path(s).write_text("{broken", encoding="utf-8")
            self.assertEqual(batch_status.read_status(s), {})
            batch_status.record_result(s, "success")
            self.assertEqual(batch_status.read_status(s)["last_result"], "success")


class HealthcheckTest(unittest.TestCase):
    def _no_proc(self, tmp):
        return patch.object(healthcheck, "_PROC_CMDLINE", Path(tmp) / "no-proc")

    def test_no_status_file_is_healthy_at_startup(self):
        with tempfile.TemporaryDirectory() as tmp, self._no_proc(tmp):
            ok, reason = healthcheck.check(Path(tmp))
            self.assertTrue(ok)
            self.assertIn("启动期", reason)

    def test_stale_heartbeat_is_unhealthy(self):
        with tempfile.TemporaryDirectory() as tmp, self._no_proc(tmp):
            root = Path(tmp)
            s = _settings(root)
            batch_status.record_idle(s)
            now = datetime.now()
            ok, reason = healthcheck.check(root, now=now)
            self.assertTrue(ok, reason)
            ok, reason = healthcheck.check(root, now=now.replace(year=now.year + 1))
            self.assertFalse(ok)
            self.assertIn("心跳已陈旧", reason)

    def test_broken_status_is_unhealthy(self):
        with tempfile.TemporaryDirectory() as tmp, self._no_proc(tmp):
            root = Path(tmp)
            out = root / "output"
            out.mkdir()
            (out / ".batch.frontline.status").write_text("nope", encoding="utf-8")
            ok, reason = healthcheck.check(root)
            self.assertFalse(ok)
            self.assertIn("无法解析", reason)

    def test_failure_threshold_is_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp, self._no_proc(tmp):
            root = Path(tmp)
            s = _settings(root)
            batch_status.record_result(s, "failure", "boom")
            self.assertTrue(healthcheck.check(root)[0])
            with patch.dict(os.environ, {"AI_COMMENT_FAILURE_UNHEALTHY_THRESHOLD": "1"}):
                ok, reason = healthcheck.check(root)
            self.assertFalse(ok)
            self.assertIn("连续失败", reason)


class CrossProcessQuotaTest(unittest.TestCase):
    @unittest.skipUnless(model_quota.fcntl, "目标平台无 fcntl，配额退化为进程内信号量")
    def test_quota_is_shared_across_instances_in_same_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            # 两个实例指向同一 token 目录，模拟常驻容器与补跑容器
            quota_a = model_quota.build(directory, 2)
            quota_b = model_quota.build(directory, 2)
            self.assertIsInstance(quota_a, model_quota.CrossProcessQuota)
            self.assertEqual(quota_a._value, 2)
            active = [0, 0]

            async def scenario():
                async def worker(quota, index):
                    async with quota:
                        active[index] += 1
                        await asyncio.sleep(0.02)
                        self.assertLessEqual(active[0] + active[1], 2)
                        active[index] -= 1

                await asyncio.gather(*(worker(quota_a if i % 2 else quota_b, i % 2)
                                       for i in range(8)))

            asyncio.run(scenario())
            self.assertEqual(len(list(directory.glob(".model_quota.*.token"))), 2)

    def test_pipeline_forwards_quota_at_chunk_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp))
            quota = model_quota.build(Path(tmp) / "output", 3)

            async def scenario():
                cli._MODEL_SEMAPHORE.set(quota)
                cfg = cli._task_pipeline(s, TRIGGER)[0][1][0]
                return cfg, ModelClient(cfg)._semaphore

            cfg, semaphore = asyncio.run(scenario())
            cli._MODEL_SEMAPHORE.set(None)
            self.assertIs(cfg["BATCH_QUOTA"], quota)
            self.assertNotIn("GLOBAL_QUOTA", cfg)
            # 跨进程配额不再挂到每条请求上；块内只做进程内限流
            self.assertIsInstance(semaphore, asyncio.Semaphore)
            self.assertEqual(semaphore._value, s.model_concurrency)

    def test_quota_is_acquired_once_per_chunk(self):
        """两个分块只占两次 token，而不是逐条请求获取。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s = _settings(root)
            input_path = root / "inbox" / "F0921920251221000000.csv"
            rows = [("\t".join(["v"] * 18 + ["\\N", "1"])) for _ in range(3)]
            input_path.write_text("\n".join(rows) + "\n", encoding="utf-8")
            cfg = s.transport_config(TRIGGER)
            cfg["INPUT_PATH"] = str(input_path)
            cfg["OUTPUT_PATH"] = str(root / "output" / "WA028520251221000000.csv")
            cfg["BATCH_SIZE"] = 2

            class CountingQuota:
                def __init__(self): self.enters = 0
                async def __aenter__(self): self.enters += 1; return self
                async def __aexit__(self, *exc): return None

            quota = CountingQuota()
            cfg["BATCH_QUOTA"] = quota

            async def fake_batch(model_api, sys_contents, user_contents):
                return ["能力定位：甲\n关键数据参照：乙\n针对性训练建议：丙"
                        for _ in sys_contents]

            from ai_comment.pipeline import generate
            with patch.object(generate, "async_llm_batch_queries", fake_batch):
                asyncio.run(generate.ai_comment(cfg))
            self.assertEqual(quota.enters, 2)


class SupervisorAndCatchUpTest(unittest.TestCase):
    def test_catch_up_is_attempted_once_per_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            s = Settings.from_env({
                "AC_PROFILE": "suixiao",
                "AC_LOCAL_INPUT_DIR": str(root / "inbox"),
                "AC_LOCAL_OUTPUT_DIR": str(root / "output"),
            })
            now = datetime(2026, 12, 3, 1, 0)
            calls = []

            async def fake_cycle(settings):
                calls.append(settings.profile)

            attempted: set[str] = set()
            with patch.object(cli, "_run_batch_cycle", fake_cycle):
                asyncio.run(cli._catch_up_if_missed(s, now=now, attempted=attempted))
                asyncio.run(cli._catch_up_if_missed(s, now=now, attempted=attempted))
            self.assertEqual(calls, ["suixiao"])
            self.assertEqual(attempted, {"suixiao"})

    def test_run_scheduled_uses_process_level_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings(Path(tmp))
            seen = []

            async def fake_catch_up(settings, **kwargs):
                seen.append(kwargs.get("attempted"))

            async def stop(*args, **kwargs):
                raise RuntimeError("stop")

            with patch.object(cli, "_catch_up_if_missed", fake_catch_up), \
                 patch.object(cli, "schedule_at", lambda **kw: (lambda func: stop)):
                with self.assertRaises(RuntimeError):
                    asyncio.run(cli.run_scheduled(s))
            self.assertEqual(seen, [cli._CATCH_UP_ATTEMPTED])

    def test_backoff_resets_after_stable_run(self):
        m = {"frontline": Settings.from_env({}, profile="frontline")}
        calls = []

        async def fake_run_scheduled(settings):
            calls.append(settings.profile)
            if len(calls) == 1:
                raise RuntimeError("boom")

        with patch.object(cli, "run_scheduled", fake_run_scheduled), \
             patch.object(cli, "SUPERVISOR_BACKOFF_SECONDS", 0), \
             patch.object(cli, "SUPERVISOR_RESET_SECONDS", 0), \
             self.assertLogs("ai_comment.cli", level="INFO") as logs:
            asyncio.run(cli._supervise_profile(m["frontline"]))
        self.assertEqual(len(calls), 2)
        self.assertTrue(any("监督退避复位" in line for line in logs.output))

    def test_timeout_records_failure_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = replace(_settings(Path(tmp)), cancel_grace_seconds=0)

            async def timeout(coro, *args, **kwargs):
                if hasattr(coro, "close"):
                    coro.close()  # wait_for 未接管，显式关闭避免未 await 告警
                raise TimeoutError("budget exhausted")

            with patch.object(cli.asyncio, "wait_for", timeout), \
                 patch.object(cli, "cleanup", lambda s, **kw: None), \
                 patch.object(cli.file_lock, "acquire", lambda p: 42), \
                 patch.object(cli.file_lock, "release", lambda fd: None):
                with self.assertRaises(TimeoutError):
                    asyncio.run(cli._run_batch_cycle(s))
            data = batch_status.read_status(s)
            self.assertEqual(data["last_result"], "failure")
            self.assertIn("超期", data["last_error"])

    def test_heartbeat_during_long_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = replace(_settings(Path(tmp)), status_heartbeat_seconds=0.01)
            event = threading.Event()
            task = asyncio.run(self._beat(s, event))
            self.assertTrue(task.done())
            self.assertTrue(batch_status.status_path(s).exists())

    @staticmethod
    async def _beat(settings, event):
        task = asyncio.create_task(cli._heartbeat_loop(settings, event, 0.01))
        await asyncio.sleep(0.035)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return task


class ClockAndCleanupScopeTest(unittest.TestCase):
    def test_wakeup_rechecks_wall_clock(self):
        sleeps = []
        called = []

        class FakeDatetime(datetime):
            seq: list = []

            @classmethod
            def now(cls, tz=None):
                return cls.seq.pop(0) if len(cls.seq) > 1 else cls.seq[0]

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        async def job():
            called.append(1)
            raise RuntimeError("stop")

        FakeDatetime.seq = [
            FakeDatetime(2026, 12, 25, 10, 0, 0),   # 计算 next_run
            FakeDatetime(2026, 12, 25, 17, 59, 0),  # 第一次复核：还差 60s
            FakeDatetime(2026, 12, 25, 18, 0, 1),   # 第二次复核：已到达
            FakeDatetime(2026, 12, 25, 18, 0, 1),   # late_seconds 计算
        ]
        with patch.object(scheduler_mod, "datetime", FakeDatetime), \
             patch.object(scheduler_mod.asyncio, "sleep", fake_sleep):
            wrapper = scheduler_mod.schedule_at(hour=18)(job)
            with self.assertRaises(RuntimeError):
                asyncio.run(wrapper())
        self.assertEqual(sleeps, [28800, 60])
        self.assertEqual(called, [1])

    def test_once_cleanup_is_limited_to_target_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            m = {n: Settings.from_env({
                "AC_PROFILE": n,
                "AC_LOCAL_INPUT_DIR": str(root / "inbox"),
                "AC_LOCAL_OUTPUT_DIR": str(root / "output"),
            }) for n in ("frontline", "suixiao", "zhixiao")}
            seen = []
            args = cli.parse_args(["--once", "2025-12-21", "--profile", "suixiao"])
            with patch.object(cli, "cleanup", lambda s: seen.append(s.profile)), \
                 patch.object(cli, "run_pipeline", new_callable=AsyncMock):
                asyncio.run(cli.run(m, args))
            self.assertEqual(seen, ["suixiao"])

    def test_project_root_can_be_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"AC_PROJECT_ROOT": tmp}):
                self.assertEqual(sm._resolve_project_root(), Path(tmp).resolve())
            with patch.dict(os.environ, {"AC_PROJECT_ROOT": ""}):
                self.assertEqual(sm._resolve_project_root(), Path.cwd())


if __name__ == "__main__":
    unittest.main(verbosity=2)
