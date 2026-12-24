"""业务线（Profile）：把不同批次作业的差异收敛到一处，供 config 层投影。

ai_comment 原本只跑「每日 20 列三段式评语」；后续融入的 ai_comment_suixiao 跑
「每月 4 列随销总结评语」、ai_comment_zhixiao 跑「每日 4 列直销总结评语」。
三条业务线的差异集中在四处：

* 提示词包与「行 → 提示词包键」的映射；
* 文件名内 14 位时间戳的生成规则（按日 / 按月固定 01 日）；
* 输入 / 输出后缀（csv / AVL）；
* 一组业务线默认配置（命名契约、调度、轮询、身份标识集合）。

``Profile`` 只描述这四项差异，不承载任何 IO。config / clients / pipeline /
runtime 各层保持原有分层与依赖方向，``Settings`` 把当前 Profile 投影进
``transport_config()``，任务侧依旧不读环境变量、不读全局单例。

新增业务线：在 ``ai_comment/profiles/<name>/`` 下给出契约与提示词，实现
``build_profile()``，并在 ``PROFILE_NAMES`` 中登记，无需改动流水线。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Callable, Mapping

from ai_comment.prompts.registry import PromptRegistry

__all__ = ["Profile", "PROFILE_NAMES", "get_profile"]

DEFAULT_PROFILE = "daily"


@dataclass(frozen=True)
class Profile:
    """一条业务线的静态描述。"""

    name: str
    description: str
    prompt_registry: PromptRegistry
    prompt_key: Callable[[list], str]
    file_inner_time_str: Callable[[datetime], str]
    setting_defaults: Mapping = field(default_factory=dict)


@lru_cache(maxsize=None)
def get_profile(name: str) -> Profile:
    """按名字构造（并缓存）业务线；未知名字抛 ValueError，由 config 层转成配置错误。"""
    if name == DEFAULT_PROFILE:
        from ai_comment import prompts
        from ai_comment.config.settings import Settings

        return Profile(
            name=DEFAULT_PROFILE,
            description="每日营业厅绩效三段式评语（F09219 → WA0285，20 列）",
            prompt_registry=prompts.prompt_registry,
            prompt_key=lambda values: str(values[-1]).replace("\\", ""),
            file_inner_time_str=Settings.file_inner_time_str,
            setting_defaults={},
        )
    if name == "suixiao":
        from .suixiao import build_profile

        return build_profile()
    if name == "zhixiao":
        from .zhixiao import build_profile

        return build_profile()
    raise ValueError(
        f"未知业务线 AC_PROFILE={name!r}，可选：{', '.join(PROFILE_NAMES)}"
    )


PROFILE_NAMES = (DEFAULT_PROFILE, "suixiao", "zhixiao")
