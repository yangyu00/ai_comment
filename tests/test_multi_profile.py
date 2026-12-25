"""多业务线同时常驻：启用集合、分锁隔离、独立调度参数、清理与自检口径（离线）。"""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from ai_comment import cli
from ai_comment.config.settings import (ConfigurationError, Settings,
                                        resolve_profiles)
from ai_comment.profiles import PROFILE_NAMES


def _settings_map(root: Path | None = None, env: dict | None = None) -> dict[str, Settings]:
    e = dict(env or {})
    if root is not None:
        e.setdefault("AC_LOCAL_INPUT_DIR", str(root / "inbox"))
        e.setdefault("AC_LOCAL_OUTPUT_DIR", str(root / "output"))
    return {name: Settings.from_env(e, profile=name)
            for name in resolve_profiles({})}


class ResolveProfilesTest(unittest.TestCase):
    def test_default_is_all_profiles(self):
        self.assertEqual(resolve_profiles({}), PROFILE_NAMES)
        self.assertEqual(len(resolve_profiles({})), 3)

    def test_explicit_subset_keeps_order_and_dedups(self):
        self.assertEqual(resolve_profiles({"AC_PROFILES": "zhixiao,frontline,zhixiao"}),
                         ("zhixiao", "frontline"))

    def test_unknown_profile_is_configuration_error(self):
        with self.assertRaises(ConfigurationError):
            resolve_profiles({"AC_PROFILES": "frontline,bogus"})

    def test_blank_falls_back_to_all(self):
        self.assertEqual(resolve_profiles({"AC_PROFILES": "  "}), PROFILE_NAMES)


class SettingsMapTest(unittest.TestCase):
    def test_each_profile_uses_its_own_preset(self):
        m = _settings_map()
        self.assertEqual(set(m), set(PROFILE_NAMES))
        self.assertEqual([m[n].input_prefix for n in ("frontline", "suixiao", "zhixiao")],
                         ["F09219", "F09277", "F09276"])
        self.assertEqual([m[n].update_hour for n in ("frontline", "suixiao", "zhixiao")],
                         [19, 0, 19])
        self.assertEqual(m["suixiao"].update_day_of_month, 2)
        self.assertIsNone(m["frontline"].update_day_of_month)
        self.assertEqual(m["suixiao"].schedule_cycle_seconds(), 86400 * 28)

    def test_explicit_profile_overrides_env_key(self):
        s = Settings.from_env({"AC_PROFILE": "suixiao"}, profile="frontline")
        self.assertEqual(s.profile, "frontline")
        self.assertEqual(s.input_prefix, "F09219")

    def test_lock_paths_are_isolated_per_profile(self):
        m = _settings_map()
        paths = {name: s.lock_path().name for name, s in m.items()}
        self.assertEqual(paths, {
            "frontline": ".batch.frontline.lock",
            "suixiao": ".batch.suixiao.lock",
            "zhixiao": ".batch.zhixiao.lock",
        })
        self.assertEqual(len(set(paths.values())), 3)

    def test_in_process_locks_are_isolated_per_profile(self):
        self.assertIs(cli._lock_for("frontline"), cli._lock_for("frontline"))
        locks = {cli._lock_for(name) for name in PROFILE_NAMES}
        self.assertEqual(len(locks), 3)


class AllScheduledTest(unittest.TestCase):
    def test_gathers_one_scheduler_per_profile(self):
        m = _settings_map()
        called = []

        async def fake_run_scheduled(settings):
            called.append(settings.profile)

        with patch.object(cli, "run_scheduled", fake_run_scheduled):
            asyncio.run(cli.run_all_scheduled(m))
        self.assertEqual(sorted(called), sorted(PROFILE_NAMES))

    def test_each_profile_gets_its_own_schedule_parameters(self):
        """三条业务线各自按自己的调度时刻唤起，不共用一个 schedule_at。"""
        m = _settings_map()
        captured = []

        def fake_schedule_at(**kwargs):
            captured.append(kwargs)

            def deco(func):
                async def wrapper():
                    return None
                return wrapper
            return deco

        with patch.object(cli, "schedule_at", fake_schedule_at):
            asyncio.run(cli.run_all_scheduled(m))
        self.assertEqual(len(captured), 3)
        by_hour = {(c["hour"], c["minute"], c["day_of_month"]) for c in captured}
        self.assertEqual(by_hour, {(19, 55, None), (0, 0, 2), (19, 0, None)})

    def test_run_cleanup_only_covers_every_profile(self):
        """三条命名契约不同，启动前一次合并扫描必须覆盖全部业务线。"""
        with tempfile.TemporaryDirectory() as tmp:
            m = _settings_map(Path(tmp))
            seen = []
            with patch.object(cli, "cleanup_many", lambda targets: seen.extend(
                    s.profile for s in targets)):
                asyncio.run(cli.run(m, cli.parse_args(["--cleanup-only"])))
            self.assertEqual(len(seen), len(PROFILE_NAMES))
            self.assertEqual(sorted(seen), sorted(PROFILE_NAMES))

    def test_run_check_prints_all_profiles(self):
        m = _settings_map()
        with self.assertLogs("ai_comment.cli", level="INFO") as logs:
            asyncio.run(cli.run(m, cli.parse_args(["--check"])))
        checks = [line for line in logs.output if "配置自检通过" in line]
        self.assertEqual(len(checks), 3)
        for name in PROFILE_NAMES:
            with self.subTest(name=name):
                self.assertTrue(any(f"业务线 {name}" in line for line in checks))

    def test_run_check_with_profile_prints_one(self):
        m = _settings_map()
        with self.assertLogs("ai_comment.cli", level="INFO") as logs:
            asyncio.run(cli.run(m, cli.parse_args(["--check", "--profile", "suixiao"])))
        checks = [line for line in logs.output if "配置自检通过" in line]
        self.assertEqual(len(checks), 1)
        self.assertIn("业务线 suixiao", checks[0])

    def test_run_once_requires_enabled_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            m = _settings_map(Path(tmp))
            args = cli.parse_args(["--once", "2025-12-21", "--profile", "suixiao"])
            with patch.object(cli, "run_pipeline", new_callable=AsyncMock) as mocked:
                asyncio.run(cli.run(m, args))
            self.assertEqual(mocked.await_args.args[0].profile, "suixiao")

    def test_run_once_rejects_disabled_profile(self):
        m = {"frontline": Settings.from_env({}, profile="frontline")}
        args = cli.parse_args(["--once", "2025-12-21", "--profile", "suixiao"])
        with self.assertRaises(ConfigurationError):
            asyncio.run(cli.run(m, args))


class GlobalConcurrencyTest(unittest.TestCase):
    """三条线并行时模型并发峰值由进程级总闸控制，不是各线配额之和。"""

    def test_limit_is_max_not_sum(self):
        from dataclasses import replace
        m = _settings_map()
        self.assertEqual(cli.global_model_concurrency(m), 12)
        self.assertLess(cli.global_model_concurrency(m),
                        sum(s.model_concurrency for s in m.values()))
        m["frontline"] = replace(m["frontline"], model_concurrency=24)
        self.assertEqual(cli.global_model_concurrency(m), 24)

    def test_pipeline_receives_shared_semaphore(self):
        """跨进程总闸下发到分块级；ModelClient 只做进程内限流。"""
        from datetime import datetime
        from ai_comment.clients.model_client import ModelClient
        m = _settings_map()

        async def scenario():
            semaphore = asyncio.Semaphore(cli.global_model_concurrency(m))
            cli._MODEL_SEMAPHORE.set(semaphore)
            cfg = cli._task_pipeline(m["frontline"], datetime(2025, 12, 21))[0][1][0]
            return cfg["BATCH_QUOTA"], ModelClient(cfg)._semaphore

        quota, in_process = asyncio.run(scenario())
        cli._MODEL_SEMAPHORE.set(None)
        self.assertIsInstance(quota, asyncio.Semaphore)
        self.assertEqual(quota._value, cli.global_model_concurrency(m))
        self.assertIsInstance(in_process, asyncio.Semaphore)
        self.assertEqual(in_process._value, m["frontline"].model_concurrency)


async def _noop(*args, **kwargs):
    return None


class ArgsAndMainTest(unittest.TestCase):
    def test_once_without_profile_is_arg_error(self):
        with self.assertRaises(SystemExit) as ctx:
            cli.parse_args(["--once", "2025-12-21"])
        self.assertEqual(ctx.exception.code, 2)

    def test_profile_on_resident_mode_is_arg_error(self):
        """常驻不允许「单独指定一个业务线启动」。"""
        for argv in (["--profile", "suixiao"], ["schedule", "--profile", "suixiao"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as ctx:
                cli.parse_args(argv)
            self.assertEqual(ctx.exception.code, 2)

    def test_check_prints_all_three_by_default(self):
        with self.assertLogs("ai_comment.cli", level="INFO") as logs:
            self.assertEqual(cli.main(["--check", "--no-env-file"]), 0)
        checks = [line for line in logs.output if "配置自检通过" in line]
        self.assertEqual(len(checks), 3)

    def test_unknown_enabled_profile_is_exit_code_2(self):
        with patch.dict(os.environ, {"AC_PROFILES": "frontline,bogus"}, clear=False):
            self.assertEqual(cli.main(["--check", "--no-env-file"]), 2)

    def test_once_locates_single_profile(self):
        creds = {
            "AC_SFTP_HOST": "sftp.example", "AC_SFTP_USER": "user",
            "AC_SFTP_PASSWORD": "pwd", "AC_MODEL_BASE_URL": "http://model/v1/chat/completions",
            "AC_MODEL_NAME": "Qwen", "AC_MODEL_KEY": "key",
        }
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {
                 **creds,
                 "AC_LOCAL_INPUT_DIR": str(Path(tmp) / "inbox"),
                 "AC_LOCAL_OUTPUT_DIR": str(Path(tmp) / "output"),
             }, clear=False), \
             patch.object(cli, "run_pipeline", new_callable=AsyncMock) as mocked:
            self.assertEqual(
                cli.main(["--once", "2025-12-21", "--profile", "suixiao", "--no-env-file"]), 0)
        self.assertEqual(mocked.await_args.args[0].profile, "suixiao")


if __name__ == "__main__":
    unittest.main(verbosity=2)
