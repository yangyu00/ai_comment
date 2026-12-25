"""CLI 参数解析、退出码契约与 --check 离线自检（不连外部服务）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
import asyncio
import os
import tempfile
import unittest

from ai_comment import cli
from ai_comment.cli import main, parse_args, parse_trigger_date
from ai_comment.clients import sftp_client
from ai_comment.config.settings import ConfigurationError, Settings
from ai_comment.pipeline import fetch as fetch_mod, upload as upload_mod
from ai_comment.pipeline.generate import PipelineResultError, ai_comment
from ai_comment.profiles import PROFILE_NAMES, get_profile
from ai_comment.runtime.scheduler import SequentialTaskScheduler



FULL_ENV = {
    "AC_SFTP_HOST": "sftp.example",
    "AC_SFTP_USER": "user",
    "AC_SFTP_PASSWORD": "pwd",
    "AC_MODEL_BASE_URL": "http://model/v1/chat/completions",
    "AC_MODEL_NAME": "Qwen",
    "AC_MODEL_KEY": "key",
}


class CliArgsTest(unittest.TestCase):
    def test_date_formats(self):
        for raw in ("2025-12-21", "20251221", "20251221000000"):
            self.assertEqual(parse_trigger_date(raw), datetime(2025, 12, 21))
        with self.assertRaises(ConfigurationError):
            parse_trigger_date("not-a-date")

    def test_mutually_exclusive(self):
        for argv in (["--once", "2025-12-21", "--cleanup-only"],
                     ["--check", "--once", "2025-12-21"],
                     ["--spec", "2"],
                     ["--spec", "4", "--once", "2025-12-21"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                parse_args(argv)

    def test_valid_args(self):
        args = parse_args(["--once", "2025-12-21", "--profile", "frontline",
                           "--spec", "2", "--log-level", "DEBUG"])
        self.assertEqual((args.once, args.spec, args.log_level), ("2025-12-21", 2, "DEBUG"))

    def test_check_runs_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "AC_LOCAL_INPUT_DIR": os.path.join(tmp, "inbox"),
                "AC_LOCAL_OUTPUT_DIR": os.path.join(tmp, "output"),
            }
            with patch.dict(os.environ, env, clear=False):
                self.assertEqual(main(["--check", "--no-env-file"]), 0)

    def test_check_has_no_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "AC_LOCAL_INPUT_DIR": os.path.join(tmp, "inbox"),
                "AC_LOCAL_OUTPUT_DIR": os.path.join(tmp, "output"),
            }
            with patch.dict(os.environ, env, clear=False):
                self.assertEqual(main(["--check", "--no-env-file"]), 0)
            self.assertFalse(Path(env["AC_LOCAL_INPUT_DIR"]).exists())
            self.assertFalse(Path(env["AC_LOCAL_OUTPUT_DIR"]).exists())

    def test_invalid_date_is_configuration_error(self):
        with patch.dict(os.environ, FULL_ENV, clear=False):
            self.assertEqual(
                main(["--once", "not-a-date", "--profile", "frontline", "--no-env-file"]), 2)


# ---- 由按轮次归档的测试文件归并而来（按模块归属）----
TRIGGER = datetime(2025, 12, 21)

class ExitCodeContractTest(unittest.TestCase):
    """调度器包装后的连接类故障，仍必须归到退出码 2。"""

    def test_wrapped_connection_error_maps_to_2(self):
        from ai_comment.runtime.scheduler import BatchFailedError

        async def boom(*args, **kwargs):
            scheduler = SequentialTaskScheduler()

            async def bad():
                raise sftp_client.SftpConnectionError("认证失败")

            scheduler.create_batch([(bad, (), {})], TRIGGER)
            await scheduler.run()

        with patch.dict(os.environ, FULL_ENV, clear=False), patch.object(cli, "run", boom):
            self.assertEqual(cli.main(["--once", "2025-12-21", "--profile",
                                       "frontline", "--no-env-file"]), 2)
        self.assertTrue(issubclass(BatchFailedError, RuntimeError))

    def test_upload_wrapped_connection_error_maps_to_2(self):
        async def boom(*args, **kwargs):
            err = upload_mod.SftpUploadError("认证/信道类故障")
            err.__cause__ = sftp_client.SftpConnectionError("认证失败")
            raise err

        with patch.dict(os.environ, FULL_ENV, clear=False), patch.object(cli, "run", boom):
            self.assertEqual(cli.main(["--once", "2025-12-21", "--profile",
                                       "frontline", "--no-env-file"]), 2)

    def test_genuine_runtime_error_still_maps_to_3(self):
        async def boom(*args, **kwargs):
            raise RuntimeError("真运行故障")

        with patch.dict(os.environ, FULL_ENV, clear=False), patch.object(cli, "run", boom):
            self.assertEqual(cli.main(["--once", "2025-12-21", "--profile",
                                       "frontline", "--no-env-file"]), 3)
class BatchBudgetTest(unittest.TestCase):
    def test_budget_includes_io_overhead_and_upload_reserve(self):
        s = Settings.from_env({})
        naive = s.delay_second + s.interval_seconds * max(1, s.retry_times)
        self.assertGreater(cli.compute_batch_budget(s), naive)
        self.assertGreaterEqual(cli.compute_batch_budget(s),
                                naive + s.retry_times * cli.SFTP_ATTEMPT_IO_OVERHEAD
                                + cli.compute_upload_reserve(s))
        self.assertEqual(cli.SFTP_ATTEMPT_IO_OVERHEAD,
                         sftp_client.CONNECT_TIMEOUT + sftp_client.BANNER_TIMEOUT
                         + sftp_client.AUTH_TIMEOUT + sftp_client.CHANNEL_TIMEOUT)

    def test_task_pipeline_forwards_deadline(self):
        s = Settings.from_env({})
        deadline = datetime.now() + timedelta(seconds=10)
        cfg = cli._task_pipeline(s, TRIGGER, fetch_deadline=deadline)[0][1][0]
        self.assertIs(cfg["FETCH_DEADLINE"], deadline)

    def test_fetch_stops_before_deadline_without_io(self):
        cfg = {
            "trigger_time": TRIGGER,
            "INTERVAL_SECONDS": 600,
            "RETRY_TIMES": 3,
            "REMOTE_INPUT_PATH": "/remote/x",
            "INPUT_PATH": "/tmp/never",
            "FETCH_DEADLINE": datetime.now() - timedelta(seconds=1),
        }
        with patch.object(fetch_mod.sftp_client, "connect", lambda c: self.fail("不应连接")):
            with self.assertRaises(fetch_mod.SftpFetchError) as ctx:
                asyncio.run(fetch_mod.sftp_get(cfg))
        self.assertIn("已达批次截止时间", str(ctx.exception))
class CatchUpTest(unittest.TestCase):
    """月度窗口刚过且产物缺失 → 启动时补跑；旧窗口 / 日线 / 已有产物不补。"""

    def _monthly(self, root, **extra):
        return Settings.from_env({
            "AC_PROFILE": "suixiao",
            "AC_LOCAL_INPUT_DIR": str(root / "inbox"),
            "AC_LOCAL_OUTPUT_DIR": str(root / "output"),
            **extra,
        })

    def _run(self, settings, now):
        calls = []

        async def fake_cycle(s):
            calls.append(s.profile)

        with patch.object(cli, "_run_batch_cycle", fake_cycle):
            asyncio.run(cli._catch_up_if_missed(settings, now=now))
        return calls

    def test_missed_window_triggers_catch_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            s = self._monthly(root)
            now = datetime(2026, 12, 3, 1, 0)  # 12/02 00:05 刚过
            self.assertEqual(self._run(s, now), ["suixiao"])

    def test_existing_output_skips_catch_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            s = self._monthly(root)
            (s.output_path(s.trigger_time(datetime(2026, 12, 3, 1, 0)))).write_text("ok")
            self.assertEqual(self._run(s, datetime(2026, 12, 3, 1, 0)), [])

    def test_stale_window_skips_catch_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            s = self._monthly(root)
            self.assertEqual(self._run(s, datetime(2026, 12, 24)), [])

    def test_before_due_skips_catch_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            s = self._monthly(root)
            self.assertEqual(self._run(s, datetime(2026, 12, 1, 23, 0)), [])

    def test_daily_profile_never_catches_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            s = Settings.from_env({"AC_LOCAL_OUTPUT_DIR": str(root / "output")})
            self.assertEqual(self._run(s, datetime(2026, 12, 24)), [])

    def test_switch_disables_catch_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            s = self._monthly(root, AC_CATCH_UP_ON_START="false")
            self.assertEqual(self._run(s, datetime(2026, 12, 3, 1, 0)), [])
class ResilienceTest(unittest.TestCase):
    def test_profile_failure_only_restarts_that_line(self):
        m = {n: Settings.from_env({}, profile=n) for n in PROFILE_NAMES}
        calls = []

        async def fake_run_scheduled(settings):
            calls.append(settings.profile)
            if settings.profile == "suixiao" and calls.count("suixiao") == 1:
                raise RuntimeError("boom")

        with patch.object(cli, "run_scheduled", fake_run_scheduled), \
             patch.object(cli, "SUPERVISOR_BACKOFF_SECONDS", 0):
            asyncio.run(cli.run_all_scheduled(m))
        self.assertEqual(sorted(calls), sorted((*PROFILE_NAMES, "suixiao")))
        for name in PROFILE_NAMES:
            self.assertEqual(calls.count(name), 2 if name == "suixiao" else 1)

    def test_bad_env_file_maps_to_exit_code_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.env"
            bad.write_bytes(b'\xff\xfe\x00bad')
            self.assertEqual(cli.main(["--check", "--env-file", str(bad)]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
