"""提示词静态注册、阈值表驱动评级、三段式评语解析（离线）。"""

from __future__ import annotations

import json
import unittest

from ai_comment import prompts
from ai_comment.prompts.ai01.prompt import AI01_RULES, QaInput
from ai_comment.prompts.ai02.prompt import AI02_RULES
from ai_comment.prompts.base import PromptPackage

ROW = [
    "2015-12-20", "17", "聊城", "9", "聊城东阿", "SQ.LQ.09.01.01",
    "东阿-府前街营业厅", "q9110005",
    "0.0000", "230/2531", "0.0000", "121/2531", "0.0000", "267/2531",
    "0.0000", "52/2531", "0.0000", "140/2531", "\\N", "1",
]

LLM_RESULT = (
    "能力定位：销售主力，但增长模式依赖固有客流。\n"
    "关键数据参照：销售排名前8%（卓越），外拓65%（一般）。\n"
    "针对性训练建议：强制参与外拓实战，目标提升至前50%。"
)


class PromptRegistryTest(unittest.TestCase):
    def test_registry_covers_all_type_ids(self):
        packages = dict(prompts.prompt_registry.list_packages())
        self.assertEqual(set(packages), {"1", "2", "3"})
        self.assertIsInstance(packages["1"], PromptPackage)
        self.assertIs(packages["2"], packages["3"])   # ai02 同时负责 2/3
        self.assertIsNone(prompts.prompt_registry.get("999"))

    def test_no_dynamic_module_duplication(self):
        """生产注册的类就是静态导入的类，且没有按路径 exec 出的短名模块。"""
        import sys
        from ai_comment.prompts.ai01 import prompt as static_module
        obj = prompts.prompt_registry.get("1")
        self.assertIs(obj.QaInput, static_module.QaInput)
        self.assertNotIn("ai01", sys.modules)
        self.assertIn("ai_comment.prompts.ai01.prompt", sys.modules)

    def test_prompt_object_exposes_contract(self):
        obj = prompts.prompt_registry.get("1")
        self.assertEqual(obj.type_ids, ("1",))
        self.assertIn("绩效教练", obj.sys_prompt)
        self.assertEqual(set(obj.prompt_args), {"ranking_aggregation", "pre_comment"})
        rendered = obj.get_user_prompt(QaInput(*ROW))
        self.assertIn("前 9.1%", rendered)
        self.assertIn("销售能力卓越", rendered)

    def test_sys_prompt_is_rendered_from_rules(self):
        from ai_comment.prompts.text import render_sys_prompt
        self.assertEqual(prompts.prompt_registry.get("1").sys_prompt,
                         render_sys_prompt(AI01_RULES))
        self.assertEqual(prompts.prompt_registry.get("2").sys_prompt,
                         render_sys_prompt(AI02_RULES))
        self.assertIn("一般：排名50%-90%", prompts.prompt_registry.get("1").sys_prompt)
        self.assertIn("一般：排名50%-80%", prompts.prompt_registry.get("2").sys_prompt)


class PromptTextFrozenTest(unittest.TestCase):
    """提示词文案一字不动：与 0.3.0 两份 sys_prompt 逐字节一致。

    哈希取自 0.3.0 的 ai01/prompt.py、ai02/prompt.py 与 user_prompt_template，
    任何措辞/角色名词改动都会让本测试失败。
    """

    BASELINE = {
        "ai01_sys": "72aaf6438d00455385ffd0080d92e404852f853d9bd4b734b3b39c29896ff11e",
        "ai02_sys": "244fd94808252d7e11a0d735b6c173c796d2818c14dbbeaa50fe2edde92c1d1c",
        "user_template": "72ca84c8f89f609329f60a0e9d2c16b81e87d43de7a8efac2f5ffcb31cdead28",
    }

    @staticmethod
    def _sha(text: str) -> str:
        import hashlib
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def test_sys_prompts_match_0_3_0_byte_for_byte(self):
        self.assertEqual(self._sha(prompts.prompt_registry.get("1").sys_prompt),
                         self.BASELINE["ai01_sys"])
        self.assertEqual(self._sha(prompts.prompt_registry.get("2").sys_prompt),
                         self.BASELINE["ai02_sys"])

    def test_role_wording_is_unchanged(self):
        for type_id in ("1", "2", "3"):
            text = prompts.prompt_registry.get(type_id).sys_prompt
            with self.subTest(type_id=type_id):
                self.assertEqual(text.count("营业员"), 3)
                self.assertNotIn("店总", text)
                self.assertIn("基于提供的营业员三维能力数据", text)

    def test_user_prompt_template_unchanged(self):
        for type_id in ("1", "2"):
            with self.subTest(type_id=type_id):
                self.assertEqual(self._sha(
                    prompts.prompt_registry.get(type_id).user_prompt_template.template),
                    self.BASELINE["user_template"])

    def test_rules_carry_no_wording(self):
        from dataclasses import fields
        self.assertNotIn("role_noun", {f.name for f in fields(AI01_RULES)})


class RatingTest(unittest.TestCase):
    def test_ranking_and_pre_comment(self):
        inp = QaInput(*ROW)
        ranking = json.loads(inp.ranking_aggregation)
        self.assertEqual(ranking["sales_rank"], "前 9.1%")
        self.assertEqual(ranking["invitation_rank"], "前 2.1%")
        self.assertIn("销售能力卓越", inp.pre_comment)

    def test_malformed_ranking_falls_back(self):
        row = list(ROW)
        row[9] = "bad"
        self.assertIn("前 100.0%", QaInput(*row).ranking_aggregation)

    def test_threshold_tables_only_hold_differences(self):
        self.assertNotEqual(AI01_RULES.sales_breaks, AI02_RULES.sales_breaks)
        self.assertNotEqual(AI01_RULES.tc_breaks, AI02_RULES.tc_breaks)
        self.assertEqual(AI01_RULES.tc_high, 0.3)
        self.assertEqual(AI01_RULES.tc_low, 0.7)
        self.assertEqual(AI02_RULES.tc_low, 0.8)


class OutputParseTest(unittest.TestCase):
    def _output(self):
        return prompts.prompt_registry.get("1").QaOutput(QaInput(*ROW))

    def test_three_sections_become_json(self):
        out = self._output()
        out.parse(LLM_RESULT)
        data = json.loads(out.comment)
        self.assertEqual(data["title1"], "能力定位")
        self.assertIn("销售主力", data["content1"])
        self.assertIn("前8%", data["content2"])
        self.assertIn("外拓实战", data["content3"])

    def test_str_is_twenty_tab_columns(self):
        out = self._output()
        out.parse(LLM_RESULT)
        parts = str(out).split("\t")
        self.assertEqual(len(parts), 20)
        self.assertEqual(parts[0], ROW[0])
        self.assertEqual(parts[19], "1")
        self.assertEqual(json.loads(parts[18])["title1"], "能力定位")

    def test_empty_llm_result_still_writes_valid_json(self):
        out = self._output()
        out.parse("")
        self.assertEqual(json.loads(out.comment)["content1"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
