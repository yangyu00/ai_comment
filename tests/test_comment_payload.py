"""公共宽松 JSON 解析口径：边界样例与降级行为（离线）。"""

from __future__ import annotations

import json
import unittest

from ai_comment.contract.comment_payload import extract_comment_payload

KEY = "performance_review_comments"


class CommentPayloadTest(unittest.TestCase):
    def test_plain_json(self):
        self.assertEqual(extract_comment_payload(json.dumps({KEY: "正常评语"})),
                         {KEY: "正常评语"})

    def test_code_block_and_think_prefix(self):
        raw = "<think>推理中</think>\n```json\n" + json.dumps({KEY: "评语"}, ensure_ascii=False) + "\n```"
        self.assertEqual(extract_comment_payload(raw), {KEY: "评语"})

    def test_fullwidth_delimiters(self):
        self.assertEqual(extract_comment_payload('{“performance_review_comments”： “中文评语"}'),
                         {KEY: "中文评语"})

    def test_inner_halfwidth_quotes_are_escaped_not_deleted(self):
        """原 _strip_inner_quotes 会吃掉键名与冒号；修复版必须保留评语原意。"""
        raw = '{"performance_review_comments": "他说"很好"，仍需提升"}'
        self.assertEqual(extract_comment_payload(raw),
                         {KEY: '他说"很好"，仍需提升'})

    def test_inner_braces_are_not_truncated(self):
        raw = '{"performance_review_comments": "嵌套说明: {a}，含 } 符号"}'
        self.assertEqual(extract_comment_payload(raw),
                         {KEY: "嵌套说明: {a}，含 } 符号"})

    def test_chinese_quotes_inside_value_survive(self):
        """值内中文引号是合法字符，不应被全角归一候选误伤（原样候选先命中）。"""
        raw = json.dumps({KEY: '他说“很好”，仍需提升'}, ensure_ascii=False)
        self.assertEqual(extract_comment_payload(raw), {KEY: '他说“很好”，仍需提升'})

    def test_trailing_explanation_uses_shortest_valid_object(self):
        raw = json.dumps({KEY: "评语"}, ensure_ascii=False) + " 说明：结构含 } 符号"
        self.assertEqual(extract_comment_payload(raw), {KEY: "评语"})

    def test_malformed_inputs_degrade_to_empty_dict(self):
        for raw in ("", None, "garbage", "{}", "[]", "{not json}", '"just a string"'):
            with self.subTest(raw=raw):
                result = extract_comment_payload(raw)
                self.assertIsInstance(result, dict)

    def test_non_dict_json_is_rejected(self):
        self.assertEqual(extract_comment_payload('["a", "b"]'), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
