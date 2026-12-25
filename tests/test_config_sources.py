"""结构性自检：单源配置、静态提示词、项目根口径（离线）。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys
import unittest

from ai_comment.clients.model_client import ModelClient
from ai_comment.config import settings as sm
from ai_comment.config.defaults import PLATFORM_SETTING_DEFAULTS
from ai_comment.config.settings import PROJECT_ROOT, Settings
from ai_comment.contract.text_comment_output import TextCommentOutput
from ai_comment.common import atomic_io
from ai_comment.pipeline import fetch, upload
from ai_comment.pipeline.generate import ai_comment
from ai_comment.profiles import PROFILE_NAMES, get_profile
from ai_comment.profiles.suixiao.contract import SxQaOutput
from ai_comment.profiles.zhixiao.contract import ZxQaOutput
from ai_comment.prompts.base import PromptPackage



ROOT = Path(__file__).resolve().parent.parent
FULL_ENV = {
    "AC_SFTP_HOST": "sftp.example",
    "AC_SFTP_USER": "user",
    "AC_SFTP_PASSWORD": "pwd",
    "AC_MODEL_BASE_URL": "http://model/v1/chat/completions",
    "AC_MODEL_NAME": "Qwen",
    "AC_MODEL_KEY": "key",
}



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
        # IDE 目录属于本地状态：只断言「已在 .gitignore 中忽略」，
        # 不能断言「目录不存在」，否则开发者一生成 .idea 回归就变红
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn(".idea/", gitignore)

    def test_layer_directories_exist(self):
        for layer in ("common", "config", "contract", "pipeline", "prompts",
                      "runtime", "clients"):
            with self.subTest(layer=layer):
                self.assertTrue((ROOT / "ai_comment" / layer / "__init__.py").is_file())

    def test_common_layer_does_not_depend_upwards(self):
        """common 只向下提供原子 IO 口径，不反向引用任何上层。"""
        source = (ROOT / "ai_comment" / "common" / "atomic_io.py").read_text(encoding="utf-8")
        self.assertNotIn("ai_comment.pipeline", source)
        self.assertNotIn("ai_comment.runtime", source)
        self.assertNotIn("ai_comment.profiles", source)

    def test_runtime_does_not_import_pipeline(self):
        """原子写已下沉到 common；runtime 不得再反向依赖 pipeline。"""
        for module in (ROOT / "ai_comment" / "runtime").glob("*.py"):
            with self.subTest(module=module.name):
                self.assertNotIn("ai_comment.pipeline", module.read_text(encoding="utf-8"))
        self.assertFalse((ROOT / "ai_comment" / "pipeline" / "atomic_io.py").exists())
        self.assertTrue((ROOT / "ai_comment" / "common" / "atomic_io.py").is_file())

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
        # 这四个不走 _EnvSpec 声明表、由 from_env 单独处理的键）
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


TRIGGER = datetime(2025, 12, 21)

class ConcurrencyAndLayeringTest(unittest.TestCase):
    def test_model_client_uses_configured_concurrency(self):
        cfg = Settings.from_env({"AC_MODEL_CONCURRENCY": "4"}).transport_config(TRIGGER)
        self.assertEqual(cfg["MODEL_CONCURRENCY"], 4)
        client = ModelClient(cfg)
        self.assertEqual(client._semaphore._value, 4)

    def test_transport_config_carries_new_keys(self):
        cfg = Settings.default().transport_config(TRIGGER)
        for key in ("UPLOAD_RETRY_TIMES", "UPLOAD_INTERVAL_SECONDS",
                    "MODEL_CONCURRENCY", "EXPECTED_INPUT_COLUMNS"):
            with self.subTest(key=key):
                self.assertIn(key, cfg)

    def test_platform_defaults_live_in_config(self):
        source = Path(sm.__file__).read_text(encoding="utf-8")
        self.assertIn("from .defaults import PLATFORM_SETTING_DEFAULTS", source)
        self.assertTrue((ROOT / "ai_comment" / "config" / "defaults.py").is_file())
        profiles = (ROOT / "ai_comment" / "profiles" / "__init__.py").read_text(encoding="utf-8")
        self.assertNotIn("ai_comment.config", profiles)

    def test_new_validation_rules(self):
        for key, value in (("AC_UPLOAD_RETRY_TIMES", "0"),
                           ("AC_UPLOAD_INTERVAL_SECONDS", "0"),
                           ("AC_MODEL_CONCURRENCY", "0")):
            with self.subTest(key=key):
                with self.assertRaises(sm.ConfigurationError) as ctx:
                    Settings.from_env({**FULL_ENV, key: value}).validate()
                self.assertIn(key, str(ctx.exception))
class PlatformDefaultsRegressionTest(unittest.TestCase):
    def test_cancel_predicate_is_shared(self):
        """fetch / upload 统一用 atomic_io.is_cancelled。"""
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
