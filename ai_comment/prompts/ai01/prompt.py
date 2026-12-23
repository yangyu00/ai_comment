"""ai01（营业员）：只有阈值表与身份标识，评级与文本由公共层提供。"""

from __future__ import annotations

from ai_comment.contract.render import QaOutput
from ..base import QaInputBase, RatingRules

type_ids = ("1",)

AI01_RULES = RatingRules(
    sales_breaks=((0.3, "卓越"), (0.5, "良好"), (0.9, "一般且有待提升"), (1.0, "有待提升")),
    tc_breaks=((0.3, "突出"), (0.7, "一般"), (1.0, "较弱")),
    service_breaks=((0.3, "高效"), (0.7, "稳定但效率有待提升"), (1.0, "效率有待提升")),
)


class QaInput(QaInputBase):
    rules = AI01_RULES
