"""直销日度评语业务线。

调度、取数、回传、模型会话、日志、锁、原子写与清理能力由
``cli / runtime / pipeline / clients / config`` 层提供。此处只保留与另外两条
业务线的差异：

* 静态提示词包 zx01；
* 输入 3 列 / 输出 4 列契约（输入：工号 / 员工产能 / 员工画像；输出：工号 / 员工产能 / 员工画像 / 评语）；
* 按日文件名时间戳 ``{YYYYMMDD}000000``、输入后缀 AVL、输出后缀 csv；
* 一组 ``SETTING_DEFAULTS`` 差异补丁（平台公共默认见 ``profiles/__init__.py``）。

凭据统一走 ``AC_SFTP_*`` / ``AC_MODEL_*`` 环境变量与项目根 .env。
"""

from __future__ import annotations

from ai_comment.prompts.base import PromptPackage
from ai_comment.prompts.registry import PromptRegistry

from .. import Profile, day_based_inner_time_str
from .contract import ZX_INPUT_FIELDS, ZxQaInput, ZxQaOutput
from .text import ZX_SYS_PROMPT, ZX_USER_PROMPT_TEMPLATE

PROFILE_NAME = "zhixiao"
PROMPT_KEY = "zx01"


def prompt_key(values: list) -> str:
    """直销输入没有身份标识列，整张表只用 zx01 一套提示词。"""
    return PROMPT_KEY


# 按日契约：与 frontline 共用平台层的同一时间戳规则，避免重复定义
file_inner_time_str = day_based_inner_time_str


# 差异补丁：只写与平台公共默认 / dataclass 中性兜底不同的项
SETTING_DEFAULTS = {
    "update_hour": 17,
    "type_ids": frozenset({PROMPT_KEY}),
    "input_prefix": "F09276",
    "output_prefix_csv": "WA0314",
    "input_suffix": "AVL",
    "remote_input_dir": "/ftpdata2/data_reverse/wangsi",
    "remote_output_dir": "/ftpdata2/data_reverse/wangsi",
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
        input_column_count=len(ZX_INPUT_FIELDS),
    )
