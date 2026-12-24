"""frontline 业务线（原 ai_comment 仓库，现与 suixiao / zhixiao 平级）。

原项目 ``prompts/`` 的 ai01 / ai02 提示词、``contract/`` 的 20 列契约与三段式
渲染，全部下沉到本目录；平台层 ``config / clients / pipeline / runtime / cli``
只提供调度、取数、回传、模型会话、日志、锁、原子写与清理等公共能力。

与另外两条业务线一样，这里只描述差异：静态提示词包、20 列数据契约、
按日文件名时间戳，以及一组业务线默认配置（``SETTING_DEFAULTS``）。
"""

from __future__ import annotations

from .. import Profile, day_based_inner_time_str
from .prompts import AI01_TYPE_IDS, AI02_TYPE_IDS, prompt_registry

PROFILE_NAME = "frontline"
DEFAULT_TYPE_IDS = frozenset({*AI01_TYPE_IDS, *AI02_TYPE_IDS})


def prompt_key(values: list) -> str:
    """身份标识在最后一列，去掉可能的转义反斜杠后作为提示词包键。"""
    return str(values[-1]).replace("\\", "")


# 业务线默认配置：原 Settings 中的全部业务差异项，仍可被同名 AC_* 环境变量覆盖
SETTING_DEFAULTS = {
    "update_hour": 17,
    "update_minute": 55,
    "update_second": 0,
    "update_day_of_month": None,
    "delay_second": 300,
    "type_ids": DEFAULT_TYPE_IDS,
    "batch_size": 12,
    "input_prefix": "F09219",
    "output_prefix_csv": "WA0285",
    "file_main_suffix": "csv",
    "input_suffix": "",          # 回落 file_main_suffix（csv）
    "output_suffix": "",         # 回落 file_main_suffix（csv）
    "remote_input_dir": "/ftpdata2/data_reverse/wangsi/app_file",
    "remote_output_dir": "/bassgpfs2/data_reverse/wangsi",
    "interval_seconds": 600,
    "retry_times": 120,
}


def build_profile() -> Profile:
    return Profile(
        name=PROFILE_NAME,
        description="每日一线营业厅绩效三段式评语（F09219 → WA0285，20 列）",
        prompt_registry=prompt_registry,
        prompt_key=prompt_key,
        file_inner_time_str=day_based_inner_time_str,
        setting_defaults=SETTING_DEFAULTS,
    )
