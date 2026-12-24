"""公共契约层：只保留三条业务线共用的空值归一化口径。

各业务线的列数、列名、提示词与评语解析位于 ``ai_comment/profiles/<name>/``，
平台层不持有任何业务线专属的数据契约。
"""

from .normalize import NULL_TOKENS, normalize_null

__all__ = ["NULL_TOKENS", "normalize_null"]
