"""数据契约 / io_samples 样例 / 常量一致性（离线）。"""

from __future__ import annotations

import csv
import unittest
from pathlib import Path

from ai_comment.config.settings import Settings
from ai_comment.contract.normalize import normalize_null
from ai_comment.profiles.frontline.columns import (
    INPUT_COLUMNS, OUTPUT_COLUMNS, OUTPUT_FIELDS, parse_comment,
)
from ai_comment.profiles.frontline.render import QaOutputBase
from ai_comment.profiles.frontline.prompts import QaInput

ROOT = Path(__file__).resolve().parent.parent
INPUT_SAMPLE = ROOT / "io_samples" / "frontline" / "F0921920251221000000.csv"
OUTPUT_SAMPLE = ROOT / "io_samples" / "frontline" / "WA028520251221000000.csv"


def read_tsv(path: Path):
    with path.open("r", encoding="utf-8", newline="") as file:
        return [row for row in csv.reader(file, delimiter="\t") if row]


class ContractTest(unittest.TestCase):
    def test_input_twenty_columns_no_header(self):
        rows = read_tsv(INPUT_SAMPLE)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0]), 20)
        self.assertEqual(len(INPUT_COLUMNS), 20)
        self.assertNotEqual(rows[0][0], "数据日期")
        self.assertEqual(normalize_null(rows[0][18]), "")   # \N 归一化
        self.assertEqual(rows[0][19], "1")

    def test_output_twenty_columns_and_transparent_fields(self):
        src = read_tsv(INPUT_SAMPLE)[0]
        out = read_tsv(OUTPUT_SAMPLE)[0]
        self.assertEqual(len(out), 20)
        self.assertEqual(len(OUTPUT_COLUMNS), 20)
        self.assertEqual(INPUT_COLUMNS, OUTPUT_COLUMNS)
        for idx in list(range(18)) + [19]:
            self.assertEqual(out[idx], src[idx])

    def test_comment_column_is_three_section_json(self):
        out = read_tsv(OUTPUT_SAMPLE)[0]
        data = parse_comment(out[18])
        self.assertEqual(data["title1"], "能力定位")
        self.assertEqual(data["title2"], "关键数据")
        self.assertEqual(data["title3"], "训练建议")
        for key in ("content1", "content2", "content3"):
            self.assertTrue(data[key])
        self.assertEqual(parse_comment("not-json"), {})

    def test_output_fields_match_qa_output_base(self):
        self.assertEqual(len(OUTPUT_FIELDS), 20)
        row = read_tsv(INPUT_SAMPLE)[0]
        out = QaOutputBase(QaInput(*row))
        rendered = str(out).split("\t")
        self.assertEqual(len(rendered), len(OUTPUT_FIELDS))
        self.assertEqual(rendered[0], row[0])
        self.assertEqual(rendered[19], row[19])
        for i, field in enumerate(OUTPUT_FIELDS):
            setattr(out, field, f"v{i}")
        self.assertEqual(str(out).split("\t"), [f"v{i}" for i in range(20)])

    def test_settings_filename_contract(self):
        from datetime import datetime
        s = Settings.default()
        dt = datetime(2025, 12, 21)
        self.assertEqual(s.input_filename(dt), INPUT_SAMPLE.name)
        self.assertEqual(s.output_filename(dt), OUTPUT_SAMPLE.name)

    def test_null_tokens_are_normalized_consistently(self):
        for token in ("\\N", "NULL", "null"):
            with self.subTest(token=token):
                self.assertEqual(normalize_null(token), "")
        self.assertEqual(normalize_null(""), "")
        self.assertEqual(normalize_null("聊城"), "聊城")


if __name__ == "__main__":
    unittest.main(verbosity=2)
