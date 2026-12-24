"""frontline 业务线的 20 列数据契约常量。

输入 / 输出均为 Tab 分隔、无表头、固定 20 列的 TSV；
下游按列位置解析，字段顺序不可随意调整。
公共空值口径见 ``ai_comment/contract/normalize.py``。
"""

from __future__ import annotations

import json

# 输入列（与 base.QaInputBase 的构造参数顺序一致）
INPUT_COLUMNS: tuple = (
    "数据日期", "地市编码", "地市名称", "区县编码", "区县名称",
    "厅店编码", "厅店名称", "工号",
    "等效产能", "等效产能同类型厅排名",
    "外拓产能", "外拓产能同类型厅排名",
    "触点转化", "触点转化同类型厅排名",
    "邀约产能", "邀约产能同类型厅排名",
    "平均受理时长", "平均受理时长同类型厅排名",
    "评语", "身份标识",
)

# 输出列：与输入同为 20 列，仅「评语」列内容被替换为结构化 JSON 字符串
OUTPUT_COLUMNS: tuple = INPUT_COLUMNS

# 输出列顺序的唯一事实源：render.QaOutputBase.__str__ 直接遍历本常量
OUTPUT_FIELDS: tuple = (
    "op_time", "city_id", "city_name", "county_id", "county_name",
    "channel_id", "channel_name", "recopid",
    "day_dx", "day_dx_pm", "day_wt", "day_wt_pm",
    "day_cd", "day_cd_pm", "day_yy", "day_yy_pm",
    "day_slsc", "day_slsc_pm", "comment", "position",
)


def parse_comment(text: str) -> dict:
    """解析评语列的 JSON 字符串；非法内容返回空 dict（不抛出）。"""
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}
