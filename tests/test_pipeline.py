"""离线全链路：注入假模型客户端，跑通 输入 → 评语 → WA0285 明细。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import patch
import asyncio
import csv
import json
import tempfile
import unittest

from ai_comment.cli import run_pipeline
from ai_comment.clients import sftp_client
from ai_comment.config.settings import Settings
from ai_comment.pipeline import fetch, upload as upload_mod
from ai_comment.pipeline.generate import PipelineResultError, ai_comment
from ai_comment.profiles import get_profile
from ai_comment.runtime.scheduler import BatchFailedError



ROOT = Path(__file__).resolve().parent.parent
INPUT_SAMPLE = ROOT / "io_samples" / "frontline" / "F0921920251221000000.csv"

FAKE_LLM_RESULT = (
    "能力定位：销售主力，但增长模式依赖固有客流。\n"
    "关键数据参照：销售排名前9.1%（卓越），外拓前4.8%（突出）。\n"
    "针对性训练建议：强化触点转化话术，目标提升至前10%。"
)


class FetchClockTest(unittest.TestCase):
    def test_wakeup_rechecks_wall_clock(self):
        """取数等待触发与 schedule_at 同口径：唤醒后按墙上钟复核。"""
        sleeps = []

        class FakeDatetime(datetime):
            seq: list = []

            @classmethod
            def now(cls, tz=None):
                return cls.seq.pop(0) if len(cls.seq) > 1 else cls.seq[0]

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        FakeDatetime.seq = [
            FakeDatetime(2026, 12, 25, 10, 0, 0),   # 首轮 remaining
            FakeDatetime(2026, 12, 25, 17, 59, 0),  # 唤醒复核：还差 60s
            FakeDatetime(2026, 12, 25, 17, 59, 0),  # 第二轮 remaining
            FakeDatetime(2026, 12, 25, 18, 0, 1),   # 二次复核：已到达
            FakeDatetime(2026, 12, 25, 18, 0, 1),   # 结束判定
        ]
        with patch.object(fetch, "datetime", FakeDatetime), \
             patch.object(fetch.asyncio, "sleep", fake_sleep):
            asyncio.run(fetch._wait_until_wall_clock(datetime(2026, 12, 25, 18, 0, 0), None))
        self.assertEqual(sleeps, [28800, 60])


async def _fake_batch(model_api, sys_contents, user_contents):
    assert len(sys_contents) == len(user_contents) == 1
    return [FAKE_LLM_RESULT for _ in sys_contents]


class PipelineOfflineTest(unittest.TestCase):
    def _settings(self, root: Path) -> Settings:
        inbox = root / "inbox"
        output = root / "output"
        inbox.mkdir()
        output.mkdir()
        return Settings.from_env({
            "AC_LOCAL_INPUT_DIR": str(inbox),
            "AC_LOCAL_OUTPUT_DIR": str(output),
        })

    def _run_spec2(self, settings, trigger=datetime(2025, 12, 21)):
        import ai_comment.pipeline.generate as analyzer
        with patch.object(analyzer, "async_llm_batch_queries", _fake_batch):
            asyncio.run(run_pipeline(settings, trigger, spec=2))

    def test_spec2_generates_detail_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp))
            (settings.local_input_dir / INPUT_SAMPLE.name).write_bytes(INPUT_SAMPLE.read_bytes())
            self._run_spec2(settings)

            result_path = settings.local_output_dir / "WA028520251221000000.csv"
            self.assertTrue(result_path.exists())
            self.assertFalse(list(settings.local_output_dir.glob("*.part")))
            with result_path.open("r", encoding="utf-8", newline="") as file:
                rows = [r for r in csv.reader(file, delimiter="\t") if r]
            self.assertEqual(len(rows), 1)
            self.assertEqual(len(rows[0]), 20)
            self.assertEqual(rows[0][19], "1")
            data = json.loads(rows[0][18])
            self.assertEqual(data["title1"], "能力定位")
            self.assertIn("销售主力", data["content1"])
            self.assertEqual(data["title3"], "训练建议")

    def test_missing_input_fails_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp))
            with self.assertRaises(BatchFailedError):
                asyncio.run(run_pipeline(settings, datetime(2025, 12, 21), spec=2))
            self.assertFalse(list(settings.local_output_dir.glob("*.part")))

    def test_null_markers_never_become_nan(self):
        """读取层按契约归一化空值，透传字段不出现 'nan'。"""
        base = [
            "2025-12-21", "17", "聊城", "9", "东阿", "S", "厅", "q1",
            "0", "230/2531", "0", "121/2531", "0", "267/2531",
            "0", "52/2531", "0", "140/2531", "\\N", "1",
        ]
        for token in ("NULL", "null", "\\N", ""):
            with self.subTest(token=token), tempfile.TemporaryDirectory() as tmp:
                settings = self._settings(Path(tmp))
                row = list(base)
                row[2] = token   # 地市名称：契约要求"原样透传/空值归一"
                (settings.local_input_dir / "F0921920251221000000.csv").write_text(
                    "\t".join(row) + "\n", encoding="utf-8")
                self._run_spec2(settings)
                result = settings.local_output_dir / "WA028520251221000000.csv"
                out = list(csv.reader(result.open(encoding="utf-8"), delimiter="\t"))[0]
                self.assertEqual(len(out), 20)
                self.assertEqual(out[2], "")
                self.assertNotIn("nan", out)
                self.assertEqual(json.loads(out[18])["title1"], "能力定位")


TRIGGER = datetime(2025, 12, 21)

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
class ColumnContractTest(unittest.TestCase):
    def test_extra_column_fails_for_frontline(self):
        """三条线口径统一。"""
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
class EmptyOutputTest(unittest.TestCase):
    def test_all_skipped_rows_leave_no_formal_output(self):
        """全跳过不得 replace 出 0 字节正式产物。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inp, out = root / "in.csv", root / "out.csv"
            inp.write_text("\t".join(["x"] * 19 + ["9"]) + "\n", encoding="utf-8")
            cfg = Settings.from_env({
                "AC_LOCAL_INPUT_DIR": str(root),
                "AC_LOCAL_OUTPUT_DIR": str(root),
            }).transport_config(TRIGGER)
            # 让输入/输出路径指向本次临时文件
            cfg["INPUT_PATH"] = str(inp)
            cfg["OUTPUT_PATH"] = str(out)
            with self.assertRaises(PipelineResultError) as ctx:
                asyncio.run(ai_comment(cfg))
            self.assertIn("无符合契约的可处理行", str(ctx.exception))
            self.assertFalse(out.exists())
            self.assertFalse(list(root.glob("*.part")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
