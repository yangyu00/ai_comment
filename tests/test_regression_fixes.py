"""整改项回归：单源口径、原子回传、异常隔离、空产物拦截与退出码契约（离线）。"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from ai_comment import cli
from ai_comment.clients import sftp_client
from ai_comment.config.settings import Settings
from ai_comment.contract.text_comment_output import TextCommentOutput
from ai_comment.pipeline import atomic_io, fetch, upload
from ai_comment.pipeline.generate import PipelineResultError, ai_comment
from ai_comment.profiles import PLATFORM_SETTING_DEFAULTS, PROFILE_NAMES, get_profile
from ai_comment.profiles.suixiao.contract import SxQaOutput
from ai_comment.profiles.zhixiao.contract import ZxQaOutput

ROOT = Path(__file__).resolve().parent.parent
TRIGGER = datetime(2025, 12, 21)


class SingleSourceTest(unittest.TestCase):
    def test_cancel_predicate_is_shared(self):
        """fetch / upload 不再各自定义 _cancelled，统一用 atomic_io.is_cancelled。"""
        self.assertIs(fetch.is_cancelled, atomic_io.is_cancelled)
        self.assertIs(upload.is_cancelled, atomic_io.is_cancelled)
        self.assertFalse(hasattr(fetch, "_cancelled"))
        self.assertFalse(hasattr(upload, "_cancelled"))

        class Event:
            def __init__(self, value): self.value = value
            def is_set(self): return self.value

        self.assertFalse(atomic_io.is_cancelled({}))
        self.assertFalse(atomic_io.is_cancelled({"CANCEL_EVENT": Event(False)}))
        self.assertTrue(atomic_io.is_cancelled({"CANCEL_EVENT": Event(True)}))

    def test_generate_has_no_duplicate_default(self):
        import ai_comment.pipeline.generate as analyzer
        self.assertFalse(hasattr(analyzer, "DEFAULT_MAX_EMPTY_COMMENT_RATIO"))
        cfg = Settings.default().transport_config(TRIGGER)
        self.assertIn("MAX_EMPTY_COMMENT_RATIO", cfg)
        self.assertEqual(cfg["MAX_EMPTY_COMMENT_RATIO"],
                         Settings.default().max_empty_comment_ratio)

    def test_profile_presets_only_hold_differences(self):
        """平台公共默认单源；业务线差异补丁不得重复声明同值项。"""
        self.assertGreater(len(PLATFORM_SETTING_DEFAULTS), 5)
        for name in PROFILE_NAMES:
            with self.subTest(profile=name):
                patch_keys = get_profile(name).setting_defaults
                for key, value in patch_keys.items():
                    if key in PLATFORM_SETTING_DEFAULTS:
                        self.assertNotEqual(
                            value, PLATFORM_SETTING_DEFAULTS[key],
                            f"{name} 重复声明了平台公共默认 {key}")
        # 合并结果仍与整改前的业务预设一致
        m = {n: Settings.from_env({}, profile=n) for n in PROFILE_NAMES}
        self.assertEqual([m[n].batch_size for n in PROFILE_NAMES], [12, 12, 12])
        self.assertEqual([m[n].interval_seconds for n in PROFILE_NAMES], [600, 3600, 600])
        self.assertEqual([m[n].input_suffix for n in PROFILE_NAMES], ["", "AVL", "AVL"])

    def test_text_comment_outputs_share_base(self):
        self.assertTrue(issubclass(SxQaOutput, TextCommentOutput))
        self.assertTrue(issubclass(ZxQaOutput, TextCommentOutput))
        self.assertIs(SxQaOutput.parse, TextCommentOutput.parse)
        self.assertIs(ZxQaOutput.parse, TextCommentOutput.parse)
        self.assertIs(SxQaOutput.is_empty, TextCommentOutput.is_empty)
        self.assertIs(ZxQaOutput.is_empty, TextCommentOutput.is_empty)
        self.assertEqual(SxQaOutput.output_fields,
                         ("employee_id", "star", "prod_capacity", "comment"))
        self.assertEqual(ZxQaOutput.output_fields,
                         ("employee_id", "cn_type", "wt_type", "comment"))

    def test_version_has_one_source(self):
        import ai_comment
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('dynamic = ["version", "dependencies"]', pyproject)
        self.assertIn('version = {attr = "ai_comment.__version__"}', pyproject)
        self.assertNotIn('version = "%s"' % ai_comment.__version__, pyproject)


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
