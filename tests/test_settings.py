"""集中配置：默认值、环境变量覆盖、校验、路径工厂与默认值单源（离线）。"""

from __future__ import annotations

import unittest
from datetime import datetime

from ai_comment.config import settings as sm
from ai_comment.config.settings import ConfigurationError, Settings
from ai_comment.profiles import day_based_inner_time_str, get_profile
from ai_comment.profiles.frontline import DEFAULT_TYPE_IDS

FULL_ENV = {
    "AC_SFTP_HOST": "sftp.example",
    "AC_SFTP_USER": "user",
    "AC_SFTP_PASSWORD": "pwd",
    "AC_MODEL_BASE_URL": "http://model/v1/chat/completions",
    "AC_MODEL_NAME": "Qwen",
    "AC_MODEL_KEY": "key",
}


class SettingsTest(unittest.TestCase):
    def test_defaults_and_paths(self):
        s = Settings.default()
        self.assertEqual((s.update_hour, s.update_minute, s.update_second), (19, 55, 0))
        self.assertEqual(s.batch_size, 12)
        self.assertEqual(s.type_ids, DEFAULT_TYPE_IDS)
        self.assertEqual(s.local_input_dir.name, "inbox")
        self.assertEqual(s.local_output_dir.name, "output")
        dt = datetime(2025, 12, 21)
        self.assertEqual(s.input_filename(dt), "F0921920251221000000.csv")
        self.assertEqual(s.output_filename(dt), "WA028520251221000000.csv")
        self.assertEqual(day_based_inner_time_str(dt), "20251221000000")
        self.assertEqual(s.inner_time_str(dt), "20251221000000")
        self.assertTrue(s.remote_input_path(dt).endswith("/F0921920251221000000.csv"))
        self.assertTrue(s.remote_output_path(dt).endswith("/WA028520251221000000.csv"))
        self.assertEqual(s.lock_path().name, ".batch.frontline.lock")

    def test_profile_preset_is_the_single_business_default_source(self):
        """平台字段只是中性兜底；业务默认值全部来自当前业务线的 SETTING_DEFAULTS。"""
        defaults = get_profile("frontline").setting_defaults
        self.assertEqual(Settings.default(), Settings.from_env({}))
        for name, value in defaults.items():
            with self.subTest(field=name):
                self.assertEqual(getattr(Settings.default(), name), value)
        # 平台中性兜底不含业务线专属值
        self.assertEqual(Settings().input_prefix, "")
        self.assertEqual(Settings().type_ids, frozenset())

    def test_declaration_table_has_no_duplicate_defaults(self):
        """声明表只描述键名与类型；默认值全部由 dataclass 派生。"""
        for table, derived in ((sm._SETTINGS_FIELDS, sm._SETTINGS_DEFAULTS),
                               (sm._MODEL_FIELDS, sm._MODEL_DEFAULTS),
                               (sm._SFTP_FIELDS, sm._SFTP_DEFAULTS)):
            for spec in table:
                with self.subTest(spec=spec.key):
                    self.assertIn(spec.attr, derived)
                    self.assertFalse(hasattr(spec, "default"))

    def test_from_env_overrides_and_transport_config(self):
        """只有平台级键接受环境变量覆盖；命名/调度契约键由差异补丁定死。"""
        s = Settings.from_env({
            **FULL_ENV,
            "AC_BATCH_SIZE": "24",
            "AC_RETENTION_DRY_RUN": "true",
            "AC_MODEL_TIMEOUT_SECONDS": "60",
            "AC_SFTP_PORT": "2222",
        })
        self.assertEqual(s.batch_size, 24)
        self.assertEqual(s.update_hour, 19)          # 契约键不随 env 漂移
        self.assertEqual(s.type_ids, DEFAULT_TYPE_IDS)
        self.assertTrue(s.retention_dry_run)
        self.assertEqual(s.model.timeout_seconds, 60.0)
        self.assertEqual(s.sftp.port, 2222)
        cfg = s.transport_config(datetime(2025, 12, 21))
        for key in ("trigger_time", "TYPE_IDS", "BATCH_SIZE",
                    "INTERVAL_SECONDS", "RETRY_TIMES", "SFTP_HOSTNAME", "SFTP_PORT",
                    "SFTP_USERNAME", "SFTP_PASSWORD", "BASE_URL", "MODEL_NAME", "MODEL_KEY",
                    "INPUT_PATH", "OUTPUT_PATH", "REMOTE_INPUT_PATH", "REMOTE_OUTPUT_PATH"):
            self.assertIn(key, cfg)
        self.assertEqual(cfg["TYPE_IDS"], sorted(DEFAULT_TYPE_IDS))
        self.assertEqual(cfg["SFTP_HOSTNAME"], "sftp.example")

    def test_contract_keys_reject_env_overrides(self):
        """契约键出现在 env 中即报配置错，且不抹平业务线差异补丁。"""
        for key in ("AC_UPDATE_HOUR", "AC_UPDATE_DAY_OF_MONTH", "AC_INPUT_PREFIX",
                    "AC_OUTPUT_SUFFIX", "AC_TYPE_IDS", "AC_RETRY_TIMES",
                    "AC_REMOTE_INPUT_DIR"):
            with self.subTest(key=key):
                with self.assertRaises(ConfigurationError) as ctx:
                    Settings.from_env({**FULL_ENV, key: "9"})
                self.assertIn(key, str(ctx.exception))
                self.assertIn("SETTING_DEFAULTS", str(ctx.exception))

    def test_transport_config_paths_follow_filename_contract(self):
        s = Settings.from_env(FULL_ENV)
        cfg = s.transport_config(datetime(2025, 12, 21))
        self.assertTrue(cfg["INPUT_PATH"].endswith("F0921920251221000000.csv"))
        self.assertTrue(cfg["OUTPUT_PATH"].endswith("WA028520251221000000.csv"))
        self.assertEqual(cfg["REMOTE_INPUT_PATH"], s.remote_input_path(datetime(2025, 12, 21)))
        self.assertEqual(cfg["REMOTE_OUTPUT_PATH"], s.remote_output_path(datetime(2025, 12, 21)))

    def test_trigger_time(self):
        s = Settings.from_env(FULL_ENV)
        self.assertEqual(s.trigger_time(datetime(2025, 12, 21, 9, 30)),
                         datetime(2025, 12, 21, 20, 0, 0))

    def test_validate_requires_six_credentials(self):
        with self.assertRaises(ConfigurationError) as ctx:
            Settings.default().validate()
        self.assertIn("AC_SFTP_HOST", str(ctx.exception))
        self.assertIn("AC_MODEL_KEY", str(ctx.exception))
        Settings.from_env(FULL_ENV).validate()
        Settings.default().validate(strict=False)

    def test_validate_ranges(self):
        cases = [
            {"AC_UPDATE_HOUR": "24", "AC_UPDATE_MINUTE": "0", "AC_UPDATE_SECOND": "0"},
            {"AC_UPDATE_MINUTE": "60"},
            {"AC_BATCH_SIZE": "0"},
            {"AC_RETENTION_DAYS": "0"},
            {"AC_MODEL_TIMEOUT_SECONDS": "-1"},
            {"AC_SFTP_PORT": "0"},
        ]
        for extra in cases:
            with self.subTest(extra=extra):
                with self.assertRaises(ConfigurationError):
                    Settings.from_env({**FULL_ENV, **extra}).validate()

    def test_day_of_month_and_dir_resolution(self):
        # 月度调度日属业务线契约，按 profile 取；env 里同名键被明确拒绝
        self.assertEqual(Settings.from_env({}, profile="suixiao").update_day_of_month, 2)
        self.assertIsNone(Settings.from_env(FULL_ENV).update_day_of_month)
        with self.assertRaises(ConfigurationError):
            Settings.from_env({**FULL_ENV, "AC_UPDATE_DAY_OF_MONTH": "31"})
        s2 = Settings.from_env({**FULL_ENV, "AC_LOCAL_INPUT_DIR": "inbox"})
        self.assertEqual(s2.local_input_dir.name, "inbox")


if __name__ == "__main__":
    unittest.main(verbosity=2)
