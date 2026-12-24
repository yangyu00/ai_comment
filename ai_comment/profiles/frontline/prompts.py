"""frontline 业务线的 ai01 / ai02 提示词包（原 ``prompts/ai01``、``prompts/ai02`` 合并）。

两类人员只差一组评级阈值与身份标识；系统提示词与用户提示词模板共用
``text.py`` 中冻结的文案。注册实例是本业务线私有的 ``PromptRegistry``，
由 ``build_profile()`` 交给平台层，平台不持有任何业务注册单例。
"""

from __future__ import annotations

from ai_comment.prompts.base import PromptPackage
from ai_comment.prompts.registry import PromptRegistry

from .base import QaInputBase, RatingRules
from .render import QaOutput
from .text import USER_PROMPT_TEMPLATE, render_sys_prompt

# ai01（营业员）与 ai02（单厅/多厅店总）的身份标识
AI01_TYPE_IDS = ("1",)
AI02_TYPE_IDS = ("2", "3")
type_ids = AI01_TYPE_IDS  # 兼容原有按包取 type_ids 的写法

AI01_RULES = RatingRules(
    sales_breaks=((0.3, "卓越"), (0.5, "良好"), (0.9, "一般且有待提升"), (1.0, "有待提升")),
    tc_breaks=((0.3, "突出"), (0.7, "一般"), (1.0, "较弱")),
    service_breaks=((0.3, "高效"), (0.7, "稳定但效率有待提升"), (1.0, "效率有待提升")),
)

AI02_RULES = RatingRules(
    sales_breaks=((0.3, "卓越"), (0.5, "良好"), (0.8, "一般"), (1.0, "有待提升")),
    tc_breaks=((0.3, "突出"), (0.8, "一般"), (1.0, "较弱")),
    service_breaks=((0.3, "高效"), (0.7, "稳定"), (1.0, "效率有待提升")),
)


class QaInput(QaInputBase):
    """ai01 输入行（营业员）。"""

    rules = AI01_RULES


class QaInput2(QaInputBase):
    """ai02 输入行（单厅 / 多厅店总）。"""

    rules = AI02_RULES


def _package(type_ids_: tuple, rules: RatingRules, qa_input: type) -> PromptPackage:
    return PromptPackage(
        type_ids=type_ids_,
        sys_prompt=render_sys_prompt(rules),
        QaInput=qa_input,
        QaOutput=QaOutput,
        user_prompt_template=USER_PROMPT_TEMPLATE,
    )


def build_prompt_registry() -> PromptRegistry:
    registry = PromptRegistry()
    registry.register(_package(AI01_TYPE_IDS, AI01_RULES, QaInput))
    registry.register(_package(AI02_TYPE_IDS, AI02_RULES, QaInput2))
    return registry


prompt_registry = build_prompt_registry()
