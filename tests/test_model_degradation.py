"""故障保护：空评语率阈值、补跑互斥、连接类快速失败、退出码契约（离线）。"""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from ai_comment import cli
from ai_comment.clients import sftp_client
from ai_comment.config.settings import Settings
from ai_comment.pipeline import fetch as fetch_mod
from ai_comment.pipeline import upload as upload_mod
from ai_comment.pipeline.generate import PipelineResultError
from ai_comment.runtime import lock as file_lock
from ai_comment.runtime.scheduler import BatchFailedError

ROOT = Path(__file__).resolve().parent.parent
INPUT_SAMPLE = ROOT / "io_samples" / "frontline" / "F0921920251221000000.csv"
TRIGGER = datetime(2025, 12, 21)

FAKE_COMMENT = (
    "能力定位：销售主力，但增长模式依赖固有客流。\n"
    "关键数据参照：销售排名前9.1%（卓越），外拓前4.8%（突出）。\n"
    "针对性训练建议：强化触点转化话术，目标提升至前10%。"
)
FULL_ENV = {
    "AC_SFTP_HOST": "sftp.example",
    "AC_SFTP_USER": "user",
    "AC_SFTP_PASSWORD": "pwd",
    "AC_MODEL_BASE_URL": "http://model/v1/chat/completions",
    "AC_MODEL_NAME": "Qwen",
    "AC_MODEL_KEY": "key",
}


def _settings(root: Path, **extra) -> Settings:
    inbox, output = root / "inbox", root / "output"
    inbox.mkdir()
    output.mkdir()
    return Settings.from_env({
        "AC_LOCAL_INPUT_DIR": str(inbox),
        "AC_LOCAL_OUTPUT_DIR": str(output),
        **extra,
    })


class EmptyCommentRatioTest(unittest.TestCase):
    def _write_input(self, settings, rows: int = 1):
        line = INPUT_SAMPLE.read_text(encoding="utf-8").strip("\n")
        (settings.local_input_dir / INPUT_SAMPLE.name).write_text(
            (line + "\n") * rows, encoding="utf-8")

    def test_all_empty_comments_fail_batch_without_output(self):
        """模型服务持续故障时不得「行数正确 + 回传成功 + 退出码 0」。"""
        import ai_comment.pipeline.generate as analyzer

        async def empty_batch(model_api, sys_contents, user_contents):
            return ["" for _ in sys_contents]

        with tempfile.TemporaryDirectory() as tmp:
            settings = _settings(Path(tmp))
            self._write_input(settings)
            with patch.object(analyzer, "async_llm_batch_queries", empty_batch):
                with self.assertRaises(BatchFailedError) as ctx:
                    asyncio.run(cli.run_pipeline(settings, TRIGGER, spec=2))
            self.assertIsInstance(ctx.exception.cause, PipelineResultError)
            self.assertIn("空评语比例超标", str(ctx.exception.cause))
            result = settings.local_output_dir / "WA028520251221000000.csv"
            self.assertFalse(result.exists())
            self.assertFalse(list(settings.local_output_dir.glob("*.part")))

    def test_ratio_within_threshold_still_writes(self):
        import ai_comment.pipeline.generate as analyzer

        async def mostly_ok(model_api, sys_contents, user_contents):
            return [""] + [FAKE_COMMENT for _ in sys_contents[1:]]

        with tempfile.TemporaryDirectory() as tmp:
            settings = _settings(Path(tmp), AC_MAX_EMPTY_COMMENT_RATIO="0.2")
            self._write_input(settings, rows=10)
            with patch.object(analyzer, "async_llm_batch_queries", mostly_ok):
                asyncio.run(cli.run_pipeline(settings, TRIGGER, spec=2))
            result = settings.local_output_dir / "WA028520251221000000.csv"
            lines = result.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 10)
            self.assertIn("销售主力", lines[1])


class MutualExclusionTest(unittest.TestCase):
    def test_once_refuses_to_run_while_lock_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = _settings(Path(tmp))
            with patch.object(cli.file_lock, "acquire", lambda p: None):
                with self.assertRaises(file_lock.BatchLockError):
                    asyncio.run(cli.run_pipeline(settings, TRIGGER, spec=2))

    def test_once_releases_lock_after_failure(self):
        """失败路径也要释放锁，否则常驻调度会被永久挡住。"""
        with tempfile.TemporaryDirectory() as tmp:
            settings = _settings(Path(tmp))
            with self.assertRaises(BatchFailedError):
                asyncio.run(cli.run_pipeline(settings, TRIGGER, spec=2))
            fd = file_lock.acquire(settings.lock_path())
            self.assertIsNotNone(fd)
            self.assertIsNot(fd, file_lock.UNSUPPORTED)
            file_lock.release(fd)


class FastFailTest(unittest.TestCase):
    def _config(self):
        return {
            "trigger_time": TRIGGER,
            "INTERVAL_SECONDS": 0.001,
            "RETRY_TIMES": 3,
            "REMOTE_INPUT_PATH": "/remote/x.csv",
            "INPUT_PATH": "/tmp/never-exists.csv",
        }

    def test_connection_error_is_not_polled(self):
        calls = []

        def boom(config):
            calls.append(1)
            raise sftp_client.SftpConnectionError("认证失败")

        with patch.object(fetch_mod.sftp_client, "connect", boom):
            with self.assertRaises(sftp_client.SftpConnectionError):
                asyncio.run(fetch_mod.sftp_get(self._config()))
        self.assertEqual(len(calls), 1)

    def test_cancelled_batch_starts_no_sftp_io(self):
        class Event:
            def is_set(self):
                return True

        cfg = {"CANCEL_EVENT": Event()}
        with patch.object(fetch_mod.sftp_client, "connect", lambda c: self.fail("不应连接")), \
             patch.object(upload_mod.sftp_client, "connect", lambda c: self.fail("不应连接")):
            fetch_mod._fetch_once(cfg, "/remote/x", "/local/x")
            self.assertFalse(upload_mod._upload_once(cfg, "/local/x", "/remote/x"))

    def test_connection_error_maps_to_exit_code_2(self):
        async def boom(*args, **kwargs):
            raise sftp_client.SftpConnectionError("认证失败")

        with patch.dict(os.environ, FULL_ENV, clear=False), patch.object(cli, "run", boom):
            self.assertEqual(
                cli.main(["--once", "2025-12-21", "--profile", "frontline", "--no-env-file"]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
