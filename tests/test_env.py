"""轻量 .env 加载：解析规则与环境变量优先级（离线）。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_comment.config.env import DEFAULT_ENV_PATH, apply_env_file, parse_env_file
from ai_comment.config.settings import PROJECT_ROOT


class DotenvTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / ".env"
        self.path.write_text(
            "# 注释行\n"
            "\n"
            "AC_MODEL_NAME=Qwen\n"
            "export AC_SFTP_PORT=2222\n"
            'AC_MODEL_KEY="quoted key"\n'
            "AC_SFTP_PASSWORD='single'\n"
            "NO_EQUALS_LINE\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_path_follows_project_root(self):
        self.assertEqual(DEFAULT_ENV_PATH, PROJECT_ROOT / ".env")
        self.assertEqual(PROJECT_ROOT, Path.cwd())

    def test_parse_rules(self):
        data = parse_env_file(self.path)
        self.assertEqual(data["AC_MODEL_NAME"], "Qwen")
        self.assertEqual(data["AC_SFTP_PORT"], "2222")
        self.assertEqual(data["AC_MODEL_KEY"], "quoted key")
        self.assertEqual(data["AC_SFTP_PASSWORD"], "single")
        self.assertNotIn("NO_EQUALS_LINE", data)
        self.assertEqual(parse_env_file(Path(self.tmp.name) / "missing"), {})

    def test_apply_does_not_override_existing_env(self):
        with patch.dict(os.environ, {"AC_MODEL_NAME": "from-process"}, clear=False):
            applied = apply_env_file(self.path)
            self.assertNotIn("AC_MODEL_NAME", applied)
            self.assertEqual(os.environ["AC_MODEL_NAME"], "from-process")
            self.assertEqual(os.environ["AC_SFTP_PORT"], "2222")
            self.assertEqual(os.environ["AC_MODEL_KEY"], "quoted key")
        for key in ("AC_SFTP_PORT", "AC_MODEL_KEY", "AC_SFTP_PASSWORD"):
            os.environ.pop(key, None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
