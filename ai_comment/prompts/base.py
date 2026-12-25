"""公共提示词包抽象。

各业务线在自己的 ``profiles/<name>/`` 里构造 ``PromptPackage`` 并注册到
独立的 ``PromptRegistry``；平台层只定义数据结构与渲染协议，不持有任何
业务提示词文案或业务注册实例。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from string import Template


@dataclass(frozen=True)
class PromptPackage:
    """一个提示词包的静态描述（无动态导入、无文件扫描）。"""

    type_ids: tuple
    sys_prompt: str
    QaInput: type
    QaOutput: type
    user_prompt_template: Template
    # 模板占位符在构造时解析一次；逐行渲染不再重复调用 get_identifiers()
    _prompt_args: tuple = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "_prompt_args",
                           tuple(self.user_prompt_template.get_identifiers()))

    @property
    def prompt_args(self):
        return self._prompt_args

    def get_user_prompt(self, qa_input) -> str:
        extracted = {name: getattr(qa_input, name, "") for name in self._prompt_args}
        return self.user_prompt_template.substitute(**extracted)
