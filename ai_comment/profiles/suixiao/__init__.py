"""随销月度评语业务线（由 ai_comment_suixiao 融入）。

原项目的 ``main.py`` / ``spec_run_once.py`` / ``tasks/sftp_service.py`` /
``tools/scheduler.py`` / ``tools/model_conn.py`` / ``config.py`` 所提供的
调度、取数、回传、模型会话、日志、锁、原子写与清理能力，全部由 ai_comment
的 ``cli / runtime / pipeline / clients / config`` 层承接，此处只保留差异：

* 静态提示词包 sx01（原先靠 pkgutil 扫描 + 按路径 exec_module 动态加载）；
* 4 列输入输出契约与宽松评语解析；
* 月度文件名时间戳 ``{YYYYMM}01000000``、输入后缀 AVL、输出后缀 csv；
* 该业务线的一组默认配置（原 config.py 中的非敏感情项）。

原 config.py 里的 SFTP / 模型 / MySQL 明文凭据一律不迁入，统一走
``AC_SFTP_*`` / ``AC_MODEL_*`` 环境变量与项目根 .env；MySQL 配置在业务代码中
从未被使用，不纳入融合范围。
"""

from __future__ import annotations

from datetime import datetime

from ai_comment.prompts.base import PromptPackage
from ai_comment.prompts.registry import PromptRegistry

from .. import Profile
from .contract import SxQaInput, SxQaOutput
from .text import SX_SYS_PROMPT, SX_USER_PROMPT_TEMPLATE

PROFILE_NAME = "suixiao"
PROMPT_KEY = "sx01"


def file_inner_time_str(trigger_time: datetime) -> str:
    """月度契约：文件名内日期固定为当月 01 日，与 trigger_time 的日无关。"""
    return f"{trigger_time.year}{trigger_time.month:02d}01000000"


def prompt_key(values: list) -> str:
    """随销输入没有身份标识列，整张表只用 sx01 一套提示词。"""
    return PROMPT_KEY


# 业务线默认配置：只覆盖与 frontline 不同的项，仍可被同名 AC_* 环境变量覆盖
SETTING_DEFAULTS = {
    "update_hour": 0,
    "update_minute": 0,
    "update_second": 0,
    "update_day_of_month": 2,
    "delay_second": 300,
    "type_ids": frozenset({PROMPT_KEY}),
    "batch_size": 12,
    "input_prefix": "F09277",
    "output_prefix_csv": "WA0315",
    "file_main_suffix": "csv",
    "input_suffix": "AVL",
    "output_suffix": "",          # 回落 file_main_suffix（csv）
    "remote_input_dir": "/ftpdata2/data_reverse/wangsi",
    "remote_output_dir": "/ftpdata2/data_reverse/wangsi",
    "interval_seconds": 3600,
    "retry_times": 500,
}

_registry = PromptRegistry()
_registry.register(PromptPackage(
    type_ids=(PROMPT_KEY,),
    sys_prompt=SX_SYS_PROMPT,
    QaInput=SxQaInput,
    QaOutput=SxQaOutput,
    user_prompt_template=SX_USER_PROMPT_TEMPLATE,
))


def build_profile() -> Profile:
    return Profile(
        name=PROFILE_NAME,
        description="每月随销人员总结评语（F09277.AVL → WA0315.csv，4 列）",
        prompt_registry=_registry,
        prompt_key=prompt_key,
        file_inner_time_str=file_inner_time_str,
        setting_defaults=SETTING_DEFAULTS,
    )
