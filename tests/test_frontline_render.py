"""契约工具与三段式评语渲染（离线）。"""

from __future__ import annotations

import json
import unittest

from ai_comment.profiles.frontline.columns import OUTPUT_FIELDS, parse_comment
from ai_comment.contract.normalize import normalize_null
from ai_comment.profiles.frontline.render import QaOutputBase
from ai_comment.profiles.frontline.prompts import QaInput

ROW = [
    "2015-12-20", "17", "聊城", "9", "聊城东阿", "SQ.LQ.09.01.01",
    "东阿-府前街营业厅", "q9110005",
    "0.0000", "230/2531", "0.0000", "121/2531", "0.0000", "267/2531",
    "0.0000", "52/2531", "0.0000", "140/2531", "\\N", "1",
]


class ContractToolsTest(unittest.TestCase):
    def test_null_normalization(self):
        self.assertEqual(normalize_null("\\N"), "")
        self.assertEqual(normalize_null("NULL"), "")
        self.assertEqual(normalize_null("null"), "")
        self.assertEqual(normalize_null("聊城"), "聊城")

    def test_parse_comment(self):
        self.assertEqual(parse_comment('{"a": 1}'), {"a": 1})
        self.assertEqual(parse_comment("not-json"), {})
        self.assertEqual(parse_comment("[1,2]"), {})

    def test_output_renders_in_single_contract_order(self):
        self.assertEqual(len(OUTPUT_FIELDS), 20)
        out = QaOutputBase(QaInput(*ROW))
        for i, name in enumerate(OUTPUT_FIELDS):
            setattr(out, name, f"v{i}")
        self.assertEqual(str(out).split("\t"), [f"v{i}" for i in range(20)])

    def test_three_sections_are_always_emitted(self):
        out = QaOutputBase(QaInput(*ROW))
        out.parse("能力定位：甲\n关键数据参照：乙\n针对性训练建议：丙")
        data = json.loads(out.comment)
        self.assertEqual((data["title1"], data["title2"], data["title3"]),
                         ("能力定位", "关键数据", "训练建议"))
        self.assertEqual((data["content1"], data["content2"], data["content3"]),
                         ("甲", "乙", "丙"))

    def test_empty_result_is_still_contract_valid(self):
        out = QaOutputBase(QaInput(*ROW))
        out.parse("")
        self.assertEqual(set(json.loads(out.comment)),
                         {"title1", "content1", "title2", "content2", "title3", "content3"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
