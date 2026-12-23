"""提示词包：导入即完成静态注册。

新增一类人员：复制 ai01/ 并给出新的 type_ids 与 RatingRules，
再在下方加一行 import 即可；不需要扫描目录或动态加载模块。
"""

from .registry import PromptRegistry, prompt_registry
from . import ai01, ai02

__all__ = ["PromptRegistry", "prompt_registry", "ai01", "ai02"]
