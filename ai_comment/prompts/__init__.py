"""提示词包注册中心：自动导入所有以 ai 开头的子包。

包化后统一使用 ``ai_comment.prompts`` 绝对导入；动态导入仍走包相对名，
不再依赖 sys.path hack。
"""

from __future__ import annotations

import importlib
import logging
import os
import pkgutil
import sys
from typing import Dict

from ai_comment.prompts.base_template.base_op import PromptObjectGen

logger = logging.getLogger(__name__)


class PromptPackageRegistry:
    def __init__(self):
        self._packages: Dict[str, object] = {}

    def register(self, package_object: PromptObjectGen):
        for type_id in package_object.type_ids:
            self._packages[type_id] = package_object

    def get(self, type_id: str):
        if type_id not in self._packages:
            return None
        return self._packages[type_id]

    def list_packages(self):
        return list(self._packages.items())


prompt_registry = PromptPackageRegistry()

__all__ = []
current_dir = os.path.dirname(__file__)

# 动态导入所有以"ai"开头的子包
for _, name, is_pkg in pkgutil.iter_modules([current_dir]):
    if is_pkg and name.startswith('ai'):
        try:
            full_module_name = f"{__package__}.{name}"
            if full_module_name not in sys.modules:
                module = importlib.import_module(f'.{name}', __package__)
            else:
                module = importlib.reload(sys.modules[full_module_name])
            globals()[name] = module
            __all__.append(name)
        except ImportError as e:
            logger.warning("导入提示词包 %s 失败: %s", name, e)
