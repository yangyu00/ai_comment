"""数据契约层：20 列定长 TSV 与三段式评语渲染。"""

from .columns import INPUT_COLUMNS, OUTPUT_COLUMNS, OUTPUT_FIELDS, normalize_null, parse_comment
from .render import QaOutputBase

__all__ = [
    "INPUT_COLUMNS", "OUTPUT_COLUMNS", "OUTPUT_FIELDS",
    "normalize_null", "parse_comment", "QaOutputBase",
]
