"""保留期清理：dry-run、过期产物、中断残留与活跃文件保护（离线，临时目录）。"""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from ai_comment.config.settings import Settings
from ai_comment.runtime.retention import TMP_MAX_AGE_SECONDS, cleanup


class RetentionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.inbox = self.root / "inbox"
        self.output = self.root / "output"
        self.inbox.mkdir()
        self.output.mkdir()
        self.settings = Settings.from_env({
            "AC_LOCAL_INPUT_DIR": str(self.inbox),
            "AC_LOCAL_OUTPUT_DIR": str(self.output),
            "AC_RETENTION_DAYS": "30",
            "AC_RETENTION_DRY_RUN": "true",
        })
        self.now = datetime(2025, 12, 23)

    def tearDown(self):
        self.tmp.cleanup()

    def _seed(self):
        (self.inbox / "F0921920200101000000.csv").write_text("old", encoding="utf-8")
        (self.inbox / "F0921920251221000000.csv").write_text("new", encoding="utf-8")
        (self.output / "WA028520251221000000.csv").write_text("new", encoding="utf-8")
        (self.output / "result.csv.tmp").write_text("residual", encoding="utf-8")

    def test_dry_run_lists_but_keeps(self):
        self._seed()
        result = cleanup(self.settings, now=self.now, tmp_max_age_seconds=0)
        self.assertTrue(result["dry_run"])
        self.assertEqual(len(result["candidates"]), 2)
        self.assertEqual(result["removed"], [])
        self.assertTrue((self.inbox / "F0921920200101000000.csv").exists())

    def test_cleanup_removes_only_expired_and_residual(self):
        self._seed()
        result = cleanup(replace(self.settings, retention_dry_run=False),
                         now=self.now, tmp_max_age_seconds=0)
        self.assertEqual(len(result["removed"]), 2)
        self.assertFalse((self.inbox / "F0921920200101000000.csv").exists())
        self.assertFalse((self.output / "result.csv.tmp").exists())
        self.assertTrue((self.inbox / "F0921920251221000000.csv").exists())
        self.assertTrue((self.output / "WA028520251221000000.csv").exists())

    def test_active_part_is_protected_by_age(self):
        """默认不删刚创建的 .part/.tmp，避免误删另一实例正在写的半成品。"""
        self._seed()
        result = cleanup(replace(self.settings, retention_dry_run=False), now=self.now)
        self.assertEqual(len(result["removed"]), 1)   # 只有过期输入
        self.assertTrue((self.output / "result.csv.tmp").exists())
        self.assertEqual(TMP_MAX_AGE_SECONDS, 3600)

    def test_profile_scope_only_removes_own_residual(self):
        """并行常驻时 A 线收尾不得删掉 B 线正在写的半成品。"""
        own = self.output / "WA028520251221000000.csv.999.part"
        other = self.output / "WA031420251225000000.csv.888.part"
        orphan = self.output / "result.csv.tmp"
        for path in (own, other, orphan):
            path.write_text("residual", encoding="utf-8")
        result = cleanup(replace(self.settings, retention_dry_run=False),
                         now=self.now, tmp_max_age_seconds=0, tmp_scope="profile")
        self.assertEqual(result["removed"], [str(own)])
        self.assertFalse(own.exists())
        self.assertTrue(other.exists())
        self.assertTrue(orphan.exists())
        # 启动前 / --cleanup-only 的全量作用域仍可回收无主与其它线残留
        result = cleanup(replace(self.settings, retention_dry_run=False),
                         now=self.now, tmp_max_age_seconds=0)
        self.assertEqual(len(result["removed"]), 2)
        self.assertFalse(other.exists())
        self.assertFalse(orphan.exists())

    def test_missing_directories_are_safe(self):
        result = cleanup(replace(self.settings, local_input_dir=self.root / "missing"),
                         now=self.now, tmp_max_age_seconds=0)
        self.assertEqual(result["candidates"], [])

    def test_custom_naming_contract_is_honored(self):
        custom = replace(self.settings,
                         input_prefix="X", output_prefix_csv="Y",
                         file_main_suffix="dat", retention_dry_run=False)
        (self.inbox / "X20200101000000.dat").write_text("old", encoding="utf-8")
        (self.output / "Y20200101000000.dat").write_text("old", encoding="utf-8")
        (self.inbox / "F0921920200101000000.csv").write_text("legacy", encoding="utf-8")
        result = cleanup(custom, now=self.now, tmp_max_age_seconds=0)
        self.assertEqual(len(result["removed"]), 2)
        self.assertFalse((self.inbox / "X20200101000000.dat").exists())
        self.assertFalse((self.output / "Y20200101000000.dat").exists())
        self.assertTrue((self.inbox / "F0921920200101000000.csv").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
