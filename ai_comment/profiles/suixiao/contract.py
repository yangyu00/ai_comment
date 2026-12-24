"""随销月度评语的数据契约（无表头 TSV，4 列）。

自 ai_comment_suixiao 的 ``prompts/base_template/base_qa_io.py`` 与
``prompts/sx01/prompt.py`` 迁入，行为对齐：

* 输入 4 列：工号 / 职级 / 星级 / 产能标签；
* ``skill_tag`` 由星级与产能标签拼出，喂给用户提示词；
* 输出 4 列：工号 / 星级 / 产能 / 评语（下游按位置解析，顺序不可调整）；
* 评语列是模型返回的 ``performance_review_comments`` 纯文本，不是三段式 JSON。

模型结果的宽松解析沿用 ``tools/utils.py::json_output_format`` 的口径
（剥思考段、剥 ```json 代码块、中文引号归一、值内多余引号清洗），
解析失败降级为空串而不是抛异常，保证批次能写出结构完整的行。
"""

from __future__ import annotations

import json
import re

from ai_comment.contract.normalize import normalize_null

# 输入列位置（与 SxQaInput 的构造参数顺序一致）
SX_INPUT_FIELDS: tuple = ("employee_id", "grade", "star", "prod_capacity")
# 输出列顺序的唯一事实源：SxQaOutput.__str__ 直接遍历本常量
SX_OUTPUT_FIELDS: tuple = ("employee_id", "star", "prod_capacity", "comment")

COMMENT_KEY = "performance_review_comments"


class SxQaInput:
    """输入行：绑定 4 列并生成用户提示词需要的员工能力标签。"""

    def __init__(self, employee_id, grade, star, prod_capacity, *extra):
        self.employee_id = normalize_null(str(employee_id))
        self.grade = normalize_null(str(grade))
        self.star = normalize_null(str(star))
        self.prod_capacity = normalize_null(str(prod_capacity))
        self.skill_tag = (
            f"营装维服评价星级: {self.star}; "
            f"劳效: {self.prod_capacity[:2]}型; 销售能力: {self.prod_capacity[2:]}"
        )


class SxQaOutput:
    """输出行：透传工号 / 星级 / 产能，只替换评语列。"""

    def __init__(self, qa_input: SxQaInput, *extra):
        for name in ("employee_id", "star", "prod_capacity"):
            setattr(self, name, getattr(qa_input, name, ""))
        self.comment = ""

    def parse(self, llm_result: str) -> None:
        payload = extract_comment_payload(llm_result)
        value = payload.get(COMMENT_KEY, "") if isinstance(payload, dict) else ""
        self.comment = "" if value is None else str(value)

    def __str__(self):
        return "\t".join(str(getattr(self, name, "")) for name in SX_OUTPUT_FIELDS)


def extract_comment_payload(ori_input: str) -> dict:
    """宽松解析模型返回的 JSON；任何异常都返回空 dict。"""
    text = re.sub(r"<think>[\s\S]*?</think>", "", ori_input or "")

    content = None
    if "```json" in text:
        match = re.search(r"(?:```json)\s*(.*?)\s*```", text, re.DOTALL)
        if match:
            content = match.group(1)
    if content is None and "{" in text and "}" in text:
        match = re.search(r"\{.*?\}", text, re.DOTALL)
        if match:
            content = match.group()
    if content is None:
        return {}

    normalized = (content.replace("“", '"').replace("”", '"').replace("：", ":"))
    for candidate in (content, normalized, _strip_inner_quotes(normalized)):
        try:
            data = json.loads(candidate)
            return data if isinstance(data, dict) else {}
        except (ValueError, TypeError):
            continue
    return {}


def _strip_inner_quotes(content: str) -> str:
    """清理字符串值内部多余的引号（迁移自 tools/utils.py::load_json 第三轮）。"""
    return re.sub(r':\s*"(.*)"\s*(?=,|\n)',
                  lambda matched: matched.group(1).replace('"', ""), content)
