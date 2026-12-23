"""离线全链路：注入假模型客户端，跑通 输入 → 评语 → WA0285 明细。"""

from __future__ import annotations

import csv
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from ai_comment.cli import run_pipeline
from ai_comment.settings import Settings

ROOT = Path(__file__).resolve().parent.parent
INPUT_SAMPLE = ROOT / "io_samples" / "F0921920251221000000.csv"

FAKE_LLM_RESULT = (
    "能力定位：销售主力，但增长模式依赖固有客流。\n"
    "关键数据参照：销售排名前9.1%（卓越），外拓前4.8%（突出）。\n"
    "针对性训练建议：强化触点转化话术，目标提升至前10%。"
)


async def _fake_batch(model_api, sys_contents, user_contents):
    assert len(sys_contents) == len(user_contents) == 1
    return [FAKE_LLM_RESULT for _ in sys_contents]


class PipelineOfflineTest(unittest.TestCase):
    def test_spec2_generates_detail_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox = root / "inbox"
            output = root / "output"
            inbox.mkdir()
            output.mkdir()
            (inbox / INPUT_SAMPLE.name).write_bytes(INPUT_SAMPLE.read_bytes())
            settings = Settings(local_input_dir=inbox, local_output_dir=output)
            trigger = datetime(2025, 12, 21)

            import asyncio
            import ai_comment.tasks.ai_comment as analyzer
            with patch.object(analyzer, "async_llm_batch_queries", _fake_batch):
                asyncio.run(run_pipeline(settings, trigger, spec=2))

            result_path = output / "WA028520251221000000.csv"
            self.assertTrue(result_path.exists())
            with result_path.open("r", encoding="utf-8", newline="") as file:
                rows = [r for r in csv.reader(file, delimiter="\t") if r]
            self.assertEqual(len(rows), 1)
            self.assertEqual(len(rows[0]), 20)
            self.assertEqual(rows[0][19], "1")
            data = json.loads(rows[0][18])
            self.assertEqual(data["title1"], "能力定位")
            self.assertIn("销售主力", data["content1"])
            self.assertEqual(data["title3"], "训练建议")


if __name__ == "__main__":
    unittest.main(verbosity=2)
