"""直销日度评语业务线（由 ai_comment_zhixiao 融入）。

与 suixiao 一样，原项目的 ``main.py`` / ``spec_run_once.py`` /
``tasks/sftp_service.py`` / ``tools/scheduler.py`` / ``tools/model_conn.py`` /
``config.py`` 所提供的调度、取数、回传、模型会话、日志、锁、原子写与清理能力，
全部由 ai_comment 的 ``cli / runtime / pipeline / clients / config`` 层承接。
此处只保留与另外两条业务线的差异：

* 静态提示词包 zx01（原先靠 pkgutil 扫描 + 按路径 exec_module 动态加载）；
* 4 列输入输出契约（工号 / 员工产能 / 员工画像 / 评语）；
* 按日文件名时间戳 ``{YYYYMMDD}000000``、输入后缀 AVL、输出后缀 csv；
* 该业务线的一组默认配置（原 config.py 中的非敏感情项）。

原 config.py 里的 SFTP / 模型 / MySQL 明文凭据一律不迁入，统一走
``AC_SFTP_*`` / ``AC_MODEL_*`` 环境变量与项目根 .env；MySQL 配置在业务代码中
从未被使用，不纳入融合范围。
"""

from __future__ import annotations

from ai_comment.prompts.base import PromptPackage
from ai_comment.prompts.registry import PromptRegistry

from .. import Profile, get_profile
from .contract import ZxQaInput, ZxQaOutput
from .text import ZX_SYS_PROMPT, ZX_USER_PROMPT_TEMPLATE

PROFILE_NAME = "zhixiao"
PROMPT_KEY = "zx01"


def prompt_key(values: list) -> str:
    """直销输入没有身份标识列，整张表只用 zx01 一套提示词。"""
    return PROMPT_KEY


def file_inner_time_str(trigger_time):
    """按日契约：与 daily 业务线共用同一时间戳规则，避免重复定义。"""
    return get_profile("daily").file_inner_time_str(trigger_time)


# 业务线默认配置：只覆盖与 daily 不同的项，仍可被同名 AC_* 环境变量覆盖
SETTING_DEFAULTS = {
    "update_hour": 17,
    "update_minute": 0,
    "update_second": 0,
    "update_day_of_month": None,
    "delay_second": 300,
    "type_ids": frozenset({PROMPT_KEY}),
    "batch_size": 12,
    "input_prefix": "F09276",
    "output_prefix_csv": "WA0314",
    "file_main_suffix": "csv",
    "input_suffix": "AVL",
    "output_suffix": "",          # 回落 file_main_suffix（csv）
    "remote_input_dir": "/ftpdata2/data_reverse/wangsi",
    "remote_output_dir": "/ftpdata2/data_reverse/wangsi",
    "interval_seconds": 600,
    "retry_times": 120,
}

_registry = PromptRegistry()
_registry.register(PromptPackage(
    type_ids=(PROMPT_KEY,),
    sys_prompt=ZX_SYS_PROMPT,
    QaInput=ZxQaInput,
    QaOutput=ZxQaOutput,
    user_prompt_template=ZX_USER_PROMPT_TEMPLATE,
))


def build_profile() -> Profile:
    return Profile(
        name=PROFILE_NAME,
        description="每日直销人员总结评语（F09276.AVL → WA0314.csv，输入 3 列 / 输出 4 列）",
        prompt_registry=_registry,
        prompt_key=prompt_key,
        file_inner_time_str=file_inner_time_str,
        setting_defaults=SETTING_DEFAULTS,
    )
