"""公共契约层：三条业务线共用的空值归一化与模型评语解析口径。

各业务线的列数、列名、提示词与输出渲染位于 ``ai_comment/profiles/<name>/``，
平台层不持有任何业务线专属的数据契约。
"""

from .comment_payload import extract_comment_payload
from .normalize import NULL_TOKENS, normalize_null

__all__ = ["NULL_TOKENS", "normalize_null", "extract_comment_payload"]
