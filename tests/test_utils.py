"""文本 / JSON 容错工具与调度器纯函数（离线）。"""

from __future__ import annotations

import unittest

from ai_comment.tools.utils import (
    de_think, extract_useful_info, json_output_format, load_json,
)


class JsonUtilsTest(unittest.TestCase):
    def test_de_think(self):
        self.assertEqual(de_think("<think>推理过程</think>正文"), "正文")

    def test_load_json_variants(self):
        self.assertEqual(load_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(load_json('前缀 {"a": "b"} 后缀'), {"a": "b"})
        self.assertEqual(load_json('{"a": “b”， “c”: 2}'.replace('，', ',')), {"a": "b", "c": 2})

    def test_json_output_format_ignores_think_block(self):
        self.assertEqual(json_output_format('<think>xxx</think>{"k": "v"}'), {"k": "v"})
        self.assertEqual(json_output_format("完全没有 JSON"), "")

    def test_extract_useful_info_renames_and_defaults(self):
        result = extract_useful_info(["a", {"b": "B"}, "missing"], {"a": 1, "b": 2})
        self.assertEqual(result, {"a": 1, "B": 2, "missing": ""})


if __name__ == "__main__":
    unittest.main(verbosity=2)
