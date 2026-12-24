"""本轮整改回归：退出码分型、异常分型、回传重试、预算、启动补跑、列数契约（离线）。"""

from __future__ import annotations

import asyncio
import os
import socket
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from ai_comment import cli
from ai_comment.clients import sftp_client
from ai_comment.clients.model_client import ModelClient
from ai_comment.config import settings as sm
from ai_comment.config.settings import Settings
from ai_comment.pipeline import fetch as fetch_mod
from ai_comment.pipeline import upload as upload_mod
from ai_comment.pipeline.generate import PipelineResultError, ai_comment
from ai_comment.runtime.scheduler import SequentialTaskScheduler

ROOT = Path(__file__).resolve().parent.parent
TRIGGER = datetime(2025, 12, 21)

FULL_ENV = {
    "AC_SFTP_HOST": "sftp.example",
    "AC_SFTP_USER": "user",
    "AC_SFTP_PASSWORD": "pwd",
    "AC_MODEL_BASE_URL": "http://model/v1/chat/completions",
    "AC_MODEL_NAME": "Qwen",
    "AC_MODEL_KEY": "key",
}


class AuthenticationException(Exception):
    """离线替身：类名与 paramiko.AuthenticationException 一致，供异常分型使用。"""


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


class ConnectClassificationTest(unittest.TestCase):
    """DNS 抖动 / 超时 / 拒绝连接应可重试，认证与参数错误应快速失败。"""

    class _FakeSSH:
        def __init__(self, exc):
            self.exc = exc

        def set_missing_host_key_policy(self, policy):
            pass

        def connect(self, *args, **kwargs):
            raise self.exc

        def close(self):
            pass

    def _connect(self, exc):
        fake = types.ModuleType("paramiko")
        fake.SSHClient = lambda: self._FakeSSH(exc)
        fake.AutoAddPolicy = lambda: object()
        fake.AuthenticationException = AuthenticationException
        with patch.dict(sys.modules, {"paramiko": fake}):
            return sftp_client.connect({"SFTP_HOSTNAME": "h", "SFTP_PORT": 22,
                                        "SFTP_USERNAME": "u", "SFTP_PASSWORD": "p"})

    def test_transient_socket_errors_are_retryable(self):
        for exc in (socket.timeout("timed out"), ConnectionRefusedError("refused"),
                    socket.gaierror("dns"), EOFError("eof")):
            with self.subTest(exc=type(exc).__name__):
                with self.assertRaises(sftp_client.RemoteNotReadyError):
                    self._connect(exc)

    def test_auth_and_param_errors_fail_fast(self):
        for exc in (AuthenticationException("bad auth"), ValueError("bad port")):
            with self.subTest(exc=type(exc).__name__):
                with self.assertRaises(sftp_client.SftpConnectionError):
                    self._connect(exc)

    def test_remote_not_ready_is_ioerror(self):
        self.assertTrue(issubclass(sftp_client.RemoteNotReadyError, IOError))


class UploadRetryTest(unittest.TestCase):
    def _cfg(self, **extra):
        return {
            "OUTPUT_PATH": __file__,
            "REMOTE_OUTPUT_PATH": "/remote/x",
            "UPLOAD_RETRY_TIMES": 3,
            "UPLOAD_INTERVAL_SECONDS": 0.001,
            **extra,
        }

    def test_transient_failure_is_retried(self):
        calls = []

        def flaky(config, local, remote):
            calls.append(1)
            if len(calls) < 3:
                raise IOError("临时中断")
            return True

        with patch.object(upload_mod, "_upload_once", flaky):
            asyncio.run(upload_mod.sftp_put(self._cfg()))
        self.assertEqual(len(calls), 3)

    def test_retry_budget_exhausted_raises(self):
        def always_fail(config, local, remote):
            raise IOError("持续不可用")

        with patch.object(upload_mod, "_upload_once", always_fail):
            with self.assertRaises(upload_mod.SftpUploadError) as ctx:
                asyncio.run(upload_mod.sftp_put(self._cfg()))
        self.assertIn("3 次重试后仍失败", str(ctx.exception))

    def test_auth_error_is_not_retried(self):
        calls = []

        def boom(config, local, remote):
            calls.append(1)
            raise sftp_client.SftpConnectionError("认证失败")

        with patch.object(upload_mod, "_upload_once", boom):
            with self.assertRaises(upload_mod.SftpUploadError):
                asyncio.run(upload_mod.sftp_put(self._cfg()))
        self.assertEqual(len(calls), 1)

    def test_cancelled_batch_is_not_retried(self):
        class Event:
            def is_set(self):
                return True

        with patch.object(upload_mod, "_upload_once", lambda *a: self.fail("不应调用")):
            with self.assertRaises(upload_mod.SftpUploadError) as ctx:
                asyncio.run(upload_mod.sftp_put(self._cfg(CANCEL_EVENT=Event())))
        self.assertIn("批次已取消", str(ctx.exception))

    def test_put_failure_removes_part(self):
        class FakeSftp:
            def __init__(self):
                self.calls = []

            def put(self, local, remote):
                self.calls.append(("put", remote))
                raise IOError("传输中断")

            def remove(self, path):
                self.calls.append(("remove", path))

            def close(self):
                pass

        fake = FakeSftp()
        with patch.object(sftp_client, "_open_sftp", lambda ssh: fake):
            with self.assertRaises(IOError):
                sftp_client.upload(None, "/local/x", "/remote/x")
        self.assertIn(("remove", fake.calls[0][1]), fake.calls)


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


class ColumnContractTest(unittest.TestCase):
    def test_extra_column_fails_for_frontline(self):
        """三条线口径统一：frontline 不再静默 zip 截断多出的列。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inp = root / "in.csv"
            inp.write_text("\t".join(["x"] * 20 + ["extra"]) + "\n", encoding="utf-8")
            cfg = Settings.from_env({"AC_LOCAL_INPUT_DIR": str(root),
                                     "AC_LOCAL_OUTPUT_DIR": str(root)}).transport_config(TRIGGER)
            cfg["INPUT_PATH"] = str(inp)
            cfg["OUTPUT_PATH"] = str(root / "out.csv")
            with self.assertRaises(PipelineResultError) as ctx:
                asyncio.run(ai_comment(cfg))
            self.assertIn("输入列数不符", str(ctx.exception))
            self.assertEqual(cfg["EXPECTED_INPUT_COLUMNS"], 20)

    def test_column_counts_come_from_profiles(self):
        from ai_comment.profiles import get_profile
        for name, expected in (("frontline", 20), ("suixiao", 4), ("zhixiao", 3)):
            with self.subTest(name=name):
                self.assertEqual(get_profile(name).input_column_count, expected)


class ConcurrencyAndLayeringTest(unittest.TestCase):
    def test_model_client_uses_configured_concurrency(self):
        cfg = Settings.from_env({"AC_MODEL_CONCURRENCY": "4"}).transport_config(TRIGGER)
        self.assertEqual(cfg["MODEL_CONCURRENCY"], 4)
        client = ModelClient(cfg)
        self.assertEqual(client._semaphore._value, 4)

    def test_transport_config_carries_new_keys(self):
        cfg = Settings.default().transport_config(TRIGGER)
        for key in ("UPLOAD_RETRY_TIMES", "UPLOAD_INTERVAL_SECONDS",
                    "MODEL_CONCURRENCY", "EXPECTED_INPUT_COLUMNS"):
            with self.subTest(key=key):
                self.assertIn(key, cfg)

    def test_platform_defaults_live_in_config(self):
        source = Path(sm.__file__).read_text(encoding="utf-8")
        self.assertIn("from .defaults import PLATFORM_SETTING_DEFAULTS", source)
        self.assertTrue((ROOT / "ai_comment" / "config" / "defaults.py").is_file())
        profiles = (ROOT / "ai_comment" / "profiles" / "__init__.py").read_text(encoding="utf-8")
        self.assertNotIn("ai_comment.config", profiles)

    def test_new_validation_rules(self):
        for key, value in (("AC_UPLOAD_RETRY_TIMES", "0"),
                           ("AC_UPLOAD_INTERVAL_SECONDS", "0"),
                           ("AC_MODEL_CONCURRENCY", "0")):
            with self.subTest(key=key):
                with self.assertRaises(sm.ConfigurationError) as ctx:
                    Settings.from_env({**FULL_ENV, key: value}).validate()
                self.assertIn(key, str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
