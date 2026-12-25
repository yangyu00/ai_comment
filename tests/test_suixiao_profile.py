"""随销月度业务线的离线回归：配置、启动、契约、全链路。

全部离线：不连 SFTP / 模型服务；模型调用通过注入假客户端完成。
"""

from __future__ import annotations

import asyncio
import csv
import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from ai_comment import cli
from ai_comment.cli import parse_args, run_pipeline
from ai_comment.config.settings import ConfigurationError, Settings
from ai_comment.profiles import PROFILE_NAMES, get_profile
from ai_comment.contract.comment_payload import extract_comment_payload
from ai_comment.profiles.suixiao.contract import SxQaInput, SxQaOutput
from ai_comment.prompts.base import PromptPackage
from ai_comment.prompts.registry import PromptRegistry
from ai_comment.runtime.retention import cleanup

TRIGGER = datetime(2025, 12, 21)

# 与 io_samples/suixiao 真实字段形态一致的两行（用于单元级构造）
SX_ROWS = (
    "qgi4m002\t中级\t三星\t低产低销\n"
    "j4zhd77p\t0\t无星\t低产高销\n"
)
FAKE_COMMENT = "该员工营装维服一体化能力较强，但劳效方面仍有提升空间。"
FAKE_LLM_RESULT = json.dumps({"performance_review_comments": FAKE_COMMENT}, ensure_ascii=False)


async def _fake_batch(model_api, sys_contents, user_contents):
    assert len(sys_contents) == len(user_contents)
    return [FAKE_LLM_RESULT for _ in sys_contents]


class ProfileSelectionTest(unittest.TestCase):
    def test_registered_profiles(self):
        self.assertEqual(PROFILE_NAMES, ("frontline", "suixiao", "zhixiao"))
        self.assertIs(get_profile("suixiao"), get_profile("suixiao"))
        self.assertEqual(get_profile("frontline").name, "frontline")
        with self.assertRaises(ValueError):
            get_profile("not-exist")

    def test_unknown_profile_is_configuration_error(self):
        with self.assertRaises(ConfigurationError):
            Settings.from_env({"AC_PROFILE": "not-exist"})
        with self.assertRaises(ConfigurationError):
            Settings(profile="not-exist").validate(strict=False)

    def test_suixiao_preset_matches_original_config(self):
        s = Settings.from_env({"AC_PROFILE": "suixiao"})
        self.assertEqual((s.update_hour, s.update_minute, s.update_second), (0, 0, 0))
        self.assertEqual(s.update_day_of_month, 2)
        self.assertEqual(s.delay_second, 300)
        self.assertEqual(s.type_ids, frozenset({"sx01"}))
        self.assertEqual(s.batch_size, 12)
        self.assertEqual(s.input_prefix, "F09277")
        self.assertEqual(s.output_prefix_csv, "WA0315")
        self.assertEqual(s.input_suffix, "AVL")
        self.assertEqual(s.remote_input_dir, "/ftpdata2/data_reverse/wangsi")
        self.assertEqual(s.remote_output_dir, "/ftpdata2/data_reverse/wangsi")
        self.assertEqual((s.interval_seconds, s.retry_times), (3600, 500))
        self.assertEqual(s.schedule_cycle_seconds(), 28 * 86400)

    def test_frontline_profile_keeps_original_defaults(self):
        s = Settings.default()
        self.assertEqual(s.profile, "frontline")
        self.assertEqual((s.update_hour, s.update_minute), (19, 55))
        self.assertIsNone(s.update_day_of_month)
        self.assertEqual(s.input_prefix, "F09219")
        self.assertEqual(s.input_suffix, "")
        self.assertEqual(s.schedule_cycle_seconds(), 86400)

    def test_contract_keys_cannot_be_overridden(self):
        """命名/调度/轮询属业务线契约，同名 env 键被拒绝；平台级键仍可覆盖。"""
        from ai_comment.config.settings import ConfigurationError
        for key in ("AC_INPUT_PREFIX", "AC_INPUT_SUFFIX", "AC_RETRY_TIMES",
                    "AC_UPDATE_DAY_OF_MONTH"):
            with self.subTest(key=key):
                with self.assertRaises(ConfigurationError):
                    Settings.from_env({"AC_PROFILE": "suixiao", key: "9"})
        s = Settings.from_env({"AC_PROFILE": "suixiao", "AC_BATCH_SIZE": "7"})
        self.assertEqual(s.batch_size, 7)
        self.assertEqual(s.input_prefix, "F09277")
        self.assertEqual(s.input_suffix, "AVL")
        self.assertEqual((s.retry_times, s.update_day_of_month), (500, 2))

    def test_transport_config_projects_profile(self):
        s = Settings.from_env({"AC_PROFILE": "suixiao"})
        cfg = s.transport_config(TRIGGER)
        self.assertEqual(cfg["PROFILE"], "suixiao")
        self.assertIsInstance(cfg["PROMPT_REGISTRY"], PromptRegistry)
        self.assertTrue(callable(cfg["PROMPT_KEY"]))
        self.assertEqual(cfg["TYPE_IDS"], ["sx01"])


class SuixiaoNamingTest(unittest.TestCase):
    def setUp(self):
        self.s = Settings.from_env({"AC_PROFILE": "suixiao"})

    def test_monthly_filenames(self):
        self.assertEqual(self.s.inner_time_str(TRIGGER), "20251201000000")
        self.assertEqual(self.s.input_filename(TRIGGER), "F0927720251201000000.AVL")
        self.assertEqual(self.s.output_filename(TRIGGER), "WA031520251201000000.csv")
        self.assertTrue(self.s.remote_input_path(TRIGGER).endswith("/F0927720251201000000.AVL"))
        self.assertTrue(self.s.remote_output_path(TRIGGER).endswith("/WA031520251201000000.csv"))

    def test_inner_time_ignores_trigger_day(self):
        self.assertEqual(self.s.inner_time_str(TRIGGER),
                         self.s.inner_time_str(datetime(2025, 12, 2)))

    def test_effective_suffix(self):
        self.assertEqual(self.s.effective_suffix("input"), "AVL")
        self.assertEqual(self.s.effective_suffix("output"), "csv")
        self.assertEqual(Settings.default().effective_suffix("input"), "csv")

    def test_trigger_time_uses_schedule_moment(self):
        self.assertEqual(self.s.trigger_time(datetime(2025, 12, 2, 9, 30)),
                         datetime(2025, 12, 2, 0, 5, 0))


class SuixiaoPromptTest(unittest.TestCase):
    def setUp(self):
        self.pkg = get_profile("suixiao").prompt_registry.get("sx01")

    def test_static_registry_is_isolated(self):
        self.assertIsInstance(self.pkg, PromptPackage)
        self.assertEqual([k for k, _ in get_profile("suixiao").prompt_registry.list_packages()],
                         ["sx01"])
        self.assertIsNone(get_profile("suixiao").prompt_registry.get("1"))
        self.assertIsNone(get_profile("frontline").prompt_registry.get("sx01"))

    def test_no_dynamic_short_module(self):
        self.assertNotIn("sx01", sys.modules)
        self.assertIn("ai_comment.profiles.suixiao.contract", sys.modules)

    def test_sys_prompt_and_args(self):
        from ai_comment.profiles.suixiao.text import SX_SYS_PROMPT
        self.assertEqual(self.pkg.sys_prompt, SX_SYS_PROMPT)
        self.assertIn("中国移动公司的管理人员", self.pkg.sys_prompt)
        self.assertEqual(list(self.pkg.prompt_args), ["skill_tag"])

    def test_user_prompt_renders_skill_tag(self):
        inp = SxQaInput("j4zhd77p", "0", "无星", "低产高销")
        rendered = self.pkg.get_user_prompt(inp)
        self.assertIn("营装维服评价星级: 无星; 劳效: 低产型; 销售能力: 高销", rendered)
        self.assertIn("输出评语", rendered)


class SuixiaoContractTest(unittest.TestCase):
    def _output(self):
        return SxQaOutput(SxQaInput("qgi4m002", "中级", "三星", "低产低销"))

    def test_input_and_output_fields(self):
        inp = SxQaInput("qgi4m002", "中级", "三星", "低产低销")
        self.assertEqual((inp.employee_id, inp.grade, inp.star, inp.prod_capacity),
                         ("qgi4m002", "中级", "三星", "低产低销"))
        self.assertIn("劳效: 低产型; 销售能力: 低销", inp.skill_tag)

    def test_str_is_four_tab_columns(self):
        out = self._output()
        out.parse(FAKE_LLM_RESULT)
        parts = str(out).split("\t")
        self.assertEqual(len(parts), 4)
        self.assertEqual(parts[:3], ["qgi4m002", "三星", "低产低销"])
        self.assertEqual(parts[3], FAKE_COMMENT)

    def test_parse_plain_json(self):
        out = self._output()
        out.parse(FAKE_LLM_RESULT)
        self.assertEqual(out.comment, FAKE_COMMENT)

    def test_parse_code_block_and_think(self):
        out = self._output()
        out.parse("<think>\u63a8\u7406\u4e2d</think>\n```json\n" + FAKE_LLM_RESULT + "\n```")
        self.assertEqual(out.comment, FAKE_COMMENT)

    def test_parse_chinese_quotes(self):
        out = self._output()
        out.parse('{“performance_review_comments”： “中文评语"}')
        self.assertEqual(out.comment, "中文评语")

    def test_malformed_result_degrades_to_empty(self):
        for raw in ("", "not a json", "{}", "[]", None):
            with self.subTest(raw=raw):
                out = self._output()
                out.parse(raw)
                self.assertEqual(out.comment, "")
                self.assertEqual(len(str(out).split("\t")), 4)

    def test_extract_payload_returns_dict_or_empty(self):
        self.assertEqual(extract_comment_payload("garbage"), {})
        self.assertIsInstance(extract_comment_payload(FAKE_LLM_RESULT), dict)

    def test_constructor_keeps_raw_values(self):
        """空值记号由 generate.py 读取层统一归一化，契约层不做第二次转换。"""
        inp = SxQaInput("qgi4m002", "NULL", "\\N", "null")
        self.assertEqual(inp.grade, "NULL")
        self.assertEqual(inp.star, "\\N")
        self.assertEqual(inp.prod_capacity, "null")


class SuixiaoPipelineOfflineTest(unittest.TestCase):
    def _settings(self, root: Path) -> Settings:
        inbox = root / "inbox"
        output = root / "output"
        inbox.mkdir()
        output.mkdir()
        return Settings.from_env({
            "AC_PROFILE": "suixiao",
            "AC_LOCAL_INPUT_DIR": str(inbox),
            "AC_LOCAL_OUTPUT_DIR": str(output),
        })

    def _run_spec2(self, settings):
        import ai_comment.pipeline.generate as analyzer
        with patch.object(analyzer, "async_llm_batch_queries", _fake_batch):
            asyncio.run(run_pipeline(settings, TRIGGER, spec=2))

    def test_full_chain_avl_to_wa0315(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp))
            (s.local_input_dir / s.input_filename(TRIGGER)).write_text(SX_ROWS, encoding="utf-8")
            self._run_spec2(s)
            result = s.local_output_dir / s.output_filename(TRIGGER)
            self.assertTrue(result.exists())
            self.assertFalse(Path(str(result) + ".part").exists())
            with result.open(encoding="utf-8", newline="") as file:
                rows = [r for r in csv.reader(file, delimiter="\t") if r]
            self.assertEqual(len(rows), 2)
            for row in rows:
                self.assertEqual(len(row), 4)
                self.assertEqual(row[3], FAKE_COMMENT)
            self.assertEqual(rows[0][:3], ["qgi4m002", "三星", "低产低销"])

    def test_null_markers_never_become_nan(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp))
            (s.local_input_dir / s.input_filename(TRIGGER)).write_text(
                "E003\tP5\t\\N\t高产高销\n", encoding="utf-8")
            self._run_spec2(s)
            with (s.local_output_dir / s.output_filename(TRIGGER)).open(encoding="utf-8") as file:
                row = list(csv.reader(file, delimiter="\t"))[0]
            self.assertEqual(len(row), 4)
            self.assertEqual(row[1], "")
            self.assertNotIn("nan", row)

    def test_missing_input_fails_batch(self):
        from ai_comment.runtime.scheduler import BatchFailedError
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp))
            with self.assertRaises(BatchFailedError):
                self._run_spec2(s)
            self.assertFalse((s.local_output_dir / (s.output_filename(TRIGGER) + ".part")).exists())


class SuixiaoSampleContractTest(unittest.TestCase):
    """io_samples/suixiao 与真实 AVL 字段形态一致，且能被流水线直接消费。"""

    ROOT = Path(__file__).resolve().parent.parent
    SAMPLE_IN = ROOT / "io_samples" / "suixiao" / "F0927720261201000000.AVL"
    SAMPLE_OUT = ROOT / "io_samples" / "suixiao" / "WA031520261201000000.csv"

    @staticmethod
    def _rows(path):
        with path.open(encoding="utf-8", newline="") as file:
            return [r for r in csv.reader(file, delimiter="\t") if r]

    def test_input_sample_matches_real_avl_shape(self):
        rows = self._rows(self.SAMPLE_IN)
        self.assertEqual(len(rows), 10)
        for row in rows:
            with self.subTest(employee=row[0]):
                self.assertEqual(len(row), 4)
                self.assertIn(row[1], {"0", "中级", "高级"})
                self.assertIn(row[2], {"无星", "三星", "四星", "五星"})
                self.assertIn(row[3], {"低产低销", "低产高销", "高产低销", "高产高销"})

    def test_output_sample_is_row_wise_counterpart(self):
        ins, outs = self._rows(self.SAMPLE_IN), self._rows(self.SAMPLE_OUT)
        self.assertEqual(len(outs), len(ins))
        for i, (src, dst) in enumerate(zip(ins, outs)):
            with self.subTest(row=i):
                self.assertEqual(len(dst), 4)
                self.assertEqual(dst[:3], [src[0], src[2], src[3]])
                self.assertTrue(dst[3])
                self.assertNotIn("\t", dst[3])

    def test_skill_tag_from_real_capacity_labels(self):
        for row in self._rows(self.SAMPLE_IN):
            inp = SxQaInput(*row)
            with self.subTest(employee=row[0]):
                self.assertIn(f"营装维服评价星级: {row[2]}", inp.skill_tag)
                self.assertIn(f"劳效: {row[3][:2]}型", inp.skill_tag)
                self.assertIn(f"销售能力: {row[3][2:]}", inp.skill_tag)

    def test_sample_runs_through_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox, output = root / "inbox", root / "output"
            inbox.mkdir()
            output.mkdir()
            s = Settings.from_env({
                "AC_PROFILE": "suixiao",
                "AC_LOCAL_INPUT_DIR": str(inbox),
                "AC_LOCAL_OUTPUT_DIR": str(output),
            })
            (inbox / s.input_filename(TRIGGER)).write_bytes(self.SAMPLE_IN.read_bytes())
            import ai_comment.pipeline.generate as analyzer
            with patch.object(analyzer, "async_llm_batch_queries", _fake_batch):
                asyncio.run(run_pipeline(s, TRIGGER, spec=2))
            result = output / s.output_filename(TRIGGER)
            self.assertTrue(result.exists())
            self.assertFalse(Path(str(result) + ".part").exists())
            rows = self._rows(result)
            self.assertEqual(len(rows), 10)
            for src, dst in zip(self._rows(self.SAMPLE_IN), rows):
                with self.subTest(employee=src[0]):
                    self.assertEqual(len(dst), 4)
                    self.assertEqual(dst[:3], [src[0], src[2], src[3]])
                    self.assertEqual(dst[3], FAKE_COMMENT)


class SuixiaoRetentionTest(unittest.TestCase):
    def test_avl_and_csv_products_are_cleaned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox, output = root / "inbox", root / "output"
            inbox.mkdir()
            output.mkdir()
            s = replace(Settings.from_env({"AC_PROFILE": "suixiao"}),
                        local_input_dir=inbox, local_output_dir=output,
                        retention_days=30, retention_dry_run=False)
            (inbox / "F0927720200101000000.AVL").write_text("old", encoding="utf-8")
            (output / "WA031520200101000000.csv").write_text("old", encoding="utf-8")
            (inbox / "F0921920200101000000.csv").write_text("other line", encoding="utf-8")
            (inbox / "F0927720251201000000.AVL").write_text("fresh", encoding="utf-8")
            result = cleanup(s, now=datetime(2025, 12, 23), tmp_max_age_seconds=0)
            self.assertEqual(len(result["removed"]), 2)
            self.assertFalse((inbox / "F0927720200101000000.AVL").exists())
            self.assertFalse((output / "WA031520200101000000.csv").exists())
            self.assertTrue((inbox / "F0921920200101000000.csv").exists())
            self.assertTrue((inbox / "F0927720251201000000.AVL").exists())


class SuixiaoCliTest(unittest.TestCase):
    def test_profile_arg_and_check(self):
        args = parse_args(["--check", "--profile", "suixiao", "--no-env-file"])
        self.assertEqual(args.profile, "suixiao")
        with patch.dict(os.environ, {}, clear=False):
            self.assertEqual(cli.main(["--check", "--no-env-file", "--profile", "suixiao"]), 0)

    def test_unknown_profile_returns_2(self):
        with patch.dict(os.environ, {}, clear=False):
            self.assertEqual(cli.main(["--check", "--no-env-file", "--profile", "bogus"]), 2)

    def test_env_profile_is_honoured(self):
        with patch.dict(os.environ, {"AC_PROFILE": "suixiao"}, clear=False):
            s = Settings.from_env()
            self.assertEqual(s.input_prefix, "F09277")
            self.assertEqual(cli.main(["--check", "--no-env-file"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
