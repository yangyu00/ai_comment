"""随销月度评语的数据契约（无表头 TSV，4 列）。

* 输入 4 列：工号 / 职级 / 星级 / 产能标签；
* ``skill_tag`` 由星级与产能标签拼出，喂给用户提示词；
* 输出 4 列：工号 / 星级 / 产能 / 评语（下游按位置解析，顺序不可调整）；
* 评语列是模型返回的 ``performance_review_comments`` 纯文本，不是三段式 JSON。

宽松解析口径统一由平台 ``ai_comment/contract/comment_payload.py`` 提供；
解析失败降级为空串而不是抛异常，保证批次能写出结构完整的行，空评语比例
超标则由流水线判失败。输入列的空值归一化只在 ``generate.py`` 读取层做一次。
"""

from __future__ import annotations

from ai_comment.contract.comment_payload import extract_comment_payload

# 输入列位置（与 SxQaInput 的构造参数顺序一致）
SX_INPUT_FIELDS: tuple = ("employee_id", "grade", "star", "prod_capacity")
# 输出列顺序的唯一事实源：SxQaOutput.__str__ 直接遍历本常量
SX_OUTPUT_FIELDS: tuple = ("employee_id", "star", "prod_capacity", "comment")

COMMENT_KEY = "performance_review_comments"


class SxQaInput:
    """输入行：绑定 4 列并生成用户提示词需要的员工能力标签。"""

    def __init__(self, employee_id, grade, star, prod_capacity):
        self.employee_id = employee_id
        self.grade = grade
        self.star = star
        self.prod_capacity = prod_capacity
        self.skill_tag = (
            f"营装维服评价星级: {self.star}; "
            f"劳效: {self.prod_capacity[:2]}型; 销售能力: {self.prod_capacity[2:]}"
        )


class SxQaOutput:
    """输出行：透传工号 / 星级 / 产能，只替换评语列。"""

    def __init__(self, qa_input: SxQaInput):
        for name in ("employee_id", "star", "prod_capacity"):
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
        return "\t".join(str(getattr(self, name, "")) for name in SX_OUTPUT_FIELDS)
