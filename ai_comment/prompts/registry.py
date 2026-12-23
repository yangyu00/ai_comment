"""提示词包注册中心：静态注册，无 pkgutil 扫描、无按路径 exec_module。"""

from __future__ import annotations

from .base import PromptPackage


class PromptRegistry:
    def __init__(self):
        self._packages: dict[str, PromptPackage] = {}

    def register(self, package: PromptPackage) -> None:
        for type_id in package.type_ids:
            self._packages[type_id] = package

    def get(self, type_id: str):
        return self._packages.get(type_id)

    def list_packages(self):
        return list(self._packages.items())


prompt_registry = PromptRegistry()
