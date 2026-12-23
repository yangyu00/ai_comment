"""输入 / 输出的公共值对象与三段式评语解析。

输出列顺序的唯一实现处改为 ai_comment.models.OUTPUT_FIELDS；
三段式评语解析上提到基类，ai01 / ai02 不再各自复制一份。
"""

from __future__ import annotations

import json
import logging
import re

from ai_comment.models import OUTPUT_FIELDS
from ai_comment.tools.utils import json_output_format

logger = logging.getLogger(__name__)

_SECTIONS = (
    ("能力定位", "title1", "content1"),
    ("关键数据参照", "title2", "content2"),
    ("针对性训练建议", "title3", "content3"),
)
_TITLES = {"title1": "能力定位", "title2": "关键数据", "title3": "训练建议"}


# position <int, 1: 营业员 2: 单厅店总 3: 多厅店总>
class QaInputBase(object):
    def __init__(self, op_time, city_id, city_name, county_id, county_name, channel_id, channel_name, recopid,
                 day_dx, day_dx_pm, day_wt, day_wt_pm, day_cd, day_cd_pm, day_yy, day_yy_pm, day_slsc, day_slsc_pm,
                 comment, position,
                 *res):

        self.op_time = op_time  # 数据日期
        self.city_id = city_id  # 地市编码
        self.city_name = city_name  # 地市名称
        self.county_id = county_id  # 区县编码
        self.county_name = county_name  # 区县名称
        self.channel_id = channel_id  # 厅店编码
        self.channel_name = channel_name  # 厅店名称
        self.recopid = recopid  # 工号

        self.day_dx = day_dx  # 等效产能
        self.day_dx_pm = day_dx_pm  # 等效产能同类型厅排名

        self.day_wt = day_wt  # 外拓产能
        self.day_wt_pm = day_wt_pm  # 外拓产能同类型厅排名

        self.day_cd = day_cd  # 触点转化
        self.day_cd_pm = day_cd_pm  # 触点转化同类型厅排名

        self.day_yy = day_yy  # 邀约产能
        self.day_yy_pm = day_yy_pm  # 邀约产能同类型厅排名

        self.day_slsc = day_slsc  # 平均受理时长
        self.day_slsc_pm = day_slsc_pm  # 平均受理时长同类型厅排名

        self.comment = comment  # 评语（输入侧占位）

        self.position = position  # 身份标识

    @staticmethod
    def _convert2percentage(expression: str):
        try:
            numerator, denominator = expression.split('/')
            percentage = (float(numerator.strip()) / float(denominator.strip())) * 100
        except Exception:
            percentage = 100
        return percentage

    @staticmethod
    def _convert2float(expression: str):
        try:
            numerator, denominator = expression.split('/')
            metric = float(numerator.strip()) / float(denominator.strip())
        except Exception:
            metric = 1
        return metric

    def get_ranking(self):
        ranking_json = {
            "sales_rank": f"前 {QaInputBase._convert2percentage(self.day_dx_pm):.1f}%",
            "outreach_rank": f"前 {QaInputBase._convert2percentage(self.day_wt_pm):.1f}%",
            "conversion_rank": f"前 {QaInputBase._convert2percentage(self.day_cd_pm):.1f}%",
            "invitation_rank": f"前 {QaInputBase._convert2percentage(self.day_yy_pm):.1f}%",
            "service_rank": f"前 {QaInputBase._convert2percentage(self.day_slsc_pm):.1f}%"
        }
        return json.dumps(ranking_json, indent=4, ensure_ascii=False)

    def get_pre_comment(self):
        try:
            sales_comment = self.sales_evaluation(QaInputBase._convert2float(self.day_dx_pm))
            adaptability_comment = self.tc_evaluation(
                QaInputBase._convert2float(self.day_wt_pm),
                QaInputBase._convert2float(self.day_cd_pm),
                QaInputBase._convert2float(self.day_yy_pm))
            service_comment = self.service_evaluation(QaInputBase._convert2float(self.day_slsc_pm))
            return f"此员工根据评级标准，可定性为: {sales_comment}，{adaptability_comment}，{service_comment}"
        except Exception as exc:
            logger.warning("评级解析出错: %s，排名数据: %s %s %s %s %s", exc,
                           self.day_dx_pm, self.day_wt_pm, self.day_cd_pm,
                           self.day_yy_pm, self.day_slsc_pm)
            return ""

    @staticmethod
    def _convert2phrase(prefix: str, suffix_rule: dict, rank_pct: float):
        for break_point, suffix_phrase in suffix_rule.items():
            if rank_pct <= break_point:
                return prefix + suffix_phrase
        return ""

    def sales_evaluation(self, rank_pct: float) -> str:
        return ""

    def tc_evaluation(self, *rank_pct_list: float) -> str:
        return ""

    def service_evaluation(self, rank_pct: float) -> str:
        return ""


class QaOutputBase:
    """输出行：透传输入字段，仅替换评语列为三段式 JSON 字符串。"""

    def __init__(self, qa_input, *res):
        self.op_time = qa_input.op_time
        self.city_id = qa_input.city_id
        self.city_name = qa_input.city_name
        self.county_id = qa_input.county_id
        self.county_name = qa_input.county_name
        self.channel_id = qa_input.channel_id
        self.channel_name = qa_input.channel_name
        self.recopid = qa_input.recopid

        self.day_dx = qa_input.day_dx
        self.day_dx_pm = qa_input.day_dx_pm
        self.day_wt = qa_input.day_wt
        self.day_wt_pm = qa_input.day_wt_pm
        self.day_cd = qa_input.day_cd
        self.day_cd_pm = qa_input.day_cd_pm
        self.day_yy = qa_input.day_yy
        self.day_yy_pm = qa_input.day_yy_pm
        self.day_slsc = qa_input.day_slsc
        self.day_slsc_pm = qa_input.day_slsc_pm

        self.comment = ""  # 评语列由模型结果填充
        self.position = qa_input.position

    def _parse(self, llm_result, mirror_dict):
        extract_result = json_output_format(llm_result)
        tmp_result = extract_result if isinstance(extract_result, dict) else {}
        for tmp_key in tmp_result.keys():
            if tmp_key in mirror_dict.keys():
                setattr(self, mirror_dict[tmp_key], tmp_result[tmp_key])

    def parse(self, llm_result, json_mode=True):
        if json_mode:
            self._parse(llm_result, {"comment": "comment"})
            return

        text = llm_result.replace(":", "：")
        payload = {}
        for label, title_key, content_key in _SECTIONS:
            match = re.search(rf"{label}：(.*?)(?=\n|$)", text, re.DOTALL)
            payload[title_key] = _TITLES[title_key]
            payload[content_key] = match.group(1).strip() if match else ""
        self.comment = json.dumps(payload, ensure_ascii=False)

    def __str__(self):
        return "\t".join(str(getattr(self, name, "")) for name in OUTPUT_FIELDS)
