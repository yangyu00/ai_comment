"""公共提示词包抽象：一个提示词包的静态描述（无动态导入、无文件扫描）。

各业务线在自己的 ``profiles/<name>/`` 里构造 ``PromptPackage`` 并注册到
独立的 ``PromptRegistry``；平台层只定义数据结构与渲染协议，不持有任何
业务提示词文案或业务注册实例。
"""

from __future__ import annotations

from dataclasses import dataclass
from string import Template


@dataclass(frozen=True)
class PromptPackage:
    """一个提示词包的静态描述（无动态导入、无文件扫描）。"""

    type_ids: tuple
    sys_prompt: str
    QaInput: type
    QaOutput: type
    user_prompt_template: Template

    @property
    def prompt_args(self):
        return self.user_prompt_template.get_identifiers()

    def get_user_prompt(self, qa_input) -> str:
        extracted = {name: getattr(qa_input, name, "") for name in self.prompt_args}
        return self.user_prompt_template.substitute(**extracted)
