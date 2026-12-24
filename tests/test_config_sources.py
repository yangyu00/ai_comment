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
        """平台默认值单源；业务默认值由 frontline 预设单源给出，二者不重复定义。"""
        from ai_comment.profiles import get_profile
        self.assertEqual(Settings.default(), Settings.from_env({}))
        prefix = get_profile("frontline").setting_defaults["input_prefix"]
        self.assertEqual(Settings.default().input_prefix, prefix)
        self.assertEqual(Settings().input_prefix, "")   # 平台中性兜底不含业务值
        self.assertEqual(sm._SETTINGS_DEFAULTS["batch_size"], Settings().batch_size)
        self.assertEqual(sm._MODEL_DEFAULTS["timeout_seconds"], Settings().model.timeout_seconds)
        self.assertEqual(sm._SFTP_DEFAULTS["port"], Settings().sftp.port)

    def test_no_global_settings_singleton(self):
        for name in ("get_settings", "use_settings", "reset_settings"):
            self.assertFalse(hasattr(sm, name))

    def test_prompt_classes_come_from_static_modules(self):
        from ai_comment.profiles import get_profile
        from ai_comment.profiles.frontline import prompts
        registry = get_profile("frontline").prompt_registry
        self.assertIsInstance(registry.get("1"), PromptPackage)
        self.assertIs(registry.get("1").QaInput, prompts.QaInput)
        self.assertIs(registry.get("3").QaInput, prompts.QaInput2)
        self.assertNotIn("ai01", sys.modules)
        self.assertNotIn("prompt_registry", vars(sys.modules["ai_comment.prompts"]))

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

    def test_profile_names_derive_from_single_registry(self):
        from ai_comment import profiles
        self.assertEqual(profiles.PROFILE_NAMES, tuple(profiles._PROFILE_BUILDERS))
        for name in profiles.PROFILE_NAMES:
            with self.subTest(name=name):
                self.assertEqual(profiles.get_profile(name).name, name)

    def test_no_cross_profile_contract_imports(self):
        """宽松解析已下沉到 contract 层，业务线之间不得互相引用私有契约。"""
        for name in ("suixiao", "zhixiao", "frontline"):
            source = (ROOT / "ai_comment" / "profiles" / name / "contract.py")
            if not source.is_file():
                continue
            with self.subTest(name=name):
                self.assertNotIn("from ai_comment.profiles.", source.read_text(encoding="utf-8"))
        self.assertTrue((ROOT / "ai_comment" / "contract" / "comment_payload.py").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
