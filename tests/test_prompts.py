"""提示词包注册、评级纯函数、三段式评语解析（离线）。"""

from __future__ import annotations

import json
import unittest

from ai_comment import prompts
from ai_comment.prompts.ai01.prompt import QaInput, QaOutput
from ai_comment.prompts.base_template.base_op import PromptObjectGen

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
        self.assertIsInstance(packages["1"], PromptObjectGen)
        self.assertIs(packages["2"], packages["3"])   # ai02 同时负责 2/3
        self.assertIsNone(prompts.prompt_registry.get("999"))

    def test_prompt_object_exposes_contract(self):
        obj = prompts.prompt_registry.get("1")
        self.assertEqual(obj.type_ids, ["1"])
        self.assertIn("绩效教练", obj.sys_prompt)
        self.assertEqual(set(obj.prompt_args), {"ranking_aggregation", "pre_comment"})
        rendered = obj.get_user_prompt(QaInput(*ROW))
        self.assertIn("前 9.1%", rendered)
        self.assertIn("销售能力卓越", rendered)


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
        inp = QaInput(*row)
        self.assertIn("前 100.0%", inp.ranking_aggregation)  # 解析失败按兜底值


class OutputParseTest(unittest.TestCase):
    def test_three_sections_become_json(self):
        out = QaOutput(QaInput(*ROW))
        out.parse(LLM_RESULT, json_mode=False)
        data = json.loads(out.comment)
        self.assertEqual(data["title1"], "能力定位")
        self.assertIn("销售主力", data["content1"])
        self.assertIn("前8%", data["content2"])
        self.assertIn("外拓实战", data["content3"])

    def test_str_is_twenty_tab_columns(self):
        out = QaOutput(QaInput(*ROW))
        out.parse(LLM_RESULT, json_mode=False)
        parts = str(out).split("\t")
        self.assertEqual(len(parts), 20)
        self.assertEqual(parts[0], ROW[0])
        self.assertEqual(parts[19], "1")
        self.assertEqual(json.loads(parts[18])["title1"], "能力定位")

    def test_empty_llm_result_still_writes_valid_json(self):
        out = QaOutput(QaInput(*ROW))
        out.parse("", json_mode=False)
        data = json.loads(out.comment)
        self.assertEqual(data["content1"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
