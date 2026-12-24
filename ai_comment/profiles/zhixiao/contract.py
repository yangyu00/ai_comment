"""直销日度评语的数据契约（无表头 TSV：输入 3 列、输出 4 列）。

* 输入 3 列：工号 / 员工产能（cn_type） / 员工画像（wt_type）；
* 输出 4 列：工号 / 员工产能 / 员工画像 / 评语（下游按位置解析，顺序不可调整）；
* 评语列是模型返回的 ``performance_review_comments`` 纯文本，不是三段式 JSON。

真实 AVL 取值形态（已核对 ``head -10 F0927620261223000000.AVL``）：工号为短
标识串；员工产能为 ``高产能人员`` / ``低产能人员``；员工画像为 ``强外拓型`` /
``波动型`` / ``潜力型`` / ``边缘型``。注意真实值带「人员」「型」后缀，与 zx01
提示词准则里的「高 / 中 / 低三档」「强外拓型人员」等表述不是同一字符串，
本契约只做原样透传，不做映射或裁剪。

宽松 JSON 解析与 suixiao 共用平台 ``ai_comment/contract/comment_payload.py``；
解析失败降级为空串而不是抛异常，空评语比例超标由流水线判失败。构造参数
严格对应 3 列契约，上游多给一列会直接抛 TypeError，不再静默吞掉契约漂移。
"""

from __future__ import annotations

from ai_comment.contract.comment_payload import extract_comment_payload

# 输入列位置（与 ZxQaInput 的构造参数顺序一致）
ZX_INPUT_FIELDS: tuple = ("employee_id", "cn_type", "wt_type")
# 输出列顺序的唯一事实源：ZxQaOutput.__str__ 直接遍历本常量
ZX_OUTPUT_FIELDS: tuple = ("employee_id", "cn_type", "wt_type", "comment")

COMMENT_KEY = "performance_review_comments"


class ZxQaInput:
    """输入行：绑定工号、员工产能与员工画像三列。"""

    def __init__(self, employee_id, cn_type, wt_type):
        self.employee_id = employee_id
        self.cn_type = cn_type
        self.wt_type = wt_type


class ZxQaOutput:
    """输出行：透传工号 / 员工产能 / 员工画像，只替换评语列。"""

    def __init__(self, qa_input: ZxQaInput):
        for name in ZX_INPUT_FIELDS:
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
        return "\t".join(str(getattr(self, name, "")) for name in ZX_OUTPUT_FIELDS)
