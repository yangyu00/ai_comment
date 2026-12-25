"""frontline 业务线（与 suixiao / zhixiao 平级）。

ai01 / ai02 提示词、20 列契约与三段式渲染由本目录持有；平台层
``config / clients / pipeline / runtime / cli`` 只提供调度、取数、回传、模型会话、
日志、锁、原子写与清理等公共能力。

这里只描述差异：静态提示词包、20 列数据契约、按日文件名时间戳，以及一组
``SETTING_DEFAULTS`` 差异补丁（平台公共默认见 ``config/defaults.py``）。
"""

from __future__ import annotations

from .. import Profile, day_based_inner_time_str
from .columns import OUTPUT_FIELDS
from .prompts import AI01_TYPE_IDS, AI02_TYPE_IDS, prompt_registry

PROFILE_NAME = "frontline"
DEFAULT_TYPE_IDS = frozenset({*AI01_TYPE_IDS, *AI02_TYPE_IDS})


def prompt_key(values: list) -> str:
    """身份标识在最后一列，去掉可能的转义反斜杠后作为提示词包键。"""
    return str(values[-1]).replace("\\", "")


# 差异补丁：只写与 PLATFORM_SETTING_DEFAULTS 不同的项，
# 其中的契约键不接受同名 AC_* 环境变量覆盖（env 中出现即报配置错）
SETTING_DEFAULTS = {
    "update_hour": 19,
    "update_minute": 55,
    "type_ids": DEFAULT_TYPE_IDS,
    "input_prefix": "F09219",
    "output_prefix_csv": "WA0285",
    "remote_input_dir": "/ftpdata2/data_reverse/wangsi/app_file",
    "remote_output_dir": "/bassgpfs2/data_reverse/wangsi",
}


def build_profile() -> Profile:
    return Profile(
        name=PROFILE_NAME,
        description="每日一线营业厅绩效三段式评语（F09219 → WA0285，20 列）",
        prompt_registry=prompt_registry,
        prompt_key=prompt_key,
        file_inner_time_str=day_based_inner_time_str,
        setting_defaults=SETTING_DEFAULTS,
        input_column_count=len(OUTPUT_FIELDS),
    )
