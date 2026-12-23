"""ai02 提示词包：静态注册到全局 registry。"""

from ..base import PromptPackage
from ..registry import prompt_registry
from .prompt import AI02_RULES, QaInput, type_ids

prompt_registry.register(PromptPackage.from_rules(type_ids, AI02_RULES, QaInput))
