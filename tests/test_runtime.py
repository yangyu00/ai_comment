"""运行时保障：跨进程锁、SFTP 超时、原子下载/写、常驻每日清理（离线）。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch
import asyncio
import os
import socket
import sys
import tempfile
import types
import unittest

from ai_comment import cli
from ai_comment.clients import sftp_client
from ai_comment.config.settings import Settings
from ai_comment.common import atomic_io
from ai_comment.common.atomic_io import atomic_download, atomic_text_write, part_path
from ai_comment.pipeline import fetch, upload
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

    def test_atomic_download_cancel_does_not_replace(self):
        """批次超期取消时，已下载完的 .part 只能被删除，不能成为正式输入。"""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "F0921920251221000000.csv"

            def fetch(part):
                Path(part).write_text("stale\n", encoding="utf-8")

            self.assertFalse(atomic_download(fetch, target, cancel_check=lambda: True))
            self.assertFalse(target.exists())
            self.assertFalse(Path(part_path(target)).exists())
            self.assertTrue(atomic_download(fetch, target, cancel_check=lambda: False))
            self.assertEqual(target.read_text(encoding="utf-8"), "stale\n")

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
                 patch.object(cli, "cleanup", lambda s, **kw: calls.append(("cleanup", s, kw))), \
                 patch.object(cli.file_lock, "acquire", lambda p: 42), \
                 patch.object(cli.file_lock, "release", lambda fd: calls.append(("release", fd))):
                asyncio.run(cli.run_scheduled(settings))
        self.assertIn("run", calls)
        self.assertTrue(any(c[0] == "cleanup" and c[1] is settings
                            and c[2].get("tmp_scope") == "profile" for c in calls))
        self.assertIn(("release", 42), calls)

    def test_budget_leaves_gap_before_next_wakeup(self):
        """超期兜底跟随业务线唤起周期。"""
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
                 patch.object(cli, "cleanup", lambda s, **kw: calls.append(("cleanup", s, kw))), \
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



class AuthenticationException(Exception):
    """离线替身：注入假 paramiko 模块的 AuthenticationException 属性，供按类型分型。"""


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

    def test_auth_subclasses_fail_fast(self):
        """BadAuthenticationType 等子类由 AuthenticationException 覆盖，不必维护类名白名单。"""
        class PartialAuthentication(AuthenticationException):
            pass

        with self.assertRaises(sftp_client.SftpConnectionError):
            self._connect(PartialAuthentication("partial"))

    def test_class_name_alone_is_not_authoritative(self):
        """类名字符串不再作判定依据：同名但未注册到 paramiko 模块的异常按可重试处理。"""
        class AuthenticationException(Exception):
            pass

        self.assertEqual(AuthenticationException.__name__, "AuthenticationException")
        with self.assertRaises(sftp_client.RemoteNotReadyError):
            self._connect(AuthenticationException("renamed by upstream"))

    def test_bad_host_key_is_non_retryable(self):
        class BadHostKeyException(Exception):
            pass

        fake = types.ModuleType("paramiko")
        fake.SSHClient = lambda: self._FakeSSH(BadHostKeyException("host key"))
        fake.AutoAddPolicy = lambda: object()
        fake.BadHostKeyException = BadHostKeyException
        with patch.dict(sys.modules, {"paramiko": fake}):
            with self.assertRaises(sftp_client.SftpConnectionError):
                sftp_client.connect({"SFTP_HOSTNAME": "h", "SFTP_PORT": 22,
                                     "SFTP_USERNAME": "u", "SFTP_PASSWORD": "p"})

    def test_remote_not_ready_is_ioerror(self):
        self.assertTrue(issubclass(sftp_client.RemoteNotReadyError, IOError))


class AtomicUploadTest(unittest.TestCase):
    class FakeSftp:
        def __init__(self): self.calls = []
        def put(self, local, remote): self.calls.append(("put", remote))
        def rename(self, src, dst): self.calls.append(("rename", src, dst))
        def remove(self, path): self.calls.append(("remove", path))
        def close(self): pass

    def test_upload_uses_part_then_rename(self):
        fake = self.FakeSftp()
        with patch.object(sftp_client, "_open_sftp", lambda ssh: fake):
            self.assertTrue(sftp_client.upload(None, "/local/x", "/remote/x"))
        self.assertEqual(fake.calls[0][0], "put")
        self.assertTrue(fake.calls[0][1].endswith(".part"))
        self.assertIn(str(__import__("os").getpid()), fake.calls[0][1])
        self.assertEqual(fake.calls[1], ("rename", fake.calls[0][1], "/remote/x"))

    def test_cancel_after_put_never_renames(self):
        fake = self.FakeSftp()
        with patch.object(sftp_client, "_open_sftp", lambda ssh: fake):
            self.assertFalse(sftp_client.upload(
                None, "/local/x", "/remote/x", cancel_check=lambda: True))
        self.assertFalse(any(c[0] == "rename" for c in fake.calls))
        self.assertTrue(any(c[0] == "remove" for c in fake.calls))


if __name__ == "__main__":
    unittest.main(verbosity=2)
