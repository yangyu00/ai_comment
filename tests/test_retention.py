"""保留期清理：dry-run、过期产物与中断残留（离线，临时目录）。"""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from ai_comment.retention import cleanup
from ai_comment.settings import Settings


class RetentionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.inbox = self.root / "inbox"
        self.output = self.root / "output"
        self.inbox.mkdir()
        self.output.mkdir()
        self.settings = Settings(
            local_input_dir=self.inbox,
            local_output_dir=self.output,
            retention_days=30,
            retention_dry_run=True,
        )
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
        result = cleanup(self.settings, now=self.now)
        self.assertTrue(result["dry_run"])
        self.assertEqual(len(result["candidates"]), 2)   # 过期输入 + .tmp 残留
        self.assertEqual(result["removed"], [])
        self.assertTrue((self.inbox / "F0921920200101000000.csv").exists())

    def test_cleanup_removes_only_expired_and_residual(self):
        self._seed()
        result = cleanup(replace(self.settings, retention_dry_run=False), now=self.now)
        self.assertEqual(len(result["removed"]), 2)
        self.assertFalse((self.inbox / "F0921920200101000000.csv").exists())
        self.assertFalse((self.output / "result.csv.tmp").exists())
        self.assertTrue((self.inbox / "F0921920251221000000.csv").exists())
        self.assertTrue((self.output / "WA028520251221000000.csv").exists())

    def test_missing_directories_are_safe(self):
        result = cleanup(replace(self.settings, local_input_dir=self.root / "missing"), now=self.now)
        self.assertEqual(result["candidates"], [])

    def test_custom_naming_contract_is_honored(self):
        custom = replace(self.settings,
                         input_prefix="X", output_prefix_csv="Y",
                         file_main_suffix="dat", retention_dry_run=False)
        (self.inbox / "X20200101000000.dat").write_text("old", encoding="utf-8")
        (self.output / "Y20200101000000.dat").write_text("old", encoding="utf-8")
        (self.inbox / "F0921920200101000000.csv").write_text("legacy", encoding="utf-8")
        result = cleanup(custom, now=self.now)
        self.assertEqual(len(result["removed"]), 2)
        self.assertFalse((self.inbox / "X20200101000000.dat").exists())
        self.assertFalse((self.output / "Y20200101000000.dat").exists())
        self.assertTrue((self.inbox / "F0921920200101000000.csv").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
