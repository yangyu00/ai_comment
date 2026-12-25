"""回归：契约键不可跨线覆盖、子配置补丁、空闲心跳与状态目录同源（离线）。"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

from ai_comment import cli
from ai_comment.config import settings as sm
from ai_comment.config.settings import (Settings,
                                        contract_fields, resolve_profiles)
from ai_comment.profiles import PROFILE_NAMES, get_profile
from ai_comment.runtime import healthcheck, scheduler as scheduler_mod
from ai_comment.runtime import status as batch_status

FULL_ENV = {
    "AC_SFTP_HOST": "sftp.example",
    "AC_SFTP_USER": "user",
    "AC_SFTP_PASSWORD": "pwd",
    "AC_MODEL_BASE_URL": "http://model/v1/chat/completions",
    "AC_MODEL_NAME": "Qwen",
    "AC_MODEL_KEY": "key",
}


class ContractFieldTest(unittest.TestCase):
    def test_contract_fields_derive_from_presets(self):
        """契约键 = 显式保留键 ∪ 各线差异补丁，不另维护第二张白名单。"""
        keys = contract_fields()
        self.assertIn("input_prefix", keys)
        self.assertIn("update_hour", keys)
        for name in PROFILE_NAMES:
            with self.subTest(profile=name):
                self.assertTrue(set(get_profile(name).setting_defaults) <= keys)
        self.assertNotIn("batch_size", keys)
        self.assertNotIn("retention_days", keys)
        self.assertNotIn("local_output_dir", keys)

    def test_shared_env_does_not_smear_profile_differences(self):
        """模拟 cli.main 用同一份 env 构造三条线：差异完整且互不串线。"""
        env = {**FULL_ENV, "AC_BATCH_SIZE": "24"}
        m = {name: Settings.from_env(env, profile=name) for name in resolve_profiles(env)}
        self.assertEqual([m[n].input_prefix for n in PROFILE_NAMES],
                         ["F09219", "F09277", "F09276"])
        self.assertEqual([m[n].update_hour for n in PROFILE_NAMES], [19, 0, 19])
        self.assertEqual([m[n].effective_suffix("input") for n in PROFILE_NAMES],
                         ["csv", "AVL", "AVL"])
        self.assertEqual([m[n].batch_size for n in PROFILE_NAMES], [24, 24, 24])
        self.assertEqual(m["suixiao"].update_day_of_month, 2)
        self.assertIsNone(m["frontline"].update_day_of_month)

    def test_blank_contract_override_is_not_an_error(self):
        """空串不算显式覆盖。"""
        s = Settings.from_env({**FULL_ENV, "AC_UPDATE_HOUR": "", "AC_INPUT_PREFIX": "  "})
        self.assertEqual((s.update_hour, s.input_prefix), (19, "F09219"))

    def test_sub_config_preset_patch_takes_effect(self):
        """子配置字段也走同一套合并口径，差异补丁不再被 _MODEL_DEFAULTS 绕过。"""
        profile = get_profile("suixiao")
        patched = replace(profile, setting_defaults={
            **profile.setting_defaults,
            "sftp_port": 2222,
            "model_temperature": 0.9,
        })
        with patch.object(sm, "get_profile", lambda name: patched if name == "suixiao"
                          else get_profile(name)):
            sm.contract_fields.cache_clear()
            try:
                s = Settings.from_env({}, profile="suixiao")
                self.assertEqual(s.sftp.port, 2222)
                self.assertEqual(s.model.temperature, 0.9)
            finally:
                sm.contract_fields.cache_clear()


class IdleHeartbeatTest(unittest.TestCase):
    def test_waiting_loop_refreshes_heartbeat(self):
        """两次唤起之间的空闲期按间隔分片刷新心跳，且仍按墙上钟复核。"""
        sleeps, beats, called = [], [], []

        class FakeDatetime(datetime):
            seq: list = []

            @classmethod
            def now(cls, tz=None):
                return cls.seq.pop(0) if len(cls.seq) > 1 else cls.seq[0]

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        def heartbeat():
            beats.append(1)

        async def job():
            called.append(1)
            raise RuntimeError("stop")

        FakeDatetime.seq = [
            FakeDatetime(2026, 12, 25, 10, 0, 0),
            FakeDatetime(2026, 12, 25, 10, 1, 0),
            FakeDatetime(2026, 12, 25, 10, 2, 0),
            FakeDatetime(2026, 12, 25, 18, 0, 1),
        ]
        with patch.object(scheduler_mod, "datetime", FakeDatetime), \
             patch.object(scheduler_mod.asyncio, "sleep", fake_sleep):
            wrapper = scheduler_mod.schedule_at(
                hour=18, heartbeat=heartbeat, heartbeat_interval=60)(job)
            with self.assertRaises(RuntimeError):
                asyncio.run(wrapper())
        self.assertEqual(sleeps, [60, 60])
        self.assertEqual(len(beats), 2)
        self.assertEqual(called, [1])

    def test_run_scheduled_injects_status_heartbeat(self):
        """cli 把批次状态心跳下发给 schedule_at，等待期与批次期口径一致。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s = Settings.from_env({
                "AC_LOCAL_INPUT_DIR": str(root / "inbox"),
                "AC_LOCAL_OUTPUT_DIR": str(root / "output"),
            }, profile="frontline")
            (root / "output").mkdir()
            captured = {}

            def fake_schedule_at(**kwargs):
                captured.update(kwargs)

                def deco(func):
                    async def wrapper():
                        return None
                    return wrapper
                return deco

            with patch.object(cli, "_catch_up_if_missed", new_callable=AsyncMock), \
                 patch.object(cli, "schedule_at", fake_schedule_at):
                asyncio.run(cli.run_scheduled(s))
            self.assertEqual(captured["heartbeat_interval"], s.status_heartbeat_seconds)
            self.assertTrue(callable(captured["heartbeat"]))
            captured["heartbeat"]()
            self.assertTrue(batch_status.status_path(s).is_file())
            self.assertIn("heartbeat_at", batch_status.read_status(s))

    def test_refreshed_idle_heartbeat_stays_healthy(self):
        """空闲期持续刷新时，HEALTHCHECK 不会因 phase=idle 误判不健康。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s = Settings.from_env({
                "AC_LOCAL_INPUT_DIR": str(root / "inbox"),
                "AC_LOCAL_OUTPUT_DIR": str(root / "output"),
            }, profile="frontline")
            (root / "output").mkdir()
            batch_status.record_idle(s)
            stale = (datetime.now() - timedelta(seconds=600)).isoformat(timespec="seconds")
            path = batch_status.status_path(s)
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["heartbeat_at"] = stale
            path.write_text(json.dumps(payload), encoding="utf-8")
            with patch.object(healthcheck, "_PROC_CMDLINE", root / "no-proc"):
                self.assertFalse(healthcheck.check(root)[0])
                batch_status.record_heartbeat(s)
                ok, reason = healthcheck.check(root)
                self.assertTrue(ok, reason)


class StatusDirSingleSourceTest(unittest.TestCase):
    def test_healthcheck_uses_custom_env_file(self):
        """自定义 .env 经 AI_COMMENT_ENV_FILE 传递，状态目录仍与写入侧同源。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            custom = root / "custom_status"
            custom.mkdir()
            env_file = root / "custom.env"
            env_file.write_text(f"AC_LOCAL_OUTPUT_DIR={custom}\n", encoding="utf-8")
            status = custom / ".batch.frontline.status"
            status.write_text(json.dumps({
                "phase": "idle", "heartbeat_at": datetime.now().isoformat(timespec="seconds"),
                "stale_seconds": 300, "last_result": "success",
                "consecutive_failures": 0,
            }), encoding="utf-8")

            with patch.object(healthcheck, "_PROC_CMDLINE", root / "no-proc"), \
                 patch.dict(os.environ, {"AI_COMMENT_ENV_FILE": str(env_file)}):
                ok, reason = healthcheck.check()
                self.assertTrue(ok, reason)
                self.assertIn("1 条业务线心跳新鲜", reason)

    def test_healthcheck_follows_configured_output_dir(self):
        """AC_LOCAL_OUTPUT_DIR 写在 .env 时，状态目录仍与写入侧同源。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            custom = root / "custom_status"
            custom.mkdir()
            (root / ".env").write_text(
                f"AC_LOCAL_OUTPUT_DIR={custom}\nAC_PROFILES=frontline,suixiao,zhixiao\n",
                encoding="utf-8")
            status = custom / ".batch.frontline.status"
            fresh = datetime.now().isoformat(timespec="seconds")
            payload = {"phase": "idle", "heartbeat_at": fresh, "stale_seconds": 300,
                       "last_result": "success", "consecutive_failures": 0}
            status.write_text(json.dumps(payload), encoding="utf-8")

            with patch.object(healthcheck, "_PROC_CMDLINE", root / "no-proc"), \
                 patch("ai_comment.config.env.DEFAULT_ENV_PATH", root / ".env"):
                ok, reason = healthcheck.check()
                self.assertTrue(ok, reason)
                self.assertIn("1 条业务线心跳新鲜", reason)

                payload["heartbeat_at"] = (
                    datetime.now() - timedelta(seconds=600)).isoformat(timespec="seconds")
                status.write_text(json.dumps(payload), encoding="utf-8")
                ok, reason = healthcheck.check()
                self.assertFalse(ok)
                self.assertIn("心跳已陈旧", reason)

    def test_explicit_root_keeps_offline_check_path(self):
        """排障/离线显式传 root 时仍按 <root>/output 判定。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "output").mkdir()
            with patch.object(healthcheck, "_PROC_CMDLINE", root / "no-proc"):
                ok, reason = healthcheck.check(root)
            self.assertTrue(ok)
            self.assertIn("启动期", reason)

    def test_project_root_env_is_resolved_before_env_file(self):
        """AC_PROJECT_ROOT 只在模块导入时求值，写在 .env 里不生效。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("AC_PROJECT_ROOT=/some/other/root\n", encoding="utf-8")
            with patch("ai_comment.config.env.DEFAULT_ENV_PATH", root / ".env"), \
                 patch.dict(os.environ, {}, clear=False):
                from ai_comment.config.env import apply_env_file
                apply_env_file()
                self.assertEqual(os.environ.get("AC_PROJECT_ROOT"), "/some/other/root")
                self.assertNotEqual(sm.PROJECT_ROOT, Path("/some/other/root"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
