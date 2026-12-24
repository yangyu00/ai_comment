"""直销日度评语的数据契约（无表头 TSV，4 列）。

自 ai_comment_zhixiao 的 ``prompts/base_template/base_qa_io.py`` 与
``prompts/zx01/prompt.py`` 迁入，行为对齐：

* 输入 4 列：工号 / 员工产能（cn_type） / 员工画像（wt_type） / 多余列忽略；
* 输出 4 列：工号 / 员工产能 / 员工画像 / 评语（下游按位置解析，顺序不可调整）；
* 评语列是模型返回的 ``performance_review_comments`` 纯文本，不是三段式 JSON。

两个仓库的 ``tools/utils.py`` 完全相同，故宽松 JSON 解析复用 suixiao 契约层的
``extract_comment_payload``（剥思考段、剥 ```json 代码块、中文引号归一、值内
多余引号清洗），解析失败降级为空串而不是抛异常，保证批次能写出结构完整的行。
"""

from __future__ import annotations

from ai_comment.contract.columns import normalize_null
from ai_comment.profiles.suixiao.contract import extract_comment_payload

# 输入列位置（与 ZxQaInput 的构造参数顺序一致）
ZX_INPUT_FIELDS: tuple = ("employee_id", "cn_type", "wt_type")
# 输出列顺序的唯一事实源：ZxQaOutput.__str__ 直接遍历本常量
ZX_OUTPUT_FIELDS: tuple = ("employee_id", "cn_type", "wt_type", "comment")

COMMENT_KEY = "performance_review_comments"


class ZxQaInput:
    """输入行：绑定工号、员工产能与员工画像三列。"""

    def __init__(self, employee_id, cn_type, wt_type, *extra):
        self.employee_id = normalize_null(str(employee_id))
        self.cn_type = normalize_null(str(cn_type))
        self.wt_type = normalize_null(str(wt_type))


class ZxQaOutput:
    """输出行：透传工号 / 员工产能 / 员工画像，只替换评语列。"""

    def __init__(self, qa_input: ZxQaInput, *extra):
        for name in ZX_INPUT_FIELDS:
            setattr(self, name, getattr(qa_input, name, ""))
        self.comment = ""

    def parse(self, llm_result: str) -> None:
        payload = extract_comment_payload(llm_result)
        value = payload.get(COMMENT_KEY, "") if isinstance(payload, dict) else ""
        self.comment = "" if value is None else str(value)

    def __str__(self):
        return "\t".join(str(getattr(self, name, "")) for name in ZX_OUTPUT_FIELDS)
