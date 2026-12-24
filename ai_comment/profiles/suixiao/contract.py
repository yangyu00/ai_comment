"""随销月度评语的数据契约（无表头 TSV，4 列）。

* 输入 4 列：工号 / 职级 / 星级 / 产能标签；
* ``skill_tag`` 由星级与产能标签拼出，喂给用户提示词；
* 输出 4 列：工号 / 星级 / 产能 / 评语（下游按位置解析，顺序不可调整）；
* 评语列是模型返回的 ``performance_review_comments`` 纯文本，不是三段式 JSON。

输出行的解析与渲染复用平台 ``contract/text_comment_output.py``；本文件只声明
输入绑定、``skill_tag`` 拼装与输出列顺序。输入列的空值归一化只在
``generate.py`` 读取层做一次。
"""

from __future__ import annotations

from ai_comment.contract.text_comment_output import COMMENT_KEY, TextCommentOutput

# 输入列位置（与 SxQaInput 的构造参数顺序一致）
SX_INPUT_FIELDS: tuple = ("employee_id", "grade", "star", "prod_capacity")
# 输出列顺序的唯一事实源：SxQaOutput.output_fields / __str__ 直接遍历本常量
SX_OUTPUT_FIELDS: tuple = ("employee_id", "star", "prod_capacity", "comment")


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


class SxQaOutput(TextCommentOutput):
    """输出行：透传工号 / 星级 / 产能，只替换评语列。"""

    passthrough_fields = ("employee_id", "star", "prod_capacity")
    output_fields = SX_OUTPUT_FIELDS
