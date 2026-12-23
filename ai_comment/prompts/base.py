"""提示词公共实现：阈值表、输入值对象、提示词包描述。

评级口径由 ``RatingRules`` 一处驱动，系统提示词中的阈值数字同样由它填入；
提示词文案固定不动。ai01 / ai02 只提供各自的阈值组合与身份标识，
不再复制提示词文本与评级函数。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from string import Template

from ai_comment.contract.columns import OUTPUT_FIELDS
from ai_comment.contract.render import QaOutput
from .text import USER_PROMPT_TEMPLATE, render_sys_prompt

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RatingRules:
    """评级阈值表：断点按 (上限比例, 后缀词) 升序排列。"""

    sales_breaks: tuple
    tc_breaks: tuple
    service_breaks: tuple

    @property
    def tc_high(self) -> float:
        return self.tc_breaks[0][0]

    @property
    def tc_low(self) -> float:
        return self.tc_breaks[1][0]


class QaInputBase:
    """输入行：按契约列顺序绑定属性，并生成喂给模型的排名与预评级文本。"""

    rules: RatingRules

    def __init__(self, *values):
        for name, value in zip(OUTPUT_FIELDS, values):
            setattr(self, name, value)
        self.ranking_aggregation = self.get_ranking()
        self.pre_comment = self.get_pre_comment()

    @staticmethod
    def _convert2percentage(expression: str) -> float:
        try:
            numerator, denominator = expression.split('/')
            return (float(numerator.strip()) / float(denominator.strip())) * 100
        except Exception:
            return 100

    @staticmethod
    def _convert2float(expression: str) -> float:
        try:
            numerator, denominator = expression.split('/')
            return float(numerator.strip()) / float(denominator.strip())
        except Exception:
            return 1

    @staticmethod
    def _convert2phrase(prefix: str, breaks: tuple, rank_pct: float) -> str:
        for break_point, suffix_phrase in breaks:
            if rank_pct <= break_point:
                return prefix + suffix_phrase
        return ""

    def get_ranking(self) -> str:
        ranking_json = {
            "sales_rank": f"前 {self._convert2percentage(self.day_dx_pm):.1f}%",
            "outreach_rank": f"前 {self._convert2percentage(self.day_wt_pm):.1f}%",
            "conversion_rank": f"前 {self._convert2percentage(self.day_cd_pm):.1f}%",
            "invitation_rank": f"前 {self._convert2percentage(self.day_yy_pm):.1f}%",
            "service_rank": f"前 {self._convert2percentage(self.day_slsc_pm):.1f}%",
        }
        return json.dumps(ranking_json, indent=4, ensure_ascii=False)

    def get_pre_comment(self) -> str:
        try:
            return "此员工根据评级标准，可定性为: " + "，".join((
                self.sales_evaluation(self._convert2float(self.day_dx_pm)),
                self.tc_evaluation(
                    self._convert2float(self.day_wt_pm),
                    self._convert2float(self.day_cd_pm),
                    self._convert2float(self.day_yy_pm)),
                self.service_evaluation(self._convert2float(self.day_slsc_pm)),
            ))
        except Exception as exc:
            logger.warning("评级解析出错: %s，排名数据: %s %s %s %s %s", exc,
                           self.day_dx_pm, self.day_wt_pm, self.day_cd_pm,
                           self.day_yy_pm, self.day_slsc_pm)
            return ""

    def sales_evaluation(self, rank_pct: float) -> str:
        return self._convert2phrase("销售能力", self.rules.sales_breaks, rank_pct)

    def tc_evaluation(self, *rank_pct_list: float) -> str:
        rules = self.rules
        high_count = sum(1 for p in rank_pct_list if p < rules.tc_high)
        low_count = sum(1 for p in rank_pct_list if p > rules.tc_low)
        wt = self._convert2phrase("外拓", rules.tc_breaks, rank_pct_list[0])
        cd = self._convert2phrase("触点转化", rules.tc_breaks, rank_pct_list[1])
        yy = self._convert2phrase("邀约", rules.tc_breaks, rank_pct_list[2])
        suffix = '(' + wt + '/' + cd + '/' + yy + ')'
        if high_count == len(rank_pct_list) or high_count == 2:
            return "转型能力突出" + suffix
        if low_count == len(rank_pct_list) or low_count == 2:
            return "转型能力有待加强" + suffix
        if high_count + low_count == 1:
            return ("转型能力突出" if high_count == 1 else "转型能力有待加强") + suffix
        return "转型能力良好" + suffix

    def service_evaluation(self, rank_pct: float) -> str:
        return self._convert2phrase("服务", self.rules.service_breaks, rank_pct)


@dataclass(frozen=True)
class PromptPackage:
    """一个提示词包的静态描述（无动态导入、无文件扫描）。"""

    type_ids: tuple
    sys_prompt: str
    QaInput: type
    QaOutput: type
    user_prompt_template: Template = USER_PROMPT_TEMPLATE

    @property
    def prompt_args(self):
        return self.user_prompt_template.get_identifiers()

    def get_user_prompt(self, qa_input) -> str:
        extracted = {name: getattr(qa_input, name, "") for name in self.prompt_args}
        return self.user_prompt_template.substitute(**extracted)

    @classmethod
    def from_rules(cls, type_ids: tuple, rules: RatingRules, qa_input: type):
        return cls(type_ids=type_ids, sys_prompt=render_sys_prompt(rules),
                   QaInput=qa_input, QaOutput=QaOutput)
