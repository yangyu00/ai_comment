import ast
import json
from abc import ABC, abstractmethod

from ai_comment.tools.utils import json_output_format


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
        self.comment = comment

        self.position = position  # 身份标识

    @staticmethod
    def _convert2percentage(expression: str):
        try:
            numerator, denominator = expression.split('/')
            percentage = (float(numerator.strip()) / float(denominator.strip())) * 100

        except Exception as e:
            percentage = 100

        return percentage

    def _convert2float(expression: str):
        try:
            numerator, denominator = expression.split('/')
            metric = float(numerator.strip()) / float(denominator.strip())

        except Exception as e:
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

        except Exception as e:
            print(f"评级解析出错: {e}, 此时各排名数据如下:")
            print(self.day_dx_pm, self.day_wt_pm, self.day_cd_pm, self.day_yy_pm, self.day_slsc_pm)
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


class QaOutputBase(ABC):
    def __init__(self, qa_input, *res):
        # --基础信息字段
        self.op_time = qa_input.op_time  # 数据日期
        self.city_id = qa_input.city_id  # 地市编码
        self.city_name = qa_input.city_name  # 地市名称
        self.county_id = qa_input.county_id  # 区县编码
        self.county_name = qa_input.county_name  # 区县名称
        self.channel_id = qa_input.channel_id  # 厅店编码
        self.channel_name = qa_input.channel_name  # 厅店名称
        self.recopid = qa_input.recopid  # 工号

        self.day_dx = qa_input.day_dx  # 等效产能
        self.day_dx_pm = qa_input.day_dx_pm  # 等效产能同类型厅排名

        self.day_wt = qa_input.day_wt  # 外拓产能
        self.day_wt_pm = qa_input.day_wt_pm  # 外拓产能同类型厅排名

        self.day_cd = qa_input.day_cd  # 触点转化
        self.day_cd_pm = qa_input.day_cd_pm  # 触点转化同类型厅排名

        self.day_yy = qa_input.day_yy  # 邀约产能
        self.day_yy_pm = qa_input.day_yy_pm  # 邀约产能同类型厅排名

        self.day_slsc = qa_input.day_slsc  # 平均受理时长
        self.day_slsc_pm = qa_input.day_slsc_pm  # 平均受理时长同类型厅排名

        self.comment = qa_input.comment  # 评语
        self.position = qa_input.position  # 身份标识

    def _parse(self, llm_result, mirror_dict):
        extract_result = json_output_format(llm_result)
        tmp_result = extract_result if isinstance(extract_result, dict) else {}
        for tmp_key in tmp_result.keys():
            if tmp_key in mirror_dict.keys():
                setattr(self, mirror_dict[tmp_key], tmp_result[tmp_key])

    @abstractmethod
    def parse(self, llm_result, json_mode=True):
        ...

    def __str__(self):
        base_fields = [
            "op_time",
            "city_id",
            "city_name",
            "county_id",
            "county_name",
            "channel_id",
            "channel_name",
            "recopid",
            "day_dx",
            "day_dx_pm",
            "day_wt",
            "day_wt_pm",
            "day_cd",
            "day_cd_pm",
            "day_yy",
            "day_yy_pm",
            "day_slsc",
            "day_slsc_pm",
            "comment",
            "position"
        ]

        res_fields = []

        all_fields = base_fields + res_fields

        field_values = []
        for field_name in all_fields:
            value = getattr(self, field_name, "")
            field_values.append(str(value))

        return "\t".join(field_values)
