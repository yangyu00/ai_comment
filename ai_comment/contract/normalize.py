"""公共契约工具：空值记号归一化（三条业务线共用）。

各业务线的数据契约（列数、列名、提示词、评语解析）放在
``profiles/<name>/``，本模块只保留跨业务线一致的空值口径。
"""

from __future__ import annotations

NULL_TOKENS: tuple = ("\\N", "NULL", "null")


def normalize_null(value: str) -> str:
    """空值记号归一化为 ""；其余原样返回。生产读取层对每一列调用本函数。"""
    if value is None or value in NULL_TOKENS:
        return ""
    return value
