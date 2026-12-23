"""CLI 参数解析与 --check 离线自检（不连外部服务）。"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

from ai_comment.cli import main, parse_args, parse_trigger_date
from ai_comment.settings import ConfigurationError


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
        args = parse_args(["--once", "2025-12-21", "--spec", "2", "--log-level", "DEBUG"])
        self.assertEqual((args.once, args.spec, args.log_level), ("2025-12-21", 2, "DEBUG"))

    def test_check_runs_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "AC_LOCAL_INPUT_DIR": os.path.join(tmp, "inbox"),
                "AC_LOCAL_OUTPUT_DIR": os.path.join(tmp, "output"),
            }
            with patch.dict(os.environ, env, clear=False):
                self.assertEqual(main(["--check", "--no-env-file"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
