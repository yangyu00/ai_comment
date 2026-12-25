"""直销日度业务线的离线回归：配置、启动、契约、全链路。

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
from ai_comment.profiles.zhixiao.contract import ZxQaInput, ZxQaOutput
from ai_comment.prompts.base import PromptPackage
from ai_comment.prompts.registry import PromptRegistry
from ai_comment.runtime.retention import cleanup

TRIGGER = datetime(2025, 12, 21)
# 与 io_samples/zhixiao 样例文件名一致的触发日（图中真实 AVL 的日期）
SAMPLE_TRIGGER = datetime(2026, 12, 23)

# 取自真实 F0927620261223000000.AVL 的 head -10 中两行：3 列，无多余列
ZX_ROWS = (
    "c52xy01b\t高产能人员\t强外拓型\n"
    "b52dn014\t低产能人员\t波动型\n"
)
FAKE_COMMENT = "产能处于高档且外拓画像稳定，建议把有效拜访节奏固化为可复制打法。"
FAKE_LLM_RESULT = json.dumps({"performance_review_comments": FAKE_COMMENT}, ensure_ascii=False)


async def _fake_batch(model_api, sys_contents, user_contents):
    assert len(sys_contents) == len(user_contents)
    return [FAKE_LLM_RESULT for _ in sys_contents]


class ProfileSelectionTest(unittest.TestCase):
    def test_three_profiles_registered(self):
        self.assertEqual(PROFILE_NAMES, ("frontline", "suixiao", "zhixiao"))
        self.assertIs(get_profile("zhixiao"), get_profile("zhixiao"))
        self.assertEqual(get_profile("zhixiao").name, "zhixiao")
        with self.assertRaises(ValueError):
            get_profile("not-exist")

    def test_unknown_profile_is_configuration_error(self):
        with self.assertRaises(ConfigurationError):
            Settings.from_env({"AC_PROFILE": "not-exist"})
        with self.assertRaises(ConfigurationError):
            Settings(profile="not-exist").validate(strict=False)

    def test_zhixiao_preset_matches_original_config(self):
        s = Settings.from_env({"AC_PROFILE": "zhixiao"})
        self.assertEqual((s.update_hour, s.update_minute, s.update_second), (19, 0, 0))
        self.assertIsNone(s.update_day_of_month)
        self.assertEqual(s.delay_second, 300)
        self.assertEqual(s.type_ids, frozenset({"zx01"}))
        self.assertEqual(s.batch_size, 12)
        self.assertEqual(s.input_prefix, "F09276")
        self.assertEqual(s.output_prefix_csv, "WA0314")
        self.assertEqual(s.input_suffix, "AVL")
        self.assertEqual(s.file_main_suffix, "csv")
        self.assertEqual(s.remote_input_dir, "/ftpdata2/data_reverse/wangsi")
        self.assertEqual(s.remote_output_dir, "/ftpdata2/data_reverse/wangsi")
        self.assertEqual((s.interval_seconds, s.retry_times), (600, 120))
        self.assertEqual(s.schedule_cycle_seconds(), 86400)

    def test_other_profiles_unchanged(self):
        self.assertEqual(Settings.default().input_prefix, "F09219")
        self.assertEqual(Settings.default().update_hour, 19)
        suixiao = Settings.from_env({"AC_PROFILE": "suixiao"})
        self.assertEqual(suixiao.input_prefix, "F09277")
        self.assertEqual(suixiao.update_day_of_month, 2)

    def test_contract_keys_cannot_be_overridden(self):
        """命名/调度/轮询属业务线契约，同名 env 键被拒绝；平台级键仍可覆盖。"""
        from ai_comment.config.settings import ConfigurationError
        for key in ("AC_INPUT_PREFIX", "AC_INPUT_SUFFIX", "AC_RETRY_TIMES",
                    "AC_UPDATE_HOUR"):
            with self.subTest(key=key):
                with self.assertRaises(ConfigurationError):
                    Settings.from_env({"AC_PROFILE": "zhixiao", key: "9"})
        s = Settings.from_env({"AC_PROFILE": "zhixiao", "AC_BATCH_SIZE": "7"})
        self.assertEqual(s.batch_size, 7)
        self.assertEqual(s.input_prefix, "F09276")
        self.assertEqual(s.input_suffix, "AVL")
        self.assertEqual((s.retry_times, s.update_hour), (120, 19))

    def test_transport_config_projects_profile(self):
        cfg = Settings.from_env({"AC_PROFILE": "zhixiao"}).transport_config(TRIGGER)
        self.assertEqual(cfg["PROFILE"], "zhixiao")
        self.assertIsInstance(cfg["PROMPT_REGISTRY"], PromptRegistry)
        self.assertTrue(callable(cfg["PROMPT_KEY"]))
        self.assertEqual(cfg["TYPE_IDS"], ["zx01"])


class ZhixiaoNamingTest(unittest.TestCase):
    def setUp(self):
        self.s = Settings.from_env({"AC_PROFILE": "zhixiao"})

    def test_day_based_filenames(self):
        self.assertEqual(self.s.inner_time_str(TRIGGER), "20251221000000")
        self.assertEqual(self.s.inner_time_str(datetime(2025, 12, 2)), "20251202000000")
        self.assertEqual(self.s.input_filename(TRIGGER), "F0927620251221000000.AVL")
        self.assertEqual(self.s.output_filename(TRIGGER), "WA031420251221000000.csv")
        self.assertTrue(self.s.remote_input_path(TRIGGER).endswith("/F0927620251221000000.AVL"))
        self.assertTrue(self.s.remote_output_path(TRIGGER).endswith("/WA031420251221000000.csv"))

    def test_effective_suffix(self):
        self.assertEqual(self.s.effective_suffix("input"), "AVL")
        self.assertEqual(self.s.effective_suffix("output"), "csv")

    def test_trigger_time(self):
        self.assertEqual(self.s.trigger_time(datetime(2025, 12, 21, 9, 30)),
                         datetime(2025, 12, 21, 19, 5, 0))


class ZhixiaoPromptTest(unittest.TestCase):
    def setUp(self):
        self.pkg = get_profile("zhixiao").prompt_registry.get("zx01")

    def test_static_registry_is_isolated(self):
        self.assertIsInstance(self.pkg, PromptPackage)
        self.assertEqual([k for k, _ in get_profile("zhixiao").prompt_registry.list_packages()],
                         ["zx01"])
        self.assertIsNone(get_profile("zhixiao").prompt_registry.get("1"))
        self.assertIsNone(get_profile("zhixiao").prompt_registry.get("sx01"))
        self.assertIsNone(get_profile("frontline").prompt_registry.get("zx01"))
        self.assertIsNone(get_profile("suixiao").prompt_registry.get("zx01"))

    def test_no_dynamic_short_module(self):
        self.assertNotIn("zx01", sys.modules)
        self.assertIn("ai_comment.profiles.zhixiao.contract", sys.modules)

    def test_sys_prompt_and_args(self):
        from ai_comment.profiles.zhixiao.text import ZX_SYS_PROMPT
        self.assertEqual(self.pkg.sys_prompt, ZX_SYS_PROMPT)
        self.assertIn("中国移动公司的管理人员", self.pkg.sys_prompt)
        # 准则措辞必须与真实 AVL 取值一致，不能写「高中低三档」「强外拓型人员」
        for value in ("高产能人员", "低产能人员", "强外拓型", "潜力型", "波动型", "边缘型"):
            with self.subTest(value=value):
                self.assertIn(value, self.pkg.sys_prompt)
        self.assertNotIn("分高中低三档", self.pkg.sys_prompt)
        self.assertEqual(set(self.pkg.prompt_args), {"cn_type", "wt_type"})

    def test_user_prompt_renders_capacity_and_portrait(self):
        rendered = self.pkg.get_user_prompt(ZxQaInput("c52xy01b", "高产能人员", "强外拓型"))
        self.assertIn("员工产能: 高产能人员", rendered)
        self.assertIn("员工画像: 强外拓型", rendered)
        self.assertIn("输出评语", rendered)


class ZhixiaoContractTest(unittest.TestCase):
    def _output(self):
        return ZxQaOutput(ZxQaInput("c52xy01b", "高产能人员", "强外拓型"))

    def test_input_rejects_extra_columns(self):
        """3 列契约固定：上游多给一列直接暴露。"""
        inp = ZxQaInput("c52xy01b", "高产能人员", "强外拓型")
        self.assertEqual((inp.employee_id, inp.cn_type, inp.wt_type),
                         ("c52xy01b", "高产能人员", "强外拓型"))
        self.assertFalse(hasattr(inp, "skill_tag"))
        with self.assertRaises(TypeError):
            ZxQaInput("c52xy01b", "高产能人员", "强外拓型", "-", "extra")

    def test_str_is_four_tab_columns(self):
        out = self._output()
        out.parse(FAKE_LLM_RESULT)
        parts = str(out).split("\t")
        self.assertEqual(len(parts), 4)
        self.assertEqual(parts[:3], ["c52xy01b", "高产能人员", "强外拓型"])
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

    def test_constructor_keeps_raw_values(self):
        """空值记号由 generate.py 读取层统一归一化，契约层不做第二次转换。"""
        inp = ZxQaInput("c52xy01b", "NULL", "\\N")
        self.assertEqual(inp.cn_type, "NULL")
        self.assertEqual(inp.wt_type, "\\N")


class ZhixiaoPipelineOfflineTest(unittest.TestCase):
    def _settings(self, root: Path) -> Settings:
        inbox, output = root / "inbox", root / "output"
        inbox.mkdir()
        output.mkdir()
        return Settings.from_env({
            "AC_PROFILE": "zhixiao",
            "AC_LOCAL_INPUT_DIR": str(inbox),
            "AC_LOCAL_OUTPUT_DIR": str(output),
        })

    def _run_spec2(self, settings):
        import ai_comment.pipeline.generate as analyzer
        with patch.object(analyzer, "async_llm_batch_queries", _fake_batch):
            asyncio.run(run_pipeline(settings, TRIGGER, spec=2))

    def test_full_chain_avl_to_wa0314(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp))
            (s.local_input_dir / s.input_filename(TRIGGER)).write_text(ZX_ROWS, encoding="utf-8")
            self._run_spec2(s)
            result = s.local_output_dir / s.output_filename(TRIGGER)
            self.assertTrue(result.exists())
            self.assertFalse(Path(str(result) + ".part").exists())
            with result.open(encoding="utf-8", newline="") as file:
                rows = [r for r in csv.reader(file, delimiter="\t") if r]
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0][:3], ["c52xy01b", "高产能人员", "强外拓型"])
            for row in rows:
                self.assertEqual(len(row), 4)
                self.assertEqual(row[3], FAKE_COMMENT)

    def test_null_markers_never_become_nan(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp))
            (s.local_input_dir / s.input_filename(TRIGGER)).write_text(
                "c52xy01b\tNULL\t\\N\n", encoding="utf-8")
            self._run_spec2(s)
            with (s.local_output_dir / s.output_filename(TRIGGER)).open(encoding="utf-8") as file:
                row = list(csv.reader(file, delimiter="\t"))[0]
            self.assertEqual(len(row), 4)
            self.assertEqual(row[1], "")
            self.assertEqual(row[2], "")
            self.assertNotIn("nan", row)

    def test_missing_input_fails_batch(self):
        from ai_comment.runtime.scheduler import BatchFailedError
        with tempfile.TemporaryDirectory() as tmp:
            s = self._settings(Path(tmp))
            with self.assertRaises(BatchFailedError):
                self._run_spec2(s)
            self.assertFalse((s.local_output_dir / (s.output_filename(TRIGGER) + ".part")).exists())


class ZhixiaoSampleContractTest(unittest.TestCase):
    """io_samples/zhixiao 真实形态样例（输入 3 列 / 输出 4 列）与全链路消费。"""

    ROOT = Path(__file__).resolve().parent.parent
    SAMPLE_IN = ROOT / "io_samples" / "zhixiao" / "F0927620261223000000.AVL"
    SAMPLE_OUT = ROOT / "io_samples" / "zhixiao" / "WA031420261223000000.csv"

    @staticmethod
    def _rows(path):
        with path.open(encoding="utf-8", newline="") as file:
            return [r for r in csv.reader(file, delimiter="\t") if r]

    def test_input_sample_shape(self):
        rows = self._rows(self.SAMPLE_IN)
        self.assertEqual(len(rows), 10)
        for row in rows:
            with self.subTest(employee=row[0]):
                self.assertEqual(len(row), 3)
                self.assertIn(row[1], {"高产能人员", "低产能人员"})
                self.assertIn(row[2], {"强外拓型", "潜力型", "波动型", "边缘型"})

    def test_output_sample_is_row_wise_counterpart(self):
        ins, outs = self._rows(self.SAMPLE_IN), self._rows(self.SAMPLE_OUT)
        self.assertEqual(len(outs), len(ins))
        for i, (src, dst) in enumerate(zip(ins, outs)):
            with self.subTest(row=i):
                self.assertEqual(len(dst), 4)
                self.assertEqual(dst[:3], src)
                self.assertTrue(dst[3])
                self.assertNotIn("\t", dst[3])

    def test_sample_runs_through_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox, output = root / "inbox", root / "output"
            inbox.mkdir()
            output.mkdir()
            s = Settings.from_env({
                "AC_PROFILE": "zhixiao",
                "AC_LOCAL_INPUT_DIR": str(inbox),
                "AC_LOCAL_OUTPUT_DIR": str(output),
            })
            (inbox / s.input_filename(SAMPLE_TRIGGER)).write_bytes(self.SAMPLE_IN.read_bytes())
            import ai_comment.pipeline.generate as analyzer
            with patch.object(analyzer, "async_llm_batch_queries", _fake_batch):
                asyncio.run(run_pipeline(s, SAMPLE_TRIGGER, spec=2))
            result = output / s.output_filename(SAMPLE_TRIGGER)
            self.assertTrue(result.exists())
            self.assertFalse(Path(str(result) + ".part").exists())
            rows = self._rows(result)
            self.assertEqual(len(rows), 10)
            for src, dst in zip(self._rows(self.SAMPLE_IN), rows):
                with self.subTest(employee=src[0]):
                    self.assertEqual(len(dst), 4)
                    self.assertEqual(dst[:3], src)
                    self.assertEqual(dst[3], FAKE_COMMENT)


class ZhixiaoRetentionTest(unittest.TestCase):
    def test_avl_and_csv_products_are_cleaned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox, output = root / "inbox", root / "output"
            inbox.mkdir()
            output.mkdir()
            s = replace(Settings.from_env({"AC_PROFILE": "zhixiao"}),
                        local_input_dir=inbox, local_output_dir=output,
                        retention_days=30, retention_dry_run=False)
            (inbox / "F0927620200101000000.AVL").write_text("old", encoding="utf-8")
            (output / "WA031420200101000000.csv").write_text("old", encoding="utf-8")
            (inbox / "F0921920200101000000.csv").write_text("other line", encoding="utf-8")
            (inbox / "F0927620251221000000.AVL").write_text("fresh", encoding="utf-8")
            result = cleanup(s, now=datetime(2025, 12, 23), tmp_max_age_seconds=0)
            self.assertEqual(len(result["removed"]), 2)
            self.assertFalse((inbox / "F0927620200101000000.AVL").exists())
            self.assertFalse((output / "WA031420200101000000.csv").exists())
            self.assertTrue((inbox / "F0921920200101000000.csv").exists())
            self.assertTrue((inbox / "F0927620251221000000.AVL").exists())


class ZhixiaoCliTest(unittest.TestCase):
    def test_profile_arg_and_check(self):
        args = parse_args(["--check", "--profile", "zhixiao", "--no-env-file"])
        self.assertEqual(args.profile, "zhixiao")
        with patch.dict(os.environ, {}, clear=False):
            self.assertEqual(cli.main(["--check", "--no-env-file", "--profile", "zhixiao"]), 0)

    def test_unknown_profile_returns_2(self):
        with patch.dict(os.environ, {}, clear=False):
            self.assertEqual(cli.main(["--check", "--no-env-file", "--profile", "bogus"]), 2)

    def test_env_profile_is_honoured(self):
        with patch.dict(os.environ, {"AC_PROFILE": "zhixiao"}, clear=False):
            self.assertEqual(Settings.from_env().input_prefix, "F09276")
            self.assertEqual(cli.main(["--check", "--no-env-file"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
