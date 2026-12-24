"""业务线（Profile）：把不同批次作业的差异收敛到一处，供 config 层投影。

平台承载三条**平级**业务线：

* ``frontline`` —— 每日 20 列三段式评语；
* ``suixiao``  —— 每月 4 列随销总结评语；
* ``zhixiao``  —— 每日 3→4 列直销总结评语。

三者的差异集中在四处，全部由各自的 ``profiles/<name>/`` 描述：

* 提示词包与「行 → 提示词包键」的映射；
* 文件名内 14 位时间戳的生成规则（按日 / 按月固定 01 日）；
* 输入 / 输出后缀（csv / AVL）；
* 一组**差异补丁** ``SETTING_DEFAULTS``（只写与平台公共默认不同的项）。

平台公共默认集中在 ``PLATFORM_SETTING_DEFAULTS``（本文件），业务线只声明差异，
``Settings.from_env`` 按「dataclass 中性兜底 → 平台公共默认 → 业务差异补丁 →
同名 AC_* 环境变量」逐层合并。dataclass 字段本身只是最底层的中性兜底，
不含任何业务线专属值。

``Profile`` 只描述上述四项差异，不承载任何 IO。config / clients / pipeline /
runtime 各层不含任何业务线专属契约或提示词，``Settings`` 把当前 Profile 投影进
``transport_config()``，任务侧依旧不读环境变量、不读全局单例。

新增业务线：在 ``ai_comment/profiles/<name>/`` 下给出契约与提示词，实现
``build_profile()``，然后在 ``_PROFILE_BUILDERS`` 登记一行即可；``PROFILE_NAMES``
由注册表派生，流水线与配置层都无需改动。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Callable, Mapping

from ai_comment.prompts.registry import PromptRegistry

__all__ = ["Profile", "PROFILE_NAMES", "DEFAULT_PROFILE", "get_profile",
           "day_based_inner_time_str", "PLATFORM_SETTING_DEFAULTS"]

DEFAULT_PROFILE = "frontline"

# 平台级公共默认：三条业务线一致的项只在此定义一次。
# 业务线的 SETTING_DEFAULTS 只写与这里不同的项（差异补丁），不再整表复制。
PLATFORM_SETTING_DEFAULTS: Mapping = {
    "update_second": 0,
    "update_day_of_month": None,
    "delay_second": 300,
    "batch_size": 12,
    "file_main_suffix": "csv",
    "input_suffix": "",
    "output_suffix": "",
    "interval_seconds": 600,
    "retry_times": 120,
}


def day_based_inner_time_str(trigger_time: datetime) -> str:
    """按日契约共用的 14 位时间戳，如 2025-12-21 → 20251221000000。

    frontline 与 zhixiao 都按日命名，故把这条共用规则放在平台层，
    业务线只声明自己使用哪种规则，不重复实现。
    """
    return f"{trigger_time.year}{trigger_time.month:02d}{trigger_time.day:02d}000000"


@dataclass(frozen=True)
class Profile:
    """一条业务线的静态描述。"""

    name: str
    description: str
    prompt_registry: PromptRegistry
    prompt_key: Callable[[list], str]
    file_inner_time_str: Callable[[datetime], str]
    setting_defaults: Mapping = field(default_factory=dict)


def _build_frontline() -> Profile:
    from .frontline import build_profile
    return build_profile()


def _build_suixiao() -> Profile:
    from .suixiao import build_profile
    return build_profile()


def _build_zhixiao() -> Profile:
    from .zhixiao import build_profile
    return build_profile()


# 业务线唯一登记处：名字 → 惰性构造器（模块级 import 子包会造成循环导入）
_PROFILE_BUILDERS: dict[str, Callable[[], Profile]] = {
    "frontline": _build_frontline,
    "suixiao": _build_suixiao,
    "zhixiao": _build_zhixiao,
}
PROFILE_NAMES = tuple(_PROFILE_BUILDERS)


@lru_cache(maxsize=None)
def get_profile(name: str) -> Profile:
    """按名字构造（并缓存）业务线；未知名字抛 ValueError，由 config 层转成配置错误。"""
    builder = _PROFILE_BUILDERS.get(name)
    if builder is None:
        raise ValueError(
            f"未知业务线 AC_PROFILE={name!r}，可选：{', '.join(PROFILE_NAMES)}"
        )
    profile = builder()
    if profile.name != name:
        raise ValueError(f"业务线名不一致: 请求 {name!r}，构造出 {profile.name!r}")
    return profile
