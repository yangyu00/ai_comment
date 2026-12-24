"""结构性自检：单源配置、静态提示词、项目根口径（离线）。"""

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
        # IDE 目录与本地实例配置属于本地状态：只断言「已被版本控制忽略」，
        # 不能断言「目录不存在」，否则开发者一生成 .idea 回归就变红
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn(".idea/", gitignore)
        self.assertIn(".env", gitignore)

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

    def test_env_templates_are_profile_agnostic(self):
        """三条业务线平级：部署模板只有一份，不按业务线分裂。"""
        for name in ("frontline", "suixiao", "zhixiao"):
            with self.subTest(name=name):
                self.assertFalse((ROOT / f".env.{name}.example").exists())
        example = (ROOT / ".env.example").read_text(encoding="utf-8")
        active_keys = {
            line.split("=", 1)[0].strip()
            for line in example.splitlines()
            if line.strip() and not line.lstrip().startswith("#") and "=" in line
        }
        self.assertEqual(active_keys, {
            "AC_PROFILES", "AC_SFTP_HOST", "AC_SFTP_PORT", "AC_SFTP_USER",
            "AC_SFTP_PASSWORD", "AC_MODEL_BASE_URL", "AC_MODEL_NAME", "AC_MODEL_KEY",
        })
        # 生效行不得含任何业务线专属命名/调度/轮询键，否则会遮蔽 SETTING_DEFAULTS
        for key in ("AC_INPUT_PREFIX", "AC_OUTPUT_PREFIX_CSV", "AC_UPDATE_HOUR",
                    "AC_INTERVAL_SECONDS", "AC_REMOTE_INPUT_DIR", "AC_TYPE_IDS"):
            with self.subTest(key=key):
                self.assertNotIn(key, active_keys)

    def test_full_env_template_covers_all_declared_keys(self):
        """参考清单与声明表对齐；业务专属值一律注释化，不会整体遮蔽预设。"""
        import re
        full = (ROOT / ".env.full.example").read_text(encoding="utf-8")
        assignments = [line for line in full.splitlines() if "=" in line and "AC_" in line]
        for line in assignments:
            with self.subTest(line=line):
                self.assertTrue(line.lstrip().startswith("#"), line)
        listed = set(re.findall(r"\b(AC_[A-Z_]+)=", full))
        # 与源码实际读取的键全集对齐（含 TYPE_IDS / DAY_OF_MONTH / 两个本地目录
        # 这四个不走 _EnvSpec 声明表、由 from_env 特殊解析的键）
        source = Path(sm.__file__).read_text(encoding="utf-8")
        declared = set(re.findall(r"\b(AC_[A-Z_]+)\b", source))
        self.assertEqual(listed, declared)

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
