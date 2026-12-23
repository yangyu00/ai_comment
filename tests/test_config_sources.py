"""结构性自检：单源配置、静态提示词、项目根口径、旧模块已移除（离线）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from ai_comment.config import settings as sm
from ai_comment.config.settings import PROJECT_ROOT, Settings
from ai_comment.prompts.base import PromptPackage

ROOT = Path(__file__).resolve().parent.parent


class SingleSourceTest(unittest.TestCase):
    def test_project_root_is_launch_cwd(self):
        self.assertEqual(PROJECT_ROOT, Path.cwd())

    def test_settings_defaults_have_one_definition(self):
        self.assertEqual(Settings(), Settings.default())
        self.assertEqual(sm._SETTINGS_DEFAULTS["batch_size"], Settings().batch_size)
        self.assertEqual(sm._MODEL_DEFAULTS["timeout_seconds"], Settings().model.timeout_seconds)
        self.assertEqual(sm._SFTP_DEFAULTS["port"], Settings().sftp.port)

    def test_no_global_settings_singleton(self):
        for name in ("get_settings", "use_settings", "reset_settings"):
            self.assertFalse(hasattr(sm, name))

    def test_prompt_classes_come_from_static_modules(self):
        from ai_comment import prompts
        from ai_comment.prompts.ai01 import prompt as ai01
        from ai_comment.prompts.ai02 import prompt as ai02
        self.assertIsInstance(prompts.prompt_registry.get("1"), PromptPackage)
        self.assertIs(prompts.prompt_registry.get("1").QaInput, ai01.QaInput)
        self.assertIs(prompts.prompt_registry.get("3").QaInput, ai02.QaInput)
        self.assertNotIn("ai01", sys.modules)

    def test_legacy_duplicated_modules_are_gone(self):
        base = ROOT / "ai_comment"
        for relative in ("config.py", "models.py", "settings.py", "dotenv.py",
                         "logging_conf.py", "retention.py", "tools", "tasks",
                         "prompts/base_template", "prompts/base_template/base_op.py"):
            with self.subTest(relative=relative):
                self.assertFalse((base / relative).exists())
        self.assertFalse((ROOT / ".idea").exists())

    def test_layer_directories_exist(self):
        for layer in ("config", "contract", "pipeline", "prompts", "runtime", "clients"):
            with self.subTest(layer=layer):
                self.assertTrue((ROOT / "ai_comment" / layer / "__init__.py").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
