"""平台层提示词抽象：只提供包描述与注册中心，不含任何业务线提示词。

业务线的提示词文案、契约与注册实例分别位于 ``ai_comment/profiles/<name>/``；
这里刻意不放全局 ``prompt_registry``，避免某条业务线看起来高一级。
"""

from .base import PromptPackage
from .registry import PromptRegistry

__all__ = ["PromptPackage", "PromptRegistry"]
