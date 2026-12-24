"""运行时保障：跨进程锁、SFTP 超时、原子下载/写、常驻每日清理（离线）。"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_comment import cli
from ai_comment.clients import sftp_client
from ai_comment.config.settings import Settings
from ai_comment.pipeline.atomic_io import atomic_download, atomic_text_write, part_path
from ai_comment.runtime import lock as file_lock
from ai_comment.runtime.retention import cleanup


class FileLockTest(unittest.TestCase):
    def test_exclusive_and_releasable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "output" / ".batch.lock"
            fd = file_lock.acquire(path)
            self.assertIsNotNone(fd)
            self.assertIsNone(file_lock.acquire(path))
            file_lock.release(fd)
            fd2 = file_lock.acquire(path)
            self.assertIsNotNone(fd2)
            file_lock.release(fd2)

    def test_unsupported_platform_returns_sentinel(self):
        with patch.object(file_lock, "fcntl", None), tempfile.TemporaryDirectory() as tmp:
            fd = file_lock.acquire(Path(tmp) / "output" / ".batch.lock")
            self.assertIs(fd, file_lock.UNSUPPORTED)
            self.assertIsNotNone(fd)  # CLI 只把 None 解释为「锁被占用」
            file_lock.release(fd)


class SftpTimeoutTest(unittest.TestCase):
    def test_connect_passes_timeouts(self):
        calls = {}

        class FakeSSH:
            def set_missing_host_key_policy(self, policy):
                pass

            def connect(self, *args, **kwargs):
                calls["args"] = args
                calls["kwargs"] = kwargs

        class FakeParamiko:
            SSHClient = FakeSSH

            @staticmethod
            def AutoAddPolicy():
                return object()

        config = {"SFTP_HOSTNAME": "host", "SFTP_PORT": 22,
                  "SFTP_USERNAME": "user", "SFTP_PASSWORD": "pwd"}
        with patch.dict(sys.modules, {"paramiko": FakeParamiko}):
            sftp_client.connect(config)
        self.assertEqual(calls["args"][:4], ("host", 22, "user", "pwd"))
        for key in ("timeout", "banner_timeout", "auth_timeout"):
            self.assertIn(key, calls["kwargs"])
        self.assertGreater(sftp_client.CHANNEL_TIMEOUT, 0)


class AtomicIoTest(unittest.TestCase):
    def test_atomic_text_write_replaces_on_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "WA028520251221000000.csv"
            with atomic_text_write(target) as file:
                file.write("row\n")
                self.assertFalse(target.exists())
                self.assertTrue(Path(part_path(target)).exists())
            self.assertEqual(target.read_text(encoding="utf-8"), "row\n")
            self.assertFalse(Path(part_path(target)).exists())

    def test_atomic_text_write_cleans_part_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "x.csv"
            with self.assertRaises(RuntimeError):
                with atomic_text_write(target) as file:
                    file.write("row\n")
                    raise RuntimeError("boom")
            self.assertFalse(target.exists())
            self.assertFalse(Path(part_path(target)).exists())

    def test_atomic_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "F0921920251221000000.csv"

            def fetch(part):
                Path(part).write_text("input\n", encoding="utf-8")
                self.assertFalse(target.exists())

            atomic_download(fetch, target)
            self.assertEqual(target.read_text(encoding="utf-8"), "input\n")
            self.assertFalse(Path(part_path(target)).exists())

    def test_atomic_download_failure_leaves_no_partial_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "F0921920251221000000.csv"

            def fetch(part):
                Path(part).write_text("truncated", encoding="utf-8")
                raise IOError("connection lost")

            with self.assertRaises(IOError):
                atomic_download(fetch, target)
            self.assertFalse(target.exists())
            self.assertFalse(Path(part_path(target)).exists())

    def test_part_path_is_process_scoped(self):
        self.assertEqual(part_path("x.csv"), f"x.csv.{os.getpid()}.part")
        self.assertTrue(part_path("x.csv").endswith(".part"))


class ScheduledLifecycleTest(unittest.TestCase):
    def test_cycle_cleans_up_and_releases_lock(self):
        calls = []

        async def fake_run(self):
            calls.append("run")

        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings.from_env({"AC_LOCAL_OUTPUT_DIR": str(Path(tmp) / "output")})
            with patch.object(cli, "schedule_at", lambda **kwargs: (lambda func: func)), \
                 patch.object(cli.SequentialTaskScheduler, "run", fake_run), \
                 patch.object(cli, "cleanup", lambda s: calls.append(("cleanup", s))), \
                 patch.object(cli.file_lock, "acquire", lambda p: 42), \
                 patch.object(cli.file_lock, "release", lambda fd: calls.append(("release", fd))):
                asyncio.run(cli.run_scheduled(settings))
        self.assertIn("run", calls)
        self.assertIn(("cleanup", settings), calls)
        self.assertIn(("release", 42), calls)

    def test_budget_leaves_gap_before_next_wakeup(self):
        """超期兜底跟随业务线唤起周期，不再由孤立常量锁死日度口径。"""
        daily = Settings.from_env({})
        self.assertEqual(daily.schedule_cycle_seconds(), 86400)
        budget = daily.delay_second + daily.interval_seconds * max(1, daily.retry_times)
        self.assertLess(budget + cli.FINISH_MARGIN_SECONDS, daily.schedule_cycle_seconds())

        monthly = Settings.from_env({"AC_PROFILE": "suixiao"})
        self.assertEqual(monthly.schedule_cycle_seconds(), 86400 * 28)
        monthly_budget = (monthly.delay_second
                          + monthly.interval_seconds * max(1, monthly.retry_times))
        self.assertLess(monthly_budget + cli.FINISH_MARGIN_SECONDS,
                        monthly.schedule_cycle_seconds())

    def test_cycle_runs_when_cross_process_lock_unsupported(self):
        """fcntl 不可用时不得被当成「另一实例持有锁」而跳过全部调度。"""
        calls = []

        async def fake_run(self):
            calls.append("run")

        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings.from_env({"AC_LOCAL_OUTPUT_DIR": str(Path(tmp) / "output")})
            with patch.object(cli, "schedule_at", lambda **kwargs: (lambda func: func)), \
                 patch.object(cli.SequentialTaskScheduler, "run", fake_run), \
                 patch.object(cli, "cleanup", lambda s: calls.append(("cleanup", s))), \
                 patch.object(cli.file_lock, "acquire", lambda p: cli.file_lock.UNSUPPORTED), \
                 patch.object(cli.file_lock, "release", lambda fd: calls.append(("release", fd))):
                asyncio.run(cli.run_scheduled(settings))
        self.assertIn("run", calls)

    def test_retention_protects_fresh_part(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "output"
            out.mkdir()
            (out / "WA028520251221000000.csv.part").write_text("active", encoding="utf-8")
            settings = Settings.from_env({
                "AC_LOCAL_OUTPUT_DIR": str(out),
                "AC_RETENTION_DRY_RUN": "false",
            })
            result = cleanup(settings)
            self.assertEqual(result["removed"], [])
            self.assertTrue((out / "WA028520251221000000.csv.part").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
