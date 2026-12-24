"""单段纯文本评语输出行的公共实现。

suixiao / zhixiao 的评语列都是 ``performance_review_comments`` 纯文本（不是
frontline 的三段式 JSON），解析、空值判定与逐列渲染逻辑完全相同，收敛到本模块；
业务线契约只声明「透传哪些字段」与「输出列顺序」。

宽松 JSON 解析复用 ``contract/comment_payload.py``；解析失败降级为空串而不是
抛异常，保证写出结构完整的行，空评语比例超标由流水线统一判失败。
"""

from __future__ import annotations

from .comment_payload import extract_comment_payload

COMMENT_KEY = "performance_review_comments"


class TextCommentOutput:
    """输出行：按 passthrough_fields 透传输入字段，只替换评语列。"""

    passthrough_fields: tuple = ()
    output_fields: tuple = ()

    def __init__(self, qa_input):
        for name in self.passthrough_fields:
            setattr(self, name, getattr(qa_input, name, ""))
        self.comment = ""
        self._has_content = False

    def parse(self, llm_result: str) -> None:
        payload = extract_comment_payload(llm_result)
        value = payload.get(COMMENT_KEY, "") if isinstance(payload, dict) else ""
        self.comment = "" if value is None else str(value)
        self._has_content = bool(self.comment.strip())

    def is_empty(self) -> bool:
        """评语是否为空（供流水线统计降级率）。"""
        return not self._has_content

    def __str__(self):
        return "\t".join(str(getattr(self, name, "")) for name in self.output_fields)
