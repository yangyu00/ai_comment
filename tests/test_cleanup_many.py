"""启动前合并清理回归：判定等价、单次扫描、作用域隔离（离线）。"""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from ai_comment import cli
from ai_comment.config.settings import Settings
from ai_comment.profiles import PROFILE_NAMES
from ai_comment.runtime.retention import cleanup, cleanup_many

NOW = datetime(2025, 12, 21)

# 三套命名契约：过期（20250101）/ 未过期（20251222）/ 残留 / 无关文件
EXPIRED = (
    "F0921920250101000000.csv", "WA028520250101000000.csv",
    "F0927720250101000000.AVL", "WA031520250101000000.csv",
    "F0927620250101000000.AVL", "WA031420250101000000.csv",
)
FRESH = (
    "F0921920251222000000.csv", "WA028520251222000000.csv",
    "F0927720251201000000.AVL",  # 月度文件名内 01 日仅用于命名，不做日期判定
    "WA031520251222000000.csv",
    "F0927620251222000000.AVL", "WA031420251222000000.csv",
)
RESIDUE = "F0921920250101000000.csv.123.part"
UNRELATED = "notes.txt"


def _settings_map(root: Path, **extra):
    env = {
        "AC_LOCAL_INPUT_DIR": str(root / "inbox"),
        "AC_LOCAL_OUTPUT_DIR": str(root / "output"),
    }
    return [Settings.from_env({**env, **extra}, profile=name) for name in PROFILE_NAMES]


def _populate(root: Path) -> None:
    inbox, output = root / "inbox", root / "output"
    inbox.mkdir()
    output.mkdir()
    for name in EXPIRED + FRESH:
        directory = output if name.startswith("WA") else inbox
        (directory / name).write_text("x", encoding="utf-8")
    (output / RESIDUE).write_text("x", encoding="utf-8")
    (output / UNRELATED).write_text("x", encoding="utf-8")
    # 残留设为 2 小时前，超过默认 1 小时保护窗口
    old = NOW.timestamp() - 7200
    os.utime(output / RESIDUE, (old, old))


class CleanupManyEquivalenceTest(unittest.TestCase):
    def test_candidate_set_matches_per_profile_cleanup(self):
        """合并清理的候选集合 = 逐线清理候选的并集，不多删也不漏删。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _populate(root)
            many = _settings_map(root)
            dry = [replace(s, retention_dry_run=True) for s in many]

            merged = cleanup_many(dry, now=NOW)
            per_profile = [cleanup(s, now=NOW) for s in dry]
            expected = {p for result in per_profile for p in result["candidates"]}
            self.assertEqual(set(merged["candidates"]), expected)
            self.assertTrue(merged["dry_run"])
            self.assertEqual(len(merged["candidates"]), len(EXPIRED) + 1)
            self.assertIn(str(root / "output" / RESIDUE), merged["candidates"])
            self.assertNotIn(str(root / "output" / UNRELATED), merged["candidates"])
            for name in FRESH:
                d = root / ("output" if name.startswith("WA") else "inbox")
                self.assertNotIn(str(d / name), merged["candidates"])

    def test_real_deletion_matches_per_profile_cleanup(self):
        """真正删除时，两种方式的删除集合相等，且无关文件保留。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            merged_dir, per_dir = root / "merged", root / "per"
            for directory in (merged_dir, per_dir):
                directory.mkdir()
                _populate(directory)
            merged = cleanup_many(_settings_map(merged_dir), now=NOW)
            per = [cleanup(s, now=NOW) for s in _settings_map(per_dir)]

            def relative(paths, base):
                return {str(Path(p).relative_to(base)) for p in paths}

            self.assertEqual(relative(merged["removed"], merged_dir),
                             relative([p for r in per for p in r["removed"]], per_dir))
            self.assertTrue((merged_dir / "output" / UNRELATED).is_file())
            self.assertFalse((merged_dir / "output" / RESIDUE).exists())

    def test_scans_each_directory_only_once(self):
        """三条契约共用两个目录时只扫两遍（逐线清理需扫六遍）。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _populate(root)
            settings_list = _settings_map(root)
            original = Path.iterdir
            count = [0]

            def counting(self):
                count[0] += 1
                return original(self)

            with patch.object(Path, "iterdir", counting):
                cleanup_many([replace(s, retention_dry_run=True) for s in settings_list],
                             now=NOW)
            self.assertEqual(count[0], 2)

            count[0] = 0
            with patch.object(Path, "iterdir", counting):
                for s in settings_list:
                    cleanup(replace(s, retention_dry_run=True), now=NOW)
            self.assertEqual(count[0], 6)

    def test_dry_run_mismatch_is_rejected(self):
        """平台级键若各线取值不一致，明确报错而非静默择一。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _populate(root)
            settings_list = _settings_map(root)
            settings_list[0] = replace(settings_list[0], retention_dry_run=True)
            with self.assertRaises(ValueError) as ctx:
                cleanup_many(settings_list, now=NOW)
            self.assertIn("AC_RETENTION_DRY_RUN", str(ctx.exception))

    def test_empty_settings_list_is_noop(self):
        self.assertEqual(cleanup_many([], now=NOW),
                         {"removed": [], "candidates": [], "dry_run": False})


class CleanupRoutingTest(unittest.TestCase):
    def test_cleanup_only_uses_single_merged_call(self):
        """--cleanup-only 只调一次 cleanup_many，不再逐线调用 cleanup。"""
        with tempfile.TemporaryDirectory() as tmp:
            m = {s.profile: s for s in _settings_map(Path(tmp))}
            calls = []
            with patch.object(cli, "cleanup_many", lambda targets: calls.append(
                    [s.profile for s in targets])), \
                 patch.object(cli, "cleanup", lambda s: self.fail("不应走单线清理")):
                asyncio.run(cli.run(m, cli.parse_args(["--cleanup-only"])))
            self.assertEqual(len(calls), 1)
            self.assertEqual(sorted(calls[0]), sorted(PROFILE_NAMES))

    def test_once_still_uses_single_profile_cleanup(self):
        """--once 只定位一条业务线，不得按另外两条的契约删过期产物。"""
        with tempfile.TemporaryDirectory() as tmp:
            m = {s.profile: s for s in _settings_map(Path(tmp))}
            seen = []
            with patch.object(cli, "cleanup", lambda s: seen.append(s.profile)), \
                 patch.object(cli, "cleanup_many",
                              lambda targets: self.fail("--once 不应走合并清理")), \
                 patch.object(cli, "run_pipeline", new_callable=AsyncMock):
                asyncio.run(cli.run(m, cli.parse_args(
                    ["--once", "2025-12-21", "--profile", "suixiao"])))
            self.assertEqual(seen, ["suixiao"])

    def test_batch_finish_keeps_profile_scoped_cleanup(self):
        """常驻每批次收尾仍走单线 profile 作用域，不误删别的线正在写的半成品。"""
        with tempfile.TemporaryDirectory() as tmp:
            s = _settings_map(Path(tmp))[0]
            seen = []
            with patch.object(cli, "file_lock") as lock, \
                 patch.object(cli, "batch_status"), \
                 patch.object(cli, "cleanup", lambda settings, **kw: seen.append(kw)), \
                 patch.object(cli, "schedule_at", lambda **kw: (lambda f: f)):
                # 只验证收尾分支的调用参数：构造一个立刻失败的批次
                lock.acquire.return_value = 1
                lock.UNSUPPORTED = object()
                with patch.object(cli, "_task_pipeline", side_effect=RuntimeError("stop")):
                    with self.assertRaises(RuntimeError):
                        asyncio.run(cli._run_batch_cycle(s))
            self.assertTrue(seen)
            self.assertEqual(seen[0].get("tmp_scope"), "profile")


if __name__ == "__main__":
    unittest.main(verbosity=2)
