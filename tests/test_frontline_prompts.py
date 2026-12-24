"""提示词静态注册、阈值表驱动评级、三段式评语解析（离线）。"""

from __future__ import annotations

import json
import unittest

from ai_comment.profiles import get_profile
from ai_comment.profiles.frontline.prompts import AI01_RULES, QaInput
from ai_comment.profiles.frontline.prompts import AI02_RULES
from ai_comment.prompts.base import PromptPackage

prompt_registry = get_profile("frontline").prompt_registry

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
        packages = dict(prompt_registry.list_packages())
        self.assertEqual(set(packages), {"1", "2", "3"})
        self.assertIsInstance(packages["1"], PromptPackage)
        self.assertIs(packages["2"], packages["3"])   # ai02 同时负责 2/3
        self.assertIsNone(prompt_registry.get("999"))

    def test_no_dynamic_module_duplication(self):
        """生产注册的类就是静态导入的类，且没有按路径 exec 出的短名模块。"""
        import sys
        from ai_comment.profiles.frontline import prompts as static_module
        obj = prompt_registry.get("1")
        self.assertIs(obj.QaInput, static_module.QaInput)
        self.assertNotIn("ai01", sys.modules)
        self.assertIn("ai_comment.profiles.frontline.prompts", sys.modules)

    def test_prompt_object_exposes_contract(self):
        obj = prompt_registry.get("1")
        self.assertEqual(obj.type_ids, ("1",))
        self.assertIn("绩效教练", obj.sys_prompt)
        self.assertEqual(set(obj.prompt_args), {"ranking_aggregation", "pre_comment"})
        rendered = obj.get_user_prompt(QaInput(*ROW))
        self.assertIn("前 9.1%", rendered)
        self.assertIn("销售能力卓越", rendered)

    def test_sys_prompt_is_rendered_from_rules(self):
        from ai_comment.profiles.frontline.text import render_sys_prompt
        self.assertEqual(prompt_registry.get("1").sys_prompt,
                         render_sys_prompt(AI01_RULES))
        self.assertEqual(prompt_registry.get("2").sys_prompt,
                         render_sys_prompt(AI02_RULES))
        self.assertIn("一般：排名50%-90%", prompt_registry.get("1").sys_prompt)
        self.assertIn("一般：排名50%-80%", prompt_registry.get("2").sys_prompt)


class PromptTextFrozenTest(unittest.TestCase):
    """提示词文案哈希锁定的验收基线：BASELINE 固定 sys_prompt 与用户提示词模板的 SHA-256。

    任何措辞/角色名词改动都会让本测试失败。服务能力三档与评级示例已改为由
    RatingRules.service_breaks 渲染，故哈希基线随规则同源化一并更新（0.8.0）。
    """

    BASELINE = {
        "ai01_sys": "7200998c967f9bb71522da7e85c3433eec098b0d2f70ba15d3e16f73ff506d6f",
        "ai02_sys": "a68958770e076e2151505c25b32a9a82563631450a195496d97a169aee314936",
        "user_template": "72ca84c8f89f609329f60a0e9d2c16b81e87d43de7a8efac2f5ffcb31cdead28",
    }

    @staticmethod
    def _sha(text: str) -> str:
        import hashlib
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def test_sys_prompts_match_baseline(self):
        self.assertEqual(self._sha(prompt_registry.get("1").sys_prompt),
                         self.BASELINE["ai01_sys"])
        self.assertEqual(self._sha(prompt_registry.get("2").sys_prompt),
                         self.BASELINE["ai02_sys"])

    def test_service_rating_comes_from_rules(self):
        """评级代码、系统提示词、示例措辞三方同源，不再有冻结的服务档位文案。"""
        for type_id, rules in (("1", AI01_RULES), ("2", AI02_RULES)):
            with self.subTest(type_id=type_id):
                text = prompt_registry.get(type_id).sys_prompt
                for _, phrase in rules.service_breaks:
                    self.assertIn(phrase, text)
                self.assertIn("服务" + rules.service_breaks[1][1], text)
        # 两套规则的中档措辞不同，系统提示词必须随规则分叉
        self.assertNotEqual(AI01_RULES.service_breaks, AI02_RULES.service_breaks)
        self.assertIn(AI01_RULES.service_breaks[1][1],
                      prompt_registry.get("1").sys_prompt)
        self.assertNotIn(AI01_RULES.service_breaks[1][1],
                         prompt_registry.get("2").sys_prompt)

    def test_role_wording_is_unchanged(self):
        for type_id in ("1", "2", "3"):
            text = prompt_registry.get(type_id).sys_prompt
            with self.subTest(type_id=type_id):
                self.assertEqual(text.count("营业员"), 3)
                self.assertNotIn("店总", text)
                self.assertIn("基于提供的营业员三维能力数据", text)

    def test_user_prompt_template_unchanged(self):
        for type_id in ("1", "2"):
            with self.subTest(type_id=type_id):
                self.assertEqual(self._sha(
                    prompt_registry.get(type_id).user_prompt_template.template),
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
        return prompt_registry.get("1").QaOutput(QaInput(*ROW))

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
